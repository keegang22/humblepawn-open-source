"""08. Search-stability tracking and non-transitive tolerance classification (REQ-011).

All practical acceptability checks compare each candidate DIRECTLY against the single
fixed confirmed reference action a_ref — NEVER chaining pairwise tolerances.
"""

from __future__ import annotations

from collections.abc import Sequence

from chess_coach.config import Thresholds, load_settings
from chess_coach.contracts.epistemic import StabilityClass
from chess_coach.contracts.oracles import (
    EvaluationScore,
    SearchResult,
    SearchStability,
)
from chess_coach.decision import compute_e_sf_from_score
from chess_coach.eval_norm import certified_utility_interval


def is_practically_acceptable(
    ref_eval: EvaluationScore,
    candidate_eval: EvaluationScore,
    *,
    tau_e: float = 0.03,
    ref_utility_interval: tuple[float, float] | None = None,
    candidate_utility_interval: tuple[float, float] | None = None,
) -> bool:
    """Direct comparison against fixed a_ref: E_SF(a_ref) - E_SF(a) <= tau_e and no exact-outcome loss."""
    if ref_eval.perspective != candidate_eval.perspective:
        raise ValueError("WRONG_PERSPECTIVE")
    ref_bounds = (
        ref_utility_interval
        if ref_utility_interval is not None
        else certified_utility_interval(ref_eval)
    )
    cand_bounds = (
        candidate_utility_interval
        if candidate_utility_interval is not None
        else certified_utility_interval(candidate_eval)
    )
    # Exact-outcome loss: L(a_ref) > H(a)
    if ref_bounds[0] > cand_bounds[1]:
        return False

    e_ref, _ = compute_e_sf_from_score(ref_eval)
    e_cand, _ = compute_e_sf_from_score(candidate_eval)
    if e_ref is None or e_cand is None:
        return False
    return (e_ref - e_cand) <= tau_e + 1e-12


def classify_candidates_against_ref(
    ref_action_id: str,
    candidate_evals: dict[str, EvaluationScore],
    *,
    tau_e: float = 0.03,
    utility_intervals: dict[str, tuple[float, float]] | None = None,
) -> dict[str, bool]:
    """Classify every candidate directly against fixed a_ref (strictly non-transitive)."""
    if ref_action_id not in candidate_evals:
        raise ValueError(f"reference action {ref_action_id!r} missing from candidate_evals")
    ref_eval = candidate_evals[ref_action_id]
    ref_iv = utility_intervals.get(ref_action_id) if utility_intervals else None
    result: dict[str, bool] = {}
    for aid, ev in candidate_evals.items():
        if aid == ref_action_id:
            result[aid] = True
            continue
        cand_iv = utility_intervals.get(aid) if utility_intervals else None
        result[aid] = is_practically_acceptable(
            ref_eval,
            ev,
            tau_e=tau_e,
            ref_utility_interval=ref_iv,
            candidate_utility_interval=cand_iv,
        )
    return result


def evaluate_search_stability(
    decision_id: str,
    *,
    ref_action_id: str,
    target_action_id: str,
    phase_evals: Sequence[dict[str, EvaluationScore]],
    phase_results: Sequence[SearchResult] = (),
    utility_intervals: dict[str, tuple[float, float]] | None = None,
    thresholds: Thresholds | None = None,
) -> SearchStability:
    """Track ranking, signed-gap, outcome, PV-head, and candidate-set stability across phases."""
    if len({e.perspective for phase in phase_evals for e in phase.values()}) > 1:
        raise ValueError("WRONG_PERSPECTIVE")
    cfg = thresholds if thresholds is not None else load_settings().thresholds

    if any(r.status != "COMPLETE" for r in phase_results) or not phase_evals:
        return SearchStability(
            decision_id=decision_id,
            stability_class=StabilityClass.INSUFFICIENT_EVIDENCE,
            ranking_stable=False,
            signed_gap_stable=False,
            outcome_stable=False,
            pv_head_stable=False,
            refutation_persistent=False,
            candidate_set_stable=False,
            budget_sensitivity_delta_e=None,
            direct_gap_to_ref_e=None,
        )

    latest = phase_evals[-1]
    if ref_action_id not in latest or target_action_id not in latest:
        return SearchStability(
            decision_id=decision_id,
            stability_class=StabilityClass.INSUFFICIENT_EVIDENCE,
            ranking_stable=False,
            signed_gap_stable=False,
            outcome_stable=False,
            pv_head_stable=False,
            refutation_persistent=False,
            candidate_set_stable=False,
            budget_sensitivity_delta_e=None,
            direct_gap_to_ref_e=None,
        )

    # Check certified proven superiority first
    ref_iv = (
        utility_intervals[ref_action_id]
        if utility_intervals and ref_action_id in utility_intervals
        else certified_utility_interval(latest[ref_action_id])
    )
    tgt_iv = (
        utility_intervals[target_action_id]
        if utility_intervals and target_action_id in utility_intervals
        else certified_utility_interval(latest[target_action_id])
    )
    proven_superior = ref_iv[0] > tgt_iv[1]

    gaps: list[float] = []
    for snapshot in phase_evals:
        if ref_action_id in snapshot and target_action_id in snapshot:
            er, _ = compute_e_sf_from_score(snapshot[ref_action_id])
            et, _ = compute_e_sf_from_score(snapshot[target_action_id])
            if er is not None and et is not None:
                gaps.append(round(er - et, 12))

    direct_gap = gaps[-1] if gaps else None
    drift = round(max(gaps) - min(gaps), 12) if len(gaps) >= 2 else None

    ranking_stable = len(gaps) >= 2 and all(g >= -1e-12 for g in gaps)
    signed_gap_stable = drift is not None and drift <= cfg.max_confirmation_gap_drift_e + 1e-12

    # PV head stability across SearchResults for the same root move (if multiple phases present)
    pv_heads: list[str] = []
    refutation_moves: list[str] = []
    for sr in phase_results:
        if sr.lines and sr.lines[0].moves_uci:
            if sr.restricted_root_move is None:
                pv_heads.append(sr.lines[0].moves_uci[0])
            if (len(sr.lines[0].moves_uci) >= 2
                    and "play:" + sr.lines[0].moves_uci[0] == target_action_id):
                refutation_moves.append(sr.lines[0].moves_uci[1])
    pv_head_stable = len(set(pv_heads)) <= 1 if pv_heads else True
    refutation_persistent = len(refutation_moves) >= 2 and len(set(refutation_moves)) == 1

    candidate_sets = [frozenset(snap.keys()) for snap in phase_evals]
    candidate_set_stable = len(set(candidate_sets)) <= 1 if len(candidate_sets) <= 1 else (
        candidate_sets[-1].issuperset(candidate_sets[0])
    )

    outcome_stable = ranking_stable and signed_gap_stable

    if proven_superior:
        sclass = StabilityClass.PROVEN_SUPERIOR
    elif direct_gap is None or len(gaps) < 2:
        sclass = StabilityClass.INSUFFICIENT_EVIDENCE
    elif not ranking_stable or not signed_gap_stable or not pv_head_stable:
        sclass = StabilityClass.UNSTABLE
    elif is_practically_acceptable(
        latest[ref_action_id],
        latest[target_action_id],
        tau_e=cfg.practical_tolerance_e,
        ref_utility_interval=ref_iv,
        candidate_utility_interval=tgt_iv,
    ):
        sclass = StabilityClass.WITHIN_PRACTICAL_TOLERANCE
    else:
        sclass = StabilityClass.SEARCH_PREFERRED

    return SearchStability(
        decision_id=decision_id,
        stability_class=sclass,
        ranking_stable=ranking_stable,
        signed_gap_stable=signed_gap_stable,
        outcome_stable=outcome_stable,
        pv_head_stable=pv_head_stable,
        refutation_persistent=refutation_persistent,
        candidate_set_stable=candidate_set_stable,
        budget_sensitivity_delta_e=drift,
        direct_gap_to_ref_e=direct_gap,
    )


__all__ = [
    "classify_candidates_against_ref",
    "evaluate_search_stability",
    "is_practically_acceptable",
]
