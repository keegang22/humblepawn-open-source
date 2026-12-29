"""Publish only independently replayable contrasts, without inferring objective superiority."""

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from time import perf_counter
from uuid import uuid4

import chess

from ..audit import (
    AuditStore, make_certificates_cache_key, make_edu_plans_cache_key, make_rendered_reports_cache_key,
)
from ..audit.results import ResultCache, cache_key, code_revision
from ..claims import compile_approved_claims
from ..claims.live import ClaimRequest, compile_live_claims
from ..comm_plan import PlanSelectionBinding, build_candidate_plans
from ..comm_plan.deterministic_adapter import learner_tier_for
from ..comm_plan.provider_selection import ProviderSelection
from ..config import Registry
from ..contracts.audit import AnalysisAuditLog, PublicationAudit
from ..contracts.chess_domain import DecisionAction, PlayerProfile, PositionHistory, identity_digest
from ..contracts.communication import ApprovedClaim, EvidenceFact, ExplanationPlan
from ..contracts.epistemic import (
    AttributionStatus, DecisionActionKind, EvidenceTag, FalsificationOutcome, MechanismStatus, Quantifier,
    RankingVerdict, Scope, Source, Status,
)
from ..contracts.reasoning import ExplanationCertificate, ExplanationHypothesis
from ..counterfactual import compare_counterfactual
from ..education import FourLevelLesson, build_four_level_lesson, load_active_teaching_concepts
from ..evidence import EvidenceGraph, build_explanation_certificate
from ..falsification import FalsificationReport, falsify_hypothesis
from ..renderer import RenderedDraft, render_explanation_plan
from ..report_audit.live import (
    audit_live_report, live_candidate_plans, live_plan_binding, plan_claims, prepare_live_report,
)
from ..state import board_from_history, build_position_history, enumerate_decision_actions
from ..tactics.contrast import (
    CONCEPT_CONTRASTS, CONCEPT_COSTS, detect_concept_contrasts, detect_new_immediate_contrast,
)
from ..verify import verify_explanation_certificate, verify_position_history
from ..verify.contrast import CONCEPT_OF
from .limits import EngineLimits, engine_slot
from .reuse import reuse


@dataclass(frozen=True)
class SealedContrast:
    """A certificate with the challenge its mechanism survived."""

    certificate: ExplanationCertificate
    challenge: FalsificationReport


def verified_plan_claims(
    plan: ExplanationPlan, *, history: PositionHistory, binding: PlanSelectionBinding,
    certificate: ExplanationCertificate, fact: EvidenceFact, rating: int | None,
) -> tuple[ApprovedClaim, ...]:
    """Rebuild the permitted plan from server evidence after selection."""
    if (not isinstance(plan, ExplanationPlan)
            or certificate.dependency_fingerprint != binding.evidence_set_hash
            or fact.analysis_config_hash != binding.evidence_set_hash
            or history.current_position.position_id != binding.position_id
            or plan.variation_ids_to_display):
        return ()
    if not verify_explanation_certificate(history, certificate, facts=(fact,)).passed:
        return ()
    claims = compile_approved_claims(certificate, root_history=history, facts=(fact,))
    if not claims:
        return ()
    allowed = build_candidate_plans(binding=binding, approved_claims=claims, learner_rating=rating, complete=True)
    return claims if plan in allowed else ()


def certificate_claim_request(
    history: PositionHistory, certificate: ExplanationCertificate, facts: Sequence[EvidenceFact], *,
    game_id: str, decision_id: str, rating: int | None, hypothetical_rating: bool,
) -> ClaimRequest:
    """Bind one certificate and its facts to the claims that they alone can support."""
    fp = certificate.dependency_fingerprint
    graph = EvidenceGraph()
    root = graph.add_artifact(history, dependency_fingerprint=fp)
    backing = tuple(graph.add_artifact(fact, dependency_fingerprint=fp, required=(root,)) for fact in facts)
    node = graph.add_artifact(certificate, dependency_fingerprint=fp, required=(root, *backing))
    return ClaimRequest(
        graph=graph, history=history, evidence_nodes=(node,), request_id=fp, game_id=game_id,
        decision_id=decision_id, analysis_revision=1, player_profile_hash=identity_digest(rating, hypothetical_rating),
        learner_rating=rating, issued_certificate_fingerprint=fp,
    )


def publish_board_contrast(
    history: PositionHistory, first: DecisionAction, second: DecisionAction, *,
    registry: Registry, fingerprint: str, game_id: str, decision_id: str,
    rating: int | None, audit_store: AuditStore | None,
    hypothetical_rating: bool = False,
    provider_selection: ProviderSelection | None = None,
    provider: str = "deterministic",
    request_id: str | None = None,
    cache: ResultCache | None = None,
    limits: EngineLimits | None = None,
    first_is_reference: bool = False,
    engine_versions: Mapping[str, str] | None = None,
    artifact_digests: Mapping[str, str] | None = None,
    failed_checks: list[str] | None = None,
) -> dict | None:
    """Bind a report to one decision, its replay inputs and the specific candidate pair.

    With first_is_reference, a difference other than mate is published only where it counts
    for the reference move or against the other one. This selects what is relevant to the
    lesson. It adds no claim about which move is better.

    failed_checks collects the evidence checks that stopped publication before the clause
    audit. That audit records its own result on the publication row.
    """
    failed = failed_checks if failed_checks is not None else []
    if (not verify_position_history(history).passed
            or history != build_position_history(history.starting_fen, history.moves_uci)):
        failed.append("POSITION_HISTORY")
        return None
    legal = enumerate_decision_actions(history)
    if (first not in legal or second not in legal or first == second
            or first.kind != DecisionActionKind.PLAY_MOVE or second.kind != DecisionActionKind.PLAY_MOVE
            or not first.move_uci or not second.move_uci):
        return None
    root = board_from_history(history)
    if root.is_game_over():
        return None
    left, right = root.copy(), root.copy()
    left.push_uci(first.move_uci)
    right.push_uci(second.move_uci)
    active = {c.concept_id for c in registry.concepts if c.implementation_status == "ACTIVE"}
    priority = ("mate_in_one_threat", "prevents_mate_in_one", "checking_move", "absolute_pin", "double_attack")
    order = priority + CONCEPT_CONTRASTS
    contrasts = []
    for a, b, after_a, after_b in ((first, second, left, right), (second, first, right, left)):
        witness = detect_new_immediate_contrast(root, after_a, after_b)
        if witness is None:
            continue
        predicate = witness[0]
        if first_is_reference and a == second and predicate not in priority[:2]:
            continue
        concept = "mating_threat" if predicate in priority[:2] else predicate
        if concept in active:
            contrasts.append((order.index(predicate), a, b, witness))
    if not contrasts:
        # Quieter differences count when neither move has an immediate one.
        for a, b in ((first, second), (second, first)):
            contrasts.extend(
                (order.index(predicate), a, b, (predicate, squares, pieces))
                for _, predicate, squares, pieces in detect_concept_contrasts(
                    root, chess.Move.from_uci(a.move_uci), chess.Move.from_uci(b.move_uci))
                if CONCEPT_OF[predicate] in active
                and (not first_is_reference or (a == second) == (predicate in CONCEPT_COSTS))
            )
    if not contrasts:
        return None
    _, a, b, (predicate, squares, pieces) = min(contrasts, key=lambda item: item[0])
    fp = identity_digest("board_contrast", fingerprint, game_id, history.history_id, decision_id,
                         a.action_id, b.action_id, predicate, squares, pieces)
    fact = EvidenceFact(
        fact_id=identity_digest(fp, "fact"), history_id=history.history_id,
        position_id=history.current_position.position_id, decision_id=decision_id, branch_id="root",
        perspective=history.current_position.turn, ply=history.ply_index, pieces=pieces,
        squares=squares or (a.move_uci[2:4],), moves_uci=(a.move_uci,), predicate=predicate,
        numeric_value=None, unit=None, supporting_artifact_ids=(), analysis_config_hash=fp,
        uncertainty_note=None, evidence_tag=EvidenceTag(
            source=Source.CHESS_RULES, scope=Scope.SPECIFIC_ACTION, status=Status.VERIFIED,
            quantifier=Quantifier.EXISTS,
        ), verification_state=Status.VERIFIED,
    )

    def seal() -> SealedContrast | None:
        comparison = compare_counterfactual(history, a, b, decision_id=decision_id).comparison
        hypothesis = ExplanationHypothesis(
            hypothesis_id=identity_digest(fp, "contrast"), comparison_id=comparison.comparison_id,
            proposed_mechanism=predicate, mechanism_chain=(a.action_id, predicate, b.action_id),
            supporting_fact_ids=(fact.fact_id,), distinguishing_fact_ids=(fact.fact_id,),
            falsification_outcome=FalsificationOutcome.NOT_APPLICABLE,
            counterexamples_found=(), score_components={},
        )
        discovery = tuple(
            (action.move_uci, test["reply_uci"]) for test in comparison.same_response_tests
            for action, key in ((a, "after_a"), (b, "after_b")) if test[key]["legal"]
        )
        challenge = falsify_hypothesis(
            hypothesis, comparison, history=history, action_a=a, action_b=b,
            discovery_continuations=discovery, audit_store=audit_store,
        )
        # A move-order caveat limits how long the difference lasts, so it is published with the claim.
        reversible = (challenge.outcome == FalsificationOutcome.REQUIRES_QUALIFICATION
                      and all(note.startswith("move_order_reversible:") for note in challenge.qualification_notes))
        if challenge.outcome != FalsificationOutcome.SURVIVED and not reversible:
            return None
        return SealedContrast(build_explanation_certificate(
            root_position_id=fact.position_id, history_id=history.history_id, decision_id=decision_id,
            candidate_a=a.action_id, candidate_b=b.action_id, comparison_scope=Scope.SPECIFIC_ACTION,
            target_predicate=predicate, proposed_mechanism=predicate,
            supporting_fact_ids=(fact.fact_id,), distinguishing_fact_ids=(fact.fact_id,),
            supporting_variation_ids=(), opponent_response_ids=(), alternative_defense_ids=(),
            counterexample_searches=(challenge.hypothesis_id,), counterexamples_found=challenge.counterexamples_found,
            compensation_evidence=(), proof_ids=(), engine_search_ids=(),
            evidence_limitations=("move_order_reversible",) if reversible else (),
            ranking_verdict=RankingVerdict.UNAVAILABLE, mechanism_status=MechanismStatus.VERIFIED_BOARD_DIFFERENCE,
            attribution_status=AttributionStatus.UNESTABLISHED, falsification_outcome=challenge.outcome,
            dependency_fingerprint=fp,
        ), challenge)

    sealed = reuse(
        cache, "certificates", make_certificates_cache_key(decision_id, (a.action_id, b.action_id), fp),
        SealedContrast, seal, dependency_fingerprint=fp,
    )
    if sealed is None:
        return None
    certificate, challenge = sealed.certificate, sealed.challenge
    # A reused certificate earns publication the same way a new one does.
    verification = verify_explanation_certificate(history, certificate, facts=(fact,))
    if not verification.passed:
        failed.append("EXPLANATION_CERTIFICATE")
        return None
    request = certificate_claim_request(
        history, certificate, (fact,), game_id=game_id, decision_id=decision_id,
        rating=rating, hypothetical_rating=hypothetical_rating,
    )
    prepared = prepare_live_report(request)
    if prepared is None:
        return None
    offline_plan, _, severity = prepared
    # Another plan can show claims that the offline plan leaves out.
    available = compile_live_claims(request)

    def render(plan: ExplanationPlan, style: str | None = None, detail: int | None = None) -> RenderedDraft:
        claims = plan_claims(plan, available)
        return reuse(
            cache, "rendered_reports",
            cache_key(
                make_rendered_reports_cache_key(
                    plan.plan_id, style or plan.style_id, detail or plan.detail_level, code_revision(),
                ),
                plan=plan.model_dump(mode="json"), claims=[claim.model_dump(mode="json") for claim in claims],
            ),
            RenderedDraft,
            lambda: render_explanation_plan(plan, claims, complete=True, style_id=style, detail_level=detail),
            dependency_fingerprint=fp,
        )

    started = perf_counter()
    outcome = None
    if provider_selection is not None:
        plans, binding = live_candidate_plans(request, available), live_plan_binding(request)
        # Local selection and refusals of unconfigured providers never leave this process.
        paid = provider in provider_selection.adapters
        with engine_slot(limits if paid else None, "llm"):
            outcome = provider_selection.select(
                provider, plans, binding, learner_tier=learner_tier_for(rating),
            )
    plan = outcome.selected_plan if outcome is not None else offline_plan
    attempted_plan = plan
    selected_provider = outcome.provider if outcome is not None else "deterministic"
    fallback = outcome.fallback_reason if outcome is not None else None
    report = audit_live_report(
        request, plan, render(
            plan, outcome.selected_style_id if outcome is not None else None,
            outcome.selected_detail_level if outcome is not None else None,
        ), severity_breakdown=severity, selection_provider=selected_provider,
    )
    selected_passed = report.verification_result.passed and bool(report.clause_traces)
    if not selected_passed and selected_provider != "deterministic":
        plan = offline_plan
        fallback = "CLAUSE_AUDIT_REJECTED"
        report = audit_live_report(
            request, plan, render(plan), severity_breakdown=severity,
        )
    final_passed = report.verification_result.passed and bool(report.clause_traces)
    if audit_store is not None:
        from ..comm_plan.accounting import UsageAccounting

        usage = outcome.usage if outcome is not None else UsageAccounting()
        audit_store.record_audit_log(AnalysisAuditLog(
            audit_id=uuid4().hex, timestamp_utc=datetime.now(timezone.utc),
            request_id=request_id or uuid4().hex, dependency_fingerprint=request.fingerprint,
            engine_versions=dict(engine_versions or {}), artifact_digests=dict(artifact_digests or {}),
            profile_name="publication", nodes_spent=0, maia_batches=0,
            llm_tokens_in=usage.input_tokens, llm_tokens_cached=usage.cached_tokens, llm_tokens_out=usage.output_tokens,
            llm_tokens_reasoning=usage.reasoning_tokens, llm_cost_usd=float(usage.known_usd),
            latency_ms=(perf_counter() - started) * 1000, verification_failures=int(not selected_passed),
            abstentions=int(not final_passed), degradations=(fallback,) if fallback is not None else (),
            publication=PublicationAudit(
                evidence_digest=request.fingerprint,
                plan_digest=identity_digest(plan.model_dump(mode="json")),
                attempted_plan_digest=identity_digest(attempted_plan.model_dump(mode="json")),
                approved_claim_ids=plan.ordered_claim_ids,
                requested_provider=provider if provider in ("deterministic", "openai", "gemini") else "unapproved",
                published_provider=report.selection_provider if final_passed else None,
                provider_attempts=usage.audit_attempts(), known_cost_usd=usage.known_usd,
                total_cost_usd=usage.exact_usd,
                selected_clause_audit_passed=selected_passed, final_clause_audit_passed=final_passed,
                fallback_reason=fallback,
            ),
        ))
    if not final_passed:
        return None
    concept_id = "mating_threat" if predicate in priority[:2] else CONCEPT_OF.get(predicate, predicate)
    teaching = load_active_teaching_concepts().get(concept_id)
    profile = PlayerProfile(
        profile_id=identity_digest("session", decision_id), profile_hash=plan.player_profile_hash,
        rating=rating, rating_system=None, is_hypothetical_rating=hypothetical_rating,
        preferred_detail_level=plan.detail_level, preferred_style_id=plan.style_id,
        longitudinal_consent=False,
    )
    lesson = reuse(
        cache, "edu_plans",
        cache_key(
            make_edu_plans_cache_key(certificate.certificate_id, plan.player_profile_hash, code_revision()),
            detail_level=plan.detail_level, concept=teaching.model_dump(mode="json") if teaching else None,
        ),
        FourLevelLesson,
        lambda: build_four_level_lesson(certificate, teaching, profile, verification=verification),
        dependency_fingerprint=fp,
    )
    return {
        "lesson": asdict(lesson),
        "report": report.model_dump(mode="json"), "certificate": certificate.model_dump(mode="json"),
        "verification": verification.model_dump(mode="json"), "facts": [fact.model_dump(mode="json")],
        "claims": [claim.model_dump(mode="json") for claim in plan_claims(plan, available)],
        "plan": plan.model_dump(mode="json"), "challenge": asdict(challenge),
    }
