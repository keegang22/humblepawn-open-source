"""Request-bound deterministic publication and downstream wording verification."""

from json import dumps
from typing import Literal

from chess_coach.claims.live import ClaimRequest, compile_live_claims
from chess_coach.comm_plan import (
    APPROVED_STYLE_IDS, PlanSelectionBinding, build_candidate_plans, select_plan_deterministic,
)
from chess_coach.comm_plan.deterministic_adapter import focus_live_claims
from chess_coach.contracts.chess_domain import identity_digest
from chess_coach.contracts.communication import (
    CoachingReport, ExplanationPlan, VerificationResult, VerificationViolation,
)
from chess_coach.renderer import RenderedDraft, render_explanation_plan

from . import audit_and_seal_report


def live_plan_binding(request: ClaimRequest) -> PlanSelectionBinding:
    return PlanSelectionBinding(
        game_id=request.game_id, position_id=request.history.current_position.position_id,
        analysis_revision=request.analysis_revision, player_profile_hash=request.player_profile_hash,
        evidence_set_hash=request.fingerprint,
    )


def live_candidate_plans(request, claims):
    if not claims:
        return ()
    plans = build_candidate_plans(
        binding=live_plan_binding(request),
        approved_claims=focus_live_claims(claims), learner_rating=request.learner_rating, complete=True,
    )
    # Plans that read the same are one choice, so a paid selector is never asked to pick between them.
    distinct = {}
    for plan in sorted(plans, key=lambda item: -item.priority_score):
        draft = render_explanation_plan(plan, claims, complete=True)
        distinct.setdefault(tuple((section["section"], section["text"]) for section in draft.sections), plan)
    return tuple(plan for plan in plans if plan in distinct.values())


def plan_claims(plan, claims):
    selected = set(plan.ordered_claim_ids)
    return tuple(claim for claim in claims if claim.claim_id in selected)


def _severity(claims):
    return {
        "exact_decision_regret": {
            "action_id": claim.slot_values["action"],
            "lower": claim.slot_values["regret"], "upper": claim.slot_values["regret"],
        }
        for claim in claims if claim.template_key == "exact_decision_regret"
    }


def _same_content(expected, received) -> bool:
    try:
        return dumps(expected, sort_keys=True, allow_nan=False) == dumps(received, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError):
        return False


def prepare_live_report(request: ClaimRequest):
    """Select a complete plan from live claims without calling an external provider."""
    claims = compile_live_claims(request)
    plans = live_candidate_plans(request, claims)
    if not plans:
        return None
    plan = select_plan_deterministic(plans).selected_plan
    return plan, plan_claims(plan, claims), _severity(claims)


def audit_live_report(
    request: ClaimRequest, plan: ExplanationPlan, draft: RenderedDraft, *, severity_breakdown=None,
    selection_provider: Literal["deterministic", "openai", "gemini"] = "deterministic",
) -> CoachingReport:
    """Reject mismatched request context, altered severity or any ungrounded clause."""
    claims = compile_live_claims(request)
    severity = _severity(claims)
    report = audit_and_seal_report(
        draft=draft, plan=plan, approved_claims=claims, decision_id=request.decision_id,
        selection_provider=selection_provider, root_history=request.history, expected_fingerprint=request.fingerprint,
        severity_breakdown=severity, allow_repair=False, complete=True,
    )
    violations = list(report.verification_result.violations)
    if plan not in live_candidate_plans(request, claims) or draft.style_id not in APPROVED_STYLE_IDS or draft.detail_level != plan.detail_level:
        violations.append(VerificationViolation(code="STALE_CLAIM_ID", severity="ERROR",
                                                detail="Plan is outside the live request", offending_id=plan.plan_id))
    if not _same_content(severity, {} if severity_breakdown is None else severity_breakdown):
        violations.append(VerificationViolation(code="ARITHMETIC_MISMATCH", severity="ERROR",
                                                detail="Severity differs from the verified claims", offending_id=plan.plan_id))
    if set(plan.ordered_claim_ids) != {trace["claim_id"] for trace in report.clause_traces
                                      if trace["section"] != "recognition_question"}:
        violations.append(VerificationViolation(code="STALE_CLAIM_ID", severity="ERROR",
                                                detail="Report omitted an approved claim", offending_id=plan.plan_id))
    if not violations:
        return report
    result = report.verification_result.model_copy(update={
        "passed": False, "violations": tuple(violations),
        "verification_id": identity_digest("rejected_report", report.report_id,
                                           [item.model_dump(mode="json") for item in violations]),
        "abstained_sections": tuple(plan.ordered_sections),
    })
    return report.model_copy(update={
        "sections": (), "clause_traces": (), "severity_breakdown": {}, "verification_result": result,
    })


def accepts_styled_report(request: ClaimRequest, plan: ExplanationPlan, report: CoachingReport) -> bool:
    """Allow only faithful realizations from the supported deterministic style vocabulary."""
    claims = compile_live_claims(request)
    if not claims or plan not in live_candidate_plans(request, claims):
        return False
    for style in APPROVED_STYLE_IDS:
        draft = render_explanation_plan(plan, claims, style_id=style, complete=True)
        expected = audit_live_report(
            request, plan, draft, severity_breakdown=report.severity_breakdown,
            selection_provider=report.selection_provider,
        )
        if expected.verification_result.passed and _same_content(expected.model_dump(), report.model_dump()):
            return True
    return False


def verify_received_report(request: ClaimRequest, plan: ExplanationPlan, report: CoachingReport) -> VerificationResult:
    """Rebuild a report from its evidence. Its own verification result carries no weight."""
    passed = accepts_styled_report(request, plan, report)
    violations = () if passed else (VerificationViolation(
        code="REPORT_NOT_REPRODUCIBLE", severity="ERROR",
        detail="Report does not match any rendering of its verified evidence", offending_id=report.report_id,
    ),)
    return VerificationResult(
        verification_id=identity_digest("received_report", report.model_dump(mode="json"), request.fingerprint, passed),
        target_artifact_id=report.report_id, passed=passed, violations=violations,
        checked_procedures=("explanation_certificate", "claim_reconstruction", "clause_audit", "report_rebuild"),
        repaired=False, abstained_sections=(),
    )
