"""Core analytical REST endpoints: game analysis, position analysis, and contrastive comparison."""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import asdict
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from ..audit import AuditStore
from ..contracts.chess_domain import DecisionAction, PositionHistory, RuleConfiguration, identity_digest
from ..contracts.epistemic import DecisionActionKind, RankingVerdict, Side, StabilityClass
from ..contracts.oracles import EvaluationScore, HumanPolicy, PolicyCoverage, SearchResult
from ..decision import classify_multi_axis_severity, compute_e_sf_from_score
from ..difficulty import compute_policy_coverage
from ..stability import evaluate_search_stability
from ..counterfactual import compare_counterfactual
from ..evidence import (
    GameDecisionRecord,
    build_decision_dependencies,
    compute_dependency_fingerprint,
    count_independent_mistakes,
    schedule_game_compute_priorities,
)
from ..falsification import falsify_hypothesis
from ..hypotheses import assess_mechanism_strength, generate_and_rank_hypotheses, rank_hypotheses
from ..ingest import IngestError, ingest_fen, ingest_pgn
from ..state import (
    DEFAULT_RULE_CONFIGURATION, adjudicate_terminal, advance_history, board_from_history, enumerate_decision_actions,
)
from ..stockfish import (
    MIN_SEARCH_NODES,
    AdaptiveDecisionAnalysis,
    SearchCancelled,
    run_adaptive_decision_analysis,
    search_budget_observations,
    search_stops_session,
)
from ..tactics import TacticalBoardFact, find_mate_in_one_moves
from .auditing import artifact_digests, engine_versions, record_request
from .routes_jobs import AnalysisJob, JobCapacityError, JobManager
from .runtime import _get_or_init_maia, _get_or_init_stockfish, request_pool, unavailable_maia_result
from .practical import PracticalAssessment, assess_practical_values
from .publication import publish_board_contrast
from .reuse import DETECTOR_VERSIONS, human_policies, human_policy, legal_actions as enumerate_legal, symbolic_facts
from .responses import CompareResponse, JobAccepted, PositionResponse
from .tactical_lines import tactical_consequence, validated_tactics
from ..tactics import find_moves_preventing_opponent_mate_in_one

router = APIRouter()


class AnalyzePositionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fen: str
    moves_uci: list[str] = Field(default_factory=list)
    played_move_uci: str | None = None
    self_elo: int | None = None
    oppo_elo: int | None = None
    is_hypothetical_elo: bool = False
    stockfish_enabled: bool = True
    maia3_enabled: bool = True
    profile_name: str = "fast"
    selector_provider: str = Field(default="deterministic", max_length=32)
    rule_config: RuleConfiguration = Field(default_factory=lambda: DEFAULT_RULE_CONFIGURATION)


class AnalyzeGameRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pgn: str
    is_ephemeral: bool = True
    analysis_cutoff_ply: int | None = None
    max_decisions: int | None = Field(default=None, ge=1)
    stockfish_enabled: bool = False
    maia3_enabled: bool = False
    profile_name: str = "fast"
    rule_config: RuleConfiguration = Field(default_factory=lambda: DEFAULT_RULE_CONFIGURATION)


class CompareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fen: str
    moves_uci: list[str] = Field(default_factory=list)
    action_a_uci: str
    action_b_uci: str
    stockfish_enabled: bool = False
    maia3_enabled: bool = False
    self_elo: int | None = None
    oppo_elo: int | None = None
    is_hypothetical_elo: bool = False
    selector_provider: str = Field(default="deterministic", max_length=32)
    rule_config: RuleConfiguration = Field(default_factory=lambda: DEFAULT_RULE_CONFIGURATION)


def _decision_severity(
    analysis: AdaptiveDecisionAnalysis, policy: HumanPolicy | None, played: str | None,
    *, tactical: bool | None = None, taught: bool = False,
) -> tuple[dict[str, object], PolicyCoverage | None]:
    """Use repeated isolated evidence only. Keep unexamined policy mass unknown.

    tactical says whether confirmed lines show a tactical consequence, or None when they do not
    settle it. taught says whether a verified lesson was published for this decision.
    """
    regret = analysis.regret_decision
    if played is None or regret is None:
        return classify_multi_axis_severity().as_dict(), None
    stable = analysis.stability.stability_class in {
        StabilityClass.SEARCH_PREFERRED, StabilityClass.WITHIN_PRACTICAL_TOLERANCE,
    }
    if not stable or analysis.budget_exhausted or regret.ranking_contradiction_detected:
        confirmed = {c.action.action_id: c.confirmed_eval for c in analysis.candidates}
        return classify_multi_axis_severity(
            regret=regret, ref_eval=confirmed.get(analysis.reference_action_id),
            played_eval=confirmed.get("play:" + played),
            has_validated_tactical_consequence=tactical, has_verified_teaching_concept=taught,
        ).as_dict(), None
    rounds = [
        {"play:" + r.restricted_root_move: r.lines[0].evaluation
         for r in analysis.search_results if r.phase == phase and r.restricted_root_move
         and r.status == "COMPLETE" and len(r.lines) == 1}
        for phase in (3, 5)
    ]
    ref = analysis.reference_action_id
    good, bad = [], []
    for aid in rounds[0].keys() & rounds[1].keys():
        verdict = evaluate_search_stability(
            analysis.decision_id, ref_action_id=ref, target_action_id=aid, phase_evals=rounds,
        ).stability_class
        if verdict == StabilityClass.WITHIN_PRACTICAL_TOLERANCE:
            good.append(aid.removeprefix("play:"))
        elif verdict == StabilityClass.SEARCH_PREFERRED:
            bad.append(aid.removeprefix("play:"))
    coverage = None
    if policy is not None and policy.status == "AVAILABLE" and good:
        coverage = compute_policy_coverage(
            policy, acceptable_uci=good, unacceptable_uci=bad,
            reference_action_id=ref, acceptance_policy_id="isolated_direct_tolerance_v1",
        )
    return classify_multi_axis_severity(
        regret=regret, stability=analysis.stability, ref_eval=rounds[-1].get(ref),
        played_eval=rounds[-1].get("play:" + played), acceptable_alternative_count=len(good) or None,
        policy_coverage=coverage,
        has_validated_tactical_consequence=tactical, has_verified_teaching_concept=taught,
    ).as_dict(), coverage


def _tier(capabilities: dict[str, str]) -> str:
    if capabilities["stockfish"] != "AVAILABLE":
        return "RULES_ONLY"
    if capabilities["maia3"] != "AVAILABLE":
        return "OBJECTIVE_ONLY"
    return "FULL_DETERMINISTIC"


def _analyze_position_sync(
    req: AnalyzePositionRequest,
    app_state: Any,
    *,
    node_cap: int | None = None,
    screening: SearchResult | None = None,
    history: PositionHistory | None = None,
    game_id: str | None = None,
    decision_id: str | None = None,
    confirmation_searches: list[SearchResult] | None = None,
    request_id: str | None = None,
    cancel: threading.Event | None = None,
    include_practical: bool = True,
) -> dict[str, Any]:
    request_id = request_id or uuid4().hex
    limits = getattr(app_state, "engine_limits", None)
    profile = app_state.settings.profiles.profiles.get(req.profile_name)
    if profile is None:
        raise HTTPException(status_code=422, detail={"code": "UNKNOWN_PROFILE"})
    t0 = time.perf_counter()
    if history is None:
        try:
            ingested = ingest_fen(
                req.fen,
                moves=req.moves_uci,
                rule_config=req.rule_config,
                is_ephemeral=True,
            )
        except IngestError as exc:
            raise HTTPException(
                status_code=422,
                detail={"code": exc.code, "detail": exc.detail},
            ) from exc

        history = ingested.histories[-1]
    cache = getattr(app_state, "result_cache", None)
    legal_actions = enumerate_legal(cache, history, req.rule_config)
    board = board_from_history(history)
    if req.played_move_uci is not None and req.played_move_uci not in history.current_position.legal_moves_uci:
        raise HTTPException(status_code=422, detail={"code": "ILLEGAL_MOVE"})
    positional_features, mate_in_one, checking_moves, double_attacks = symbolic_facts(
        cache, history, app_state.settings.concepts_registry.version,
    )

    degradations: list[str] = []
    capabilities_used: dict[str, str] = {"rules": "AVAILABLE"}
    nodes_spent = 0
    maia_batches = 0
    tablebase = getattr(app_state, "tablebase", None)
    exact_artifacts = {}

    analysis = None
    policy = None
    # The policy comes first so that human-likely moves can join the candidates. It never changes
    # what the engine searches or how it scores a move.
    maia_payload: dict[str, Any] | None = None
    maia_notes: list[str] = []
    reply_policies: dict[str, HumanPolicy] = {}
    if req.maia3_enabled:
        maia = _get_or_init_maia(app_state)
        if maia is None:
            capabilities_used["maia3"] = "UNAVAILABLE"
            maia_notes.append("MAIA3_UNAVAILABLE")
            if app_state.maia_failure:
                maia_notes.append(app_state.maia_failure)
            maia_payload = unavailable_maia_result(app_state, history.history_id)
        else:
            # The opponent moves next in a child position, so the ratings swap sides there.
            questions = [(history, req.self_elo, req.oppo_elo)]
            if include_practical and req.stockfish_enabled and req.played_move_uci is not None:
                child = advance_history(history, req.played_move_uci)
                if adjudicate_terminal(child, req.rule_config) is None:
                    questions.append((child, req.oppo_elo, req.self_elo))
            (policy, *replies), inferred = human_policies(
                cache, maia, questions, is_hypothetical_elo=req.is_hypothetical_elo, limits=limits, cancel=cancel,
            )
            if replies:
                reply_policies[req.played_move_uci] = replies[0]
            capabilities_used["maia3"] = policy.status
            if policy.status == "AVAILABLE":
                maia_batches = int(inferred)
            else:
                reasons = policy.evidence_tag.conditions
                if "MISSING_PLAYER_RATINGS" in reasons:
                    maia_notes.append("MAIA3_RATINGS_UNAVAILABLE")
                elif "NO_LEGAL_BOARD_MOVES" in reasons:
                    maia_notes.append("MAIA3_NO_LEGAL_BOARD_MOVES")
                else:
                    maia_notes.append("MAIA3_UNAVAILABLE")
            maia_payload = policy.model_dump(mode="json")
    else:
        capabilities_used["maia3"] = "UNAVAILABLE"
        maia_notes.append("MAIA3_DISABLED")

    objective_payload: dict[str, Any] | None = None
    ranking_verdict = RankingVerdict.UNAVAILABLE.value
    if req.stockfish_enabled and node_cap == 0 and screening is None:
        ranking_verdict = RankingVerdict.UNRESOLVED.value
        capabilities_used["stockfish"] = "UNAVAILABLE"
        degradations.append("BUDGET_EXHAUSTED")
    elif req.stockfish_enabled:
        pool = _get_or_init_stockfish(app_state)
        if pool is None:
            capabilities_used["stockfish"] = "UNAVAILABLE"
            degradations.append("STOCKFISH_UNAVAILABLE")
            if app_state.stockfish_failure:
                degradations.append(app_state.stockfish_failure)
        else:
            capabilities_used["stockfish"] = "AVAILABLE"
            pool = request_pool(app_state, pool, cache=cache, cancel=cancel)
            analysis = run_adaptive_decision_analysis(
                pool,
                history,
                played_move_uci=req.played_move_uci,
                maia_policy=policy,
                rule_config=req.rule_config,
                profile=profile,
                node_cap=node_cap,
                screening=screening,
                syzygy=tablebase,
            )
            if tablebase is not None and tablebase.available:
                exact_artifacts = {f"syzygy/{name}": digest for name, digest in tablebase.verified_digests.items()}
            degradations.extend(analysis.exact_notices)
            if confirmation_searches is not None:
                confirmation_searches.extend(r for r in analysis.search_results if r.phase != 1)
            # The audit counts nodes this request searched. Budgets still charge reused ones.
            nodes_spent = analysis.nodes_spent - pool.reused_nodes
            statuses = {result.status for result in analysis.search_results}
            if "COMPLETE" not in statuses:
                capabilities_used["stockfish"] = "UNAVAILABLE"
                degradations.append("STOCKFISH_NO_COMPLETE_SEARCH")
            for status in sorted(statuses - {"COMPLETE", "BUDGET_EXHAUSTED"}):
                degradations.append("STOCKFISH_" + status)
            if analysis.budget_exhausted:
                degradations.append("BUDGET_EXHAUSTED")
            ranking_verdict = RankingVerdict.UNRESOLVED.value
            regret = analysis.regret_decision
            if (
                regret
                and regret.regret_kind == "PROVEN_OUTCOME"
                and (regret.r_lower or 0) > 0
            ):
                ranking_verdict = RankingVerdict.PROVEN_OUTCOME_DIFFERENCE.value
            elif (statuses == {"COMPLETE"} and regret and not analysis.budget_exhausted
                  and not regret.ranking_contradiction_detected
                  and analysis.stability.stability_class == StabilityClass.SEARCH_PREFERRED):
                ranking_verdict = RankingVerdict.STABLE_SEARCH_PREFERENCE.value
            objective_payload = {
                "decision_id": analysis.decision_id,
                "reference_action_id": analysis.reference_action_id,
                "stability": analysis.stability.model_dump(mode="json"),
                "regret_board": (
                    analysis.regret_board.model_dump(mode="json")
                    if analysis.regret_board is not None
                    else None
                ),
                "regret_decision": (
                    analysis.regret_decision.model_dump(mode="json")
                    if analysis.regret_decision is not None
                    else None
                ),
                "candidates": [c.model_dump(mode="json") for c in analysis.candidates],
                "nodes_spent": analysis.nodes_spent,
                "budget_exhausted": analysis.budget_exhausted,
            }
    else:
        capabilities_used["stockfish"] = "UNAVAILABLE"
        degradations.append("STOCKFISH_DISABLED")

    degradations.extend(maia_notes)
    if analysis is not None and objective_payload is not None:
        objective_payload["search_statuses"] = [r.status for r in analysis.search_results]
    dep_fp = compute_dependency_fingerprint(
        root_history_id=history.history_id,
        rule_config=req.rule_config,
        engine_rev=pool.engine_config.binary_sha256 if analysis is not None else "none",
        checkpoint_rev=maia.checkpoint_sha256 if capabilities_used["maia3"] == "AVAILABLE" else "none",
        concept_registry_ver=app_state.settings.concepts_registry.version,
        detector_versions=DETECTOR_VERSIONS,
        upstream_artifact_digests=exact_artifacts,
    )
    audit_store: AuditStore | None = getattr(app_state, "audit_store", None)
    publication = None
    searched = analysis.search_results[0].engine_config if analysis is not None and analysis.search_results else None
    versions = engine_versions(searched, policy)
    digests = {
        **exact_artifacts, **artifact_digests(pool.engine_config if analysis is not None else None, policy),
    }
    failed_checks: list[str] = []
    actions = {a.action_id: a for a in legal_actions if a.kind == DecisionActionKind.PLAY_MOVE}
    played = actions.get(f"play:{req.played_move_uci}")
    if played is not None and len(actions) > 1:
        alternative = actions.get(analysis.reference_action_id) if analysis else None
        if alternative is None or alternative == played:
            alternatives = [move for move in mate_in_one if move != played.move_uci]
            child = board.copy()
            child.push_uci(played.move_uci)
            if child.is_checkmate():
                alternatives = sorted(a.move_uci for a in actions.values() if a.move_uci not in mate_in_one)
            if not alternatives and not child.is_game_over() and find_mate_in_one_moves(child):
                alternatives = list(find_moves_preventing_opponent_mate_in_one(board))
            alternative = actions.get("play:" + alternatives[0]) if alternatives else None
        if alternative is not None:
            publication = publish_board_contrast(
                history, alternative, played, registry=app_state.settings.concepts_registry,
                game_id=game_id or history.history_id,
                decision_id=decision_id or identity_digest("decision", history.history_id),
                fingerprint=dep_fp, rating=req.self_elo, audit_store=audit_store,
                hypothetical_rating=req.is_hypothetical_elo,
                provider_selection=getattr(app_state, "provider_selection", None),
                provider=req.selector_provider, request_id=request_id, cache=cache, limits=limits,
                first_is_reference=True, engine_versions=versions, artifact_digests=digests,
                failed_checks=failed_checks,
            )
    coverage = None
    tactical_facts: tuple[TacticalBoardFact, ...] = ()
    practical = PracticalAssessment()
    practical_reason = "NOT_REQUESTED"
    if analysis is not None and objective_payload is not None:
        tactical_facts = validated_tactics(history, analysis, req.played_move_uci)
        objective_payload["severity"], coverage = _decision_severity(
            analysis, policy, req.played_move_uci,
            tactical=tactical_consequence(
                history, analysis, req.played_move_uci,
                tolerance_e=app_state.settings.thresholds.practical_tolerance_e,
            ),
            taught=publication is not None,
        )
    if include_practical:
        practical_reason = None
        if analysis is None or capabilities_used["stockfish"] != "AVAILABLE":
            practical_reason = "OBJECTIVE_ENGINE_UNAVAILABLE"
        elif policy is None or policy.status != "AVAILABLE":
            practical_reason = "MAIA3_UNAVAILABLE"
        elif analysis.budget_exhausted:
            practical_reason = "BUDGET_EXHAUSTED"
        else:
            reference = analysis.reference_action_id.removeprefix("play:")
            if analysis.reference_action_id in actions and reference != req.played_move_uci:
                child = advance_history(history, reference)
                if adjudicate_terminal(child, req.rule_config) is None:
                    (reply_policies[reference],), inferred = human_policies(
                        cache, maia, [(child, req.oppo_elo, req.self_elo)],
                        is_hypothetical_elo=req.is_hypothetical_elo, limits=limits, cancel=cancel,
                    )
                    maia_batches += int(inferred)
            before = pool.searched_nodes
            session = profile.max_nodes_per_game if node_cap is None else min(profile.max_nodes_per_game, node_cap)
            practical = assess_practical_values(
                history, policy, reply_policies, pool=pool, syzygy=tablebase, profile=profile,
                thresholds=app_state.settings.thresholds, rule_config=req.rule_config,
                node_cap=max(0, session - analysis.nodes_spent),
            )
            nodes_spent += pool.searched_nodes - before
            if practical.failed_checks:
                failed_checks.append("PRACTICAL_VALUE")
            if not practical.values:
                practical_reason = (
                    "NO_OPPONENT_REPLY" if not reply_policies
                    else "BUDGET_EXHAUSTED" if practical.budget_exhausted
                    else "VERIFICATION_FAILED" if practical.failed_checks else "NO_USABLE_REPLY_SEARCH"
                )
    record_request(
        app_state, request_id=request_id, fingerprint=dep_fp, profile_name=req.profile_name, started=t0,
        versions=versions, digests=digests, nodes_spent=nodes_spent, maia_batches=maia_batches,
        verification_failures=len(failed_checks), abstentions=int(played is not None and publication is None),
        degradations=degradations,
        search_budget=search_budget_observations(
            (*analysis.search_results, *practical.searches)) if analysis is not None else (),
    )

    assisted = publication is not None and publication["report"]["selection_provider"] != "deterministic"
    return {
        "history_id": history.history_id,
        "position_id": history.current_position.position_id,
        "fen": history.current_position.fen_standard,
        "turn": history.current_position.turn,
        "legal_actions": [a.model_dump(mode="json") for a in legal_actions],
        "ranking_verdict": ranking_verdict,
        "objective": objective_payload,
        "coaching": publication,
        "human_policy": maia_payload,
        "difficulty": {
            "policy_coverage": coverage.model_dump(mode="json") if coverage is not None else None,
            "practical_status": "AVAILABLE" if practical.values else "UNAVAILABLE",
            "practical_reason": practical_reason,
            "practical_meaning": "EXPECTED_ENGINE_QUALITY_UNDER_MODELED_OPPONENT",
            "practical_values": [value.model_dump(mode="json") for value in practical.values],
        },
        "tactics": {
            "mate_in_one": list(mate_in_one),
            "checking_moves": [asdict(c) for c in checking_moves],
            "double_attacks": [asdict(d) for d in double_attacks],
            "validated": [asdict(fact) for fact in tactical_facts],
        },
        "positional_features": [f.model_dump(mode="json") for f in positional_features],
        "capabilities_used": capabilities_used,
        "degradation_tier": "LLM_ASSISTED_PLANNING" if assisted else _tier(capabilities_used),
        "degradations": degradations,
        "dependency_fingerprint": dep_fp,
    }


@router.post("/v1/analyze/position", response_model=PositionResponse)
async def analyze_position(req: AnalyzePositionRequest, request: Request) -> dict[str, Any]:
    """Analyze a single position with clean 4-tier degradation."""
    return await asyncio.to_thread(_analyze_position_sync, req, request.app.state, request_id=request.state.request_id)


def _game_capabilities(
    decisions: list[dict[str, Any]], req: AnalyzeGameRequest,
) -> tuple[dict[str, str], str, list[str]]:
    caps = {"rules": "AVAILABLE"}
    for key in ("stockfish", "maia3"):
        statuses = {d["capabilities_used"][key] for d in decisions}
        caps[key] = "PARTIAL" if len(statuses) > 1 else next(iter(statuses), "UNAVAILABLE")
    tiers = {decision["degradation_tier"] for decision in decisions}
    tier = "MIXED" if len(tiers) > 1 else next(iter(tiers), "UNAVAILABLE")
    reasons = list(dict.fromkeys(code for d in decisions for code in d["degradations"]))
    if not decisions:
        reasons.append("NO_DECISIONS")
        if not req.stockfish_enabled:
            reasons.append("STOCKFISH_DISABLED")
        if not req.maia3_enabled:
            reasons.append("MAIA3_DISABLED")
    return caps, tier, reasons


_SETTLED = frozenset({
    StabilityClass.SEARCH_PREFERRED.value, StabilityClass.WITHIN_PRACTICAL_TOLERANCE.value,
    StabilityClass.PROVEN_SUPERIOR.value,
})


def _settled_expectations(objective: dict[str, Any] | None, played: str) -> tuple[float | None, float | None]:
    """Return the mover's (best, played) expected scores, only when the decision's search settled.

    No second round runs when the unrestricted and restricted cleared-hash searches already
    agree that the played move is best, so that agreement counts as settled too.
    """
    regret = objective["regret_decision"] if objective else None
    if objective is None or regret is None or regret["ranking_contradiction_detected"]:
        return None, None
    stability = objective["stability"]
    agreed = (
        objective["reference_action_id"] == "play:" + played and stability["pv_head_stable"]
        and stability["budget_sensitivity_delta_e"] is None
        and set(objective["search_statuses"]) == {"COMPLETE"}
    )
    if stability["stability_class"] not in _SETTLED and not agreed:
        return None, None
    # An exact outcome stands however much search budget was left.
    if objective["budget_exhausted"] and stability["stability_class"] != StabilityClass.PROVEN_SUPERIOR.value:
        return None, None
    evaluations = {c["action"]["action_id"]: c["confirmed_eval"] for c in objective["candidates"]}

    def expected(action_id: str) -> float | None:
        raw = evaluations.get(action_id)
        if raw is None:
            return None
        score = EvaluationScore.model_validate(raw)
        value, _ = compute_e_sf_from_score(score)
        return value if value is not None else score.expected_score

    best, after = expected(objective["reference_action_id"]), expected("play:" + played)
    return (best, after) if best is not None and after is not None else (None, None)


def _run_game_job(
    job: AnalysisJob,
    req: AnalyzeGameRequest,
    app_state: Any,
    request_id: str | None = None,
) -> None:
    # Every decision of one game shares an id, so its audit rows can be read together.
    request_id = request_id or uuid4().hex
    try:
        ingested = ingest_pgn(
            req.pgn,
            rule_config=req.rule_config,
            analysis_cutoff_ply=req.analysis_cutoff_ply,
            is_ephemeral=req.is_ephemeral,
        )
    except IngestError as exc:
        job.fail(exc.code, exc.detail)
        return

    total = len(ingested.moves_uci)
    if req.max_decisions is not None:
        total = min(total, req.max_decisions)
    if not job.start(total):
        return

    decisions_out: list[dict[str, Any]] = []
    decision_records: list[GameDecisionRecord] = []
    profiles = app_state.settings.profiles.profiles
    profile = profiles.get(req.profile_name)
    if profile is None:
        job.fail("UNKNOWN_PROFILE", "Unknown analysis profile")
        return
    remaining_nodes = profile.max_nodes_per_game
    ratings = (ingested.context.white_rating, ingested.context.black_rating)

    # Screen every ply before confirming any. Reserve at least half the budget
    # for isolated searches when a game is too long for full baseline grants.
    pool = _get_or_init_stockfish(app_state) if req.stockfish_enabled and total else None
    if pool is not None:
        pool = request_pool(app_state, pool, cancel=job.cancel_event)
    screenings: dict[int, SearchResult] = {}
    priorities: list[GameDecisionRecord] = []
    index: dict[str, int] = {}
    for ply in range(total):
        if job.cancelled:
            return
        snap = ingested.snapshot_at(ply)
        decision_id = identity_digest("decision", ingested.context.game_id, ply)[:20]
        index[decision_id] = ply
        gap = None
        unranked = False
        if pool is not None:
            grant = min(profile.baseline_nodes, remaining_nodes // (2 * total - ply))
            if grant >= MIN_SEARCH_NODES:
                baseline = pool.search_sync(
                    snap.history, node_budget=grant, multipv=profile.multipv, phase=1,
                    root_side=snap.history.current_position.turn,
                )
                screenings[ply] = baseline
                job.screened(baseline.nodes_searched)
                remaining_nodes = 0 if search_stops_session(baseline) else max(
                    0, remaining_nodes - baseline.nodes_searched,
                )
                scores = {pv.moves_uci[0]: pv.evaluation.expected_score
                          for pv in baseline.lines if pv.moves_uci}
                played_score = scores.get(snap.played_move_uci)
                unranked = bool(scores) and snap.played_move_uci not in scores
                if played_score is not None:
                    gap = max(v for v in scores.values() if v is not None) - played_score
        priorities.append(GameDecisionRecord(
            decision_id=decision_id, ply=ply, side=snap.history.current_position.turn,
            legal_move_count=len(snap.legal_actions), r_e_loss=gap,
            instability_score=app_state.settings.thresholds.practical_tolerance_e if unranked else 0.0,
            estimated_cost=profile.confirmation_nodes * (1 + min(4, len(snap.legal_actions))),
        ))

    # Limit each grant to one complete adaptive pass. Unused nodes flow to
    # later plies, and baseline charges are counted once in total expenditure.
    per_decision = 16 * profile.confirmation_nodes + 2 * profile.baseline_nodes
    order = schedule_game_compute_priorities(
        priorities, max_nodes_per_game=remaining_nodes, nodes_per_decision=per_decision,
    )
    schedule = []
    returned_nodes = 0
    for completed, (decision_id, priority, allocation) in enumerate(order, 1):
        if job.cancelled:
            return
        ply = index[decision_id]
        snap = ingested.snapshot_at(ply)
        screening = screenings.get(ply)
        baseline_cost = screening.nodes_searched if screening is not None else 0
        grant = min(per_decision, allocation + returned_nodes, remaining_nodes) if screening is not None else 0
        mover = 0 if snap.history.current_position.turn == "WHITE" else 1
        pos_req = AnalyzePositionRequest(
            fen=snap.history.starting_fen,
            moves_uci=list(snap.history.moves_uci),
            played_move_uci=snap.played_move_uci,
            self_elo=ratings[mover],
            oppo_elo=ratings[1 - mover],
            stockfish_enabled=req.stockfish_enabled,
            maia3_enabled=req.maia3_enabled,
            profile_name=req.profile_name,
            rule_config=req.rule_config,
        )
        confirmation_searches: list[SearchResult] = []
        pos_result = _analyze_position_sync(
            pos_req, app_state, node_cap=baseline_cost + grant if pool is not None else None,
            screening=screening, history=snap.history,
            game_id=ingested.context.game_id, decision_id=decision_id,
            confirmation_searches=confirmation_searches, cancel=job.cancel_event,
            # A game shares one node budget, so it goes to judging moves, not to modelling replies.
            request_id=request_id, include_practical=False,
        )
        objective = pos_result["objective"]
        spent = objective["nodes_spent"] if objective is not None else baseline_cost
        job.decided(screening_nodes=baseline_cost, confirmation_nodes=spent - baseline_cost)
        remaining_nodes = (
            0 if any(
                search_stops_session(r) and r.error_detail != "BUDGET_EXHAUSTED"
                for r in confirmation_searches
            )
            else max(0, remaining_nodes - (spent - baseline_cost))
        )
        returned_nodes = max(0, returned_nodes + allocation - (spent - baseline_cost))
        schedule.append({
            "decision_id": decision_id, "priority_score": priority,
            "allocated_nodes": baseline_cost + allocation, "screening_nodes": baseline_cost,
            "confirmation_limit": grant,
            "nodes_spent": spent,
        })
        loss = None
        if pos_result["objective"] and pos_result["objective"].get("regret_decision"):
            rd = pos_result["objective"]["regret_decision"]
            if rd["regret_kind"] == "PROVEN_OUTCOME":
                loss = rd["r_lower"]
            elif (rd["regret_kind"] == "ESTIMATED_ENGINE"
                  and not rd["ranking_contradiction_detected"]
                  and pos_result["ranking_verdict"] == RankingVerdict.STABLE_SEARCH_PREFERENCE.value):
                loss = rd["r_e_signed"]
        best_expected, played_expected = _settled_expectations(objective, snap.played_move_uci)
        ending = None
        if ply == len(ingested.moves_uci) - 1:
            ending = adjudicate_terminal(advance_history(snap.history, snap.played_move_uci), req.rule_config)
        loser: Side | None = None
        if ending is not None and ending.winner is not None:
            loser = "BLACK" if ending.winner == "WHITE" else "WHITE"
        decision_records.append(
            GameDecisionRecord(
                decision_id=decision_id,
                ply=ply,
                side=snap.history.current_position.turn,
                legal_move_count=len(snap.legal_actions),
                r_e_loss=loss,
                eval_expected_after=played_expected,
                reference_expected=best_expected,
                is_forced_continuation=(len(snap.legal_actions) == 1),
                is_terminal_consequence=ending is not None,
                terminal_loser=loser,
            )
        )
        entry = {
            "decision_id": decision_id,
            "ply": ply,
            "played_move_uci": snap.played_move_uci,
            "position_id": snap.history.current_position.position_id,
            "ranking_verdict": pos_result["ranking_verdict"],
            "capabilities_used": pos_result["capabilities_used"],
            "degradation_tier": pos_result["degradation_tier"],
            "degradations": pos_result["degradations"],
            "severity": objective["severity"] if objective else classify_multi_axis_severity().as_dict(),
            "coaching": pos_result["coaching"],
            "search_statuses": objective["search_statuses"] if objective else [],
        }
        decisions_out.append(entry)
        job.publish(
            {
                "event": "decision",
                "job_id": job.job_id,
                "ply": ply,
                "decision_id": decision_id,
                "completed_plies": completed,
                "total_plies": job.total_plies,
                "ranking_verdict": pos_result["ranking_verdict"],
                "coaching": entry["coaching"],
            },
            entry,
        )

    decisions_out.sort(key=lambda d: d["ply"])
    decision_records.sort(key=lambda d: d.ply)
    deps = build_decision_dependencies(
        ingested.context.game_id, decision_records,
        repair_tolerance_e=app_state.settings.thresholds.practical_tolerance_e,
    )
    independent_mistakes = count_independent_mistakes(decision_records, deps)

    aggregated_caps, tier, aggregated_degradations = _game_capabilities(decisions_out, req)
    job.complete(
        {
            "game_id": ingested.context.game_id,
            "is_ephemeral": ingested.context.is_ephemeral,
            "capabilities_used": aggregated_caps,
            "degradation_tier": tier,
            "degradations": aggregated_degradations,
            "decisions": decisions_out,
            "decision_dependencies": [d.model_dump(mode="json") for d in deps],
            "independent_mistake_ids": list(independent_mistakes),
            "independent_mistake_count": len(independent_mistakes),
            "compute_schedule": schedule,
            "nodes_spent": sum(row["nodes_spent"] for row in schedule),
            "node_limit": profile.max_nodes_per_game,
        }
    )


def _execute_game_job(
    job: AnalysisJob, req: AnalyzeGameRequest, app_state: Any, request_id: str | None = None,
) -> None:
    if job.cancelled:
        return
    started = time.perf_counter()
    try:
        _run_game_job(job, req, app_state, request_id=request_id)
    except SearchCancelled:
        job.cancel()
    except Exception:
        job.fail("ANALYSIS_FAILED", "Game analysis failed")
    finally:
        if job.unaudited_nodes:
            # The game stopped before these screened decisions wrote their own rows.
            config = app_state.stockfish_pool.engine_config
            record_request(
                app_state, request_id=request_id, fingerprint=identity_digest("stopped_game", job.game_id),
                profile_name=req.profile_name, started=started, versions=engine_versions(config),
                digests=artifact_digests(config), nodes_spent=job.unaudited_nodes,
                abstentions=1, degradations=("GAME_" + job.status,),
            )


async def _dispatch_game_job(
    job: AnalysisJob, req: AnalyzeGameRequest, app_state: Any, request_id: str | None = None,
) -> None:
    """Run on the bounded game executor, so waiting games never use up the server's threads."""
    executor = getattr(app_state, "game_executor", None)
    try:
        await asyncio.get_running_loop().run_in_executor(
            executor, _execute_game_job, job, req, app_state, request_id,
        )
    except RuntimeError:
        # The executor closed between accepting this job and starting it.
        job.cancel()


@router.post("/v1/analyze/game", response_model=JobAccepted)
async def analyze_game(
    req: AnalyzeGameRequest,
    background_tasks: BackgroundTasks,
    request: Request,
) -> dict[str, Any]:
    """Validate PGN strictly and launch a cancellable game analysis job."""
    if req.profile_name not in request.app.state.settings.profiles.profiles:
        raise HTTPException(status_code=422, detail={"code": "UNKNOWN_PROFILE"})
    try:
        ingested = ingest_pgn(
            req.pgn,
            rule_config=req.rule_config,
            analysis_cutoff_ply=req.analysis_cutoff_ply,
            is_ephemeral=req.is_ephemeral,
        )
    except IngestError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": exc.code, "detail": exc.detail},
        ) from exc

    manager: JobManager = request.app.state.job_manager
    total = len(ingested.moves_uci)
    if req.max_decisions is not None:
        total = min(total, req.max_decisions)
    try:
        job = manager.create(
            owner=request.state.owner,
            game_id=ingested.context.game_id,
            total_plies=total,
            is_ephemeral=req.is_ephemeral,
        )
    except JobCapacityError as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "JOB_CAPACITY_EXHAUSTED", "detail": str(exc)},
        ) from exc
    background_tasks.add_task(_dispatch_game_job, job, req, request.app.state, request.state.request_id)
    return {
        "job_id": job.job_id,
        "game_id": job.game_id,
        "status": job.status,
        "is_ephemeral": job.is_ephemeral,
        "total_plies": job.total_plies,
    }


def _likely_replies(
    req: CompareRequest, app_state: Any, children: tuple[PositionHistory, ...],
) -> tuple[list[HumanPolicy], int, list[str]]:
    """Predict the opponent's replies to each candidate, with new inference runs and degradations."""
    if not req.maia3_enabled:
        return [], 0, []
    maia = _get_or_init_maia(app_state)
    if maia is None:
        return [], 0, [app_state.maia_failure or "MAIA3_UNAVAILABLE"]
    policies, batches = [], 0
    for child in children:
        # The opponent moves next, so the ratings swap sides.
        policy, inferred = human_policy(
            getattr(app_state, "result_cache", None), maia, child,
            self_elo=req.oppo_elo, oppo_elo=req.self_elo, is_hypothetical_elo=req.is_hypothetical_elo,
            limits=getattr(app_state, "engine_limits", None),
        )
        policies.append(policy)
        batches += int(inferred and policy.status == "AVAILABLE")
    missing = sorted({
        "MAIA3_" + reason for policy in policies if policy.status != "AVAILABLE"
        for reason in policy.evidence_tag.conditions
    })
    return policies, batches, missing


def _compare_sync(req: CompareRequest, app_state: Any, *, request_id: str | None = None) -> dict[str, Any]:
    started = time.perf_counter()
    request_id = request_id or uuid4().hex
    try:
        ingested = ingest_fen(
            req.fen,
            moves=req.moves_uci,
            rule_config=req.rule_config,
            is_ephemeral=True,
        )
    except IngestError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": exc.code, "detail": exc.detail},
        ) from exc

    history = ingested.histories[-1]
    cache = getattr(app_state, "result_cache", None)
    legal_actions = enumerate_legal(cache, history, req.rule_config)
    by_uci: dict[str, DecisionAction] = {
        a.move_uci: a
        for a in legal_actions
        if a.kind == DecisionActionKind.PLAY_MOVE and a.move_uci is not None
    }
    if req.action_a_uci not in by_uci:
        raise HTTPException(
            status_code=422,
            detail={"code": "ILLEGAL_MOVE", "detail": f"action_a_uci {req.action_a_uci!r} is illegal"},
        )
    if req.action_b_uci not in by_uci:
        raise HTTPException(
            status_code=422,
            detail={"code": "ILLEGAL_MOVE", "detail": f"action_b_uci {req.action_b_uci!r} is illegal"},
        )

    action_a = by_uci[req.action_a_uci]
    action_b = by_uci[req.action_b_uci]
    if action_a.action_id == action_b.action_id:
        raise HTTPException(status_code=422, detail={"code": "IDENTICAL_ACTIONS"})
    pool = _get_or_init_stockfish(app_state) if req.stockfish_enabled else None
    if pool is not None:
        pool = request_pool(app_state, pool, cache=cache)
    objective_available = pool is not None
    pair_searches = []
    if pool is not None:
        profile = app_state.settings.profiles.profiles["fast"]
        remaining = profile.max_nodes_per_game
        for phase, budget in ((3, profile.baseline_nodes), (4, profile.confirmation_nodes)):
            if remaining < 2 * max(MIN_SEARCH_NODES, budget):
                break
            for action in (action_a, action_b):
                if remaining < max(MIN_SEARCH_NODES, budget):
                    break
                result = pool.search_sync(
                    history, node_budget=budget, multipv=1, restricted_root_move=action.move_uci,
                    clear_hash=True, phase=phase, root_side=history.current_position.turn,
                )
                pair_searches.append(result)
                remaining = 0 if search_stops_session(result) else remaining - result.nodes_searched

    reply_searches = []
    critical_replies = []
    if pool is not None:
        for action in (action_a, action_b):
            if remaining < max(MIN_SEARCH_NODES, profile.baseline_nodes):
                break
            child = advance_history(history, action.move_uci)
            if not enumerate_decision_actions(child, req.rule_config):
                continue
            result = pool.search_sync(
                child, node_budget=profile.baseline_nodes, multipv=profile.multipv,
                clear_hash=True, phase=4, root_side=history.current_position.turn,
            )
            reply_searches.append(result)
            remaining = 0 if search_stops_session(result) else remaining - result.nodes_searched
        for result in reply_searches:
            if result.status == "COMPLETE":
                critical_replies.extend(pv.moves_uci[0] for pv in result.lines if pv.moves_uci)
        objective_available = len(pair_searches) == 4 and all(s.status == "COMPLETE" for s in pair_searches)

    # A finished game has no reply to predict.
    children = tuple(
        child for child in (advance_history(history, a.move_uci) for a in (action_a, action_b))
        if adjudicate_terminal(child, req.rule_config) is None
    )
    policies, maia_batches, maia_missing = _likely_replies(req, app_state, children)
    likely = next((policy for policy in policies if policy.status == "AVAILABLE"), None)
    bundle = compare_counterfactual(
        history,
        action_a,
        action_b,
        critical_opponent_replies=tuple(dict.fromkeys(critical_replies)),
        objective_engine_available=objective_available,
        stockfish_pool=pool,
        # Exact endings count as objective evidence, so a rules-only comparison leaves them out.
        syzygy=getattr(app_state, "tablebase", None) if pool is not None else None,
        profile=profile if pool is not None else None,
        node_cap=remaining if pool is not None else None,
        rule_config=req.rule_config,
        reply_policies=policies,
    )
    hyps = generate_and_rank_hypotheses(
        bundle.comparison,
        history=history,
        action_a=action_a,
        action_b=action_b,
        resource_accesses=bundle.resource_accesses,
        threats=bundle.threats,
        learner_rating=req.self_elo,
    )
    audit_store: AuditStore | None = getattr(app_state, "audit_store", None)
    discovery = tuple(
        (action.move_uci, test["reply_uci"])
        for test in bundle.comparison.same_response_tests
        for action, label in ((action_a, "after_a"), (action_b, "after_b"))
        if test[label]["legal"]
    )
    confirmed_values = {
        s.restricted_root_move: s.lines[0].evaluation.expected_score
        for s in pair_searches if s.phase == 4 and s.status == "COMPLETE"
        and s.lines and s.lines[0].evaluation.expected_score is not None
    }
    falsified = []
    challenges = []
    for hyp in hyps:
        res = falsify_hypothesis(
            hyp,
            bundle.comparison,
            history=history,
            action_a=action_a,
            action_b=action_b,
            discovery_continuations=discovery,
            candidate_evals_e=confirmed_values if len(confirmed_values) == 2 else None,
            audit_store=audit_store,
        )
        challenges.append(asdict(res))
        falsified.append(
            hyp.model_copy(
                update={
                    "falsification_outcome": res.outcome,
                    "counterexamples_found": res.counterexamples_found,
                }
            )
        )
    # A challenge can refute the leader, so rank again on the final outcomes.
    ranked = rank_hypotheses(falsified)
    strength = assess_mechanism_strength(
        ranked,
        bundle.comparison,
        objective_available=objective_available,
        searches=pair_searches,
        history=history,
    )
    registry = app_state.settings.concepts_registry
    fingerprint = compute_dependency_fingerprint(
        root_history_id=history.history_id, rule_config=req.rule_config,
        engine_rev=pool.engine_config.binary_sha256 if pool else "none",
        checkpoint_rev=likely.checkpoint_sha256 if likely is not None else "none",
        concept_registry_ver=registry.version, detector_versions={"tactics": "1.0.0"},
    )
    config = pool.engine_config if pool is not None else None
    versions, digests = engine_versions(config, likely), artifact_digests(config, likely)
    failed_checks: list[str] = []
    publication = publish_board_contrast(
        history, action_a, action_b, registry=registry, fingerprint=fingerprint,
        game_id=history.history_id, decision_id=bundle.comparison.decision_id,
        rating=req.self_elo, hypothetical_rating=req.is_hypothetical_elo, audit_store=audit_store,
        provider_selection=getattr(app_state, "provider_selection", None),
        provider=req.selector_provider,
        request_id=request_id, cache=cache, limits=getattr(app_state, "engine_limits", None),
        engine_versions=versions, artifact_digests=digests, failed_checks=failed_checks,
    )
    searches = (*pair_searches, *reply_searches, *bundle.searches)
    degradations = sorted({s.status for s in searches if s.status != "COMPLETE"} | set(maia_missing))
    unavailable = () if pool is not None else (
        "STOCKFISH_UNAVAILABLE" if req.stockfish_enabled else "STOCKFISH_DISABLED",
    )
    record_request(
        app_state, request_id=request_id, fingerprint=fingerprint, profile_name="fast", started=started,
        versions=versions, digests=digests, nodes_spent=pool.searched_nodes if pool is not None else 0,
        maia_batches=maia_batches, verification_failures=len(failed_checks), abstentions=int(publication is None),
        degradations=(*unavailable, *degradations),
    )
    return {
        "coaching": publication,
        "comparison": bundle.comparison.model_dump(mode="json"),
        "pair_searches": [search.model_dump(mode="json") for search in pair_searches],
        "reply_searches": [search.model_dump(mode="json") for search in reply_searches],
        "probe_searches": [search.model_dump(mode="json") for search in bundle.searches],
        "reply_policies": [policy.model_dump(mode="json") for policy in policies],
        "degradations": degradations,
        "falsification_reports": challenges,
        "hypotheses": [h.model_dump(mode="json") for h in ranked],
        "permitted_claim_strength": strength.model_dump(mode="json"),
        "capabilities_used": {
            "rules": "AVAILABLE",
            "stockfish": "AVAILABLE" if objective_available else "UNAVAILABLE",
            "maia3": "AVAILABLE" if likely is not None else "UNAVAILABLE",
        },
    }


@router.post("/v1/compare", response_model=CompareResponse)
async def compare_actions(req: CompareRequest, request: Request) -> dict[str, Any]:
    """Run direct contrastive comparison between two legal moves (supports rules-only mode)."""
    return await asyncio.to_thread(_compare_sync, req, request.app.state, request_id=request.state.request_id)
