"""09. Pure mathematical decision engine (E_SF, R_E, R_cp, sound regret, 7-axis severity)."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from math import nextafter
from typing import Literal

from chess_coach.config import Thresholds, load_settings
from chess_coach.contracts.epistemic import EvalType
from chess_coach.eval_norm import CERTIFIED_EVAL_TYPES
from chess_coach.contracts.oracles import (
    EvaluationScore,
    PolicyCoverage,
    RegretBounds,
    SearchStability,
)

ActionScope = Literal["BOARD_MOVE_ONLY", "COMPLETE_DECISION"]
RegretKind = Literal[
    "PROVEN_OUTCOME",
    "ESTIMATED_ENGINE",
    "CANDIDATE_RESTRICTED",
    "UNRESOLVED",
]


@dataclass(frozen=True)
class SeverityBreakdown:
    """Seven strictly orthogonal severity axes (Section 7 Algorithm 8, REQ-013)."""

    objective_deterioration: str
    outcome_transition: str
    tactical_consequence: str
    conversion_difficulty: str
    defensive_difficulty: str
    human_findability: str
    educational_significance: str
    provisional_uncalibrated: bool = True

    def as_dict(self) -> dict[str, object]:
        return {
            "objective_deterioration": self.objective_deterioration,
            "outcome_transition": self.outcome_transition,
            "tactical_consequence": self.tactical_consequence,
            "conversion_difficulty": self.conversion_difficulty,
            "defensive_difficulty": self.defensive_difficulty,
            "human_findability": self.human_findability,
            "educational_significance": self.educational_significance,
            "provisional_uncalibrated": self.provisional_uncalibrated,
        }


def compute_e_sf(win_permille: int, draw_permille: int, loss_permille: int) -> float:
    """Compute E_SF = (w + 0.5 * d) / 1000 from validated permille WDL integers (REQ-012)."""
    for val in (win_permille, draw_permille, loss_permille):
        if isinstance(val, bool) or not isinstance(val, int) or val < 0 or val > 1000:
            raise ValueError(f"WDL permille component must be an integer in [0, 1000], got {val!r}")
    if win_permille + draw_permille + loss_permille != 1000:
        raise ValueError(
            f"WDL permille must sum to 1000, got {win_permille + draw_permille + loss_permille}"
        )
    return (win_permille + 0.5 * draw_permille) / 1000.0


def compute_e_sf_from_score(score: EvaluationScore) -> tuple[float | None, str | None]:
    """Extract E_SF strictly from native WDL; never substitute a centipawn sigmoid."""
    if score.wdl is not None and score.wdl.perspective != score.perspective:
        raise ValueError("WRONG_PERSPECTIVE: WDL differs from evaluation")
    if score.wdl is None:
        return None, "WDL_UNAVAILABLE"
    return (
        compute_e_sf(
            score.wdl.win_permille,
            score.wdl.draw_permille,
            score.wdl.loss_permille,
        ),
        None,
    )


def compute_search_opportunity_loss(
    ref_eval: EvaluationScore,
    action_eval: EvaluationScore,
) -> tuple[float | None, int | None, bool]:
    """Compute signed R_E and R_cp without clamping negative discrepancies to zero (Section 6B).

    Returns (r_e_signed, r_cp_signed, ranking_contradiction_detected).
    R_cp is computed ONLY when both scores carry EvalType.ENGINE_FINITE_EVALUATION.
    """
    if ref_eval.perspective != action_eval.perspective:
        raise ValueError("WRONG_PERSPECTIVE: normalize both scores to the root before comparison")
    e_ref, _ = compute_e_sf_from_score(ref_eval)
    e_act, _ = compute_e_sf_from_score(action_eval)
    r_e_signed: float | None = None
    if e_ref is not None and e_act is not None:
        r_e_signed = round(e_ref - e_act, 12)

    r_cp_signed: int | None = None
    if (
        ref_eval.eval_type == EvalType.ENGINE_FINITE_EVALUATION
        and action_eval.eval_type == EvalType.ENGINE_FINITE_EVALUATION
        and ref_eval.cp is not None
        and action_eval.cp is not None
    ):
        r_cp_signed = ref_eval.cp - action_eval.cp

    contradiction = False
    if r_e_signed is not None and r_e_signed < 0.0:
        contradiction = True
    elif r_cp_signed is not None and r_cp_signed < 0:
        contradiction = True

    return r_e_signed, r_cp_signed, contradiction


def _outward_regret_difference(high: float, low: float, *, upper: bool) -> float:
    if high <= low:
        return 0.0
    exact = Fraction(high) - Fraction(low)
    rounded = float(exact)
    if upper and rounded < exact:
        return nextafter(rounded, 1.0)
    if not upper and rounded > exact:
        return nextafter(rounded, 0.0)
    return rounded


def compute_sound_regret_interval(
    action_id: str,
    utility_intervals: dict[str, tuple[float, float]],
) -> tuple[float, float, tuple[str, ...]]:
    """Compute sound exact-outcome regret bounds [R_lower(a), R_upper(a)] (Section 6C).

    - Validates 0 <= L_i <= H_i <= 1 for every action i.
    - When |A| == 1, returns (0.0, 0.0, ()).
    - When |A| >= 2:
        R_lower(a) = max(0, max_{i != a} L_i - H_a)
        R_upper(a) = max(0, max_{i != a} H_i - L_a)
      witness_action_ids lists every i != a certifying L_i > H_a.
    """
    if action_id not in utility_intervals:
        raise ValueError(f"action_id {action_id!r} missing from utility_intervals")
    for aid, (low, high) in utility_intervals.items():
        if not (0.0 <= low <= high <= 1.0):
            raise ValueError(f"invalid utility interval for {aid!r}: ({low}, {high})")

    if len(utility_intervals) == 1:
        return 0.0, 0.0, ()

    low_a, high_a = utility_intervals[action_id]
    others = [(aid, bounds) for aid, bounds in utility_intervals.items() if aid != action_id]
    max_other_low = max(b[0] for _, b in others)
    max_other_high = max(b[1] for _, b in others)
    r_lower = _outward_regret_difference(max_other_low, high_a, upper=False)
    r_upper = _outward_regret_difference(max_other_high, low_a, upper=True)
    witnesses = tuple(sorted(aid for aid, (low_i, _) in others if low_i > high_a))
    return r_lower, r_upper, witnesses


def compute_regret_bounds(
    action_id: str,
    *,
    action_scope: ActionScope,
    utility_intervals: dict[str, tuple[float, float]] | None = None,
    reference_action_id: str | None = None,
    ref_eval: EvaluationScore | None = None,
    action_eval: EvaluationScore | None = None,
    challenger_outperformed: bool = False,
    candidate_restricted: bool = False,
) -> RegretBounds:
    """Build a typed RegretBounds contract separating exact outcome vs search regret."""
    r_lower: float | None = None
    r_upper: float | None = None
    witnesses: tuple[str, ...] = ()
    has_proven = False

    if utility_intervals is not None and action_id in utility_intervals:
        r_lower, r_upper, witnesses = compute_sound_regret_interval(action_id, utility_intervals)
        if len(utility_intervals) == 1 or r_lower > 0.0 or r_lower == r_upper:
            has_proven = True

    r_e_signed: float | None = None
    r_cp_signed: int | None = None
    contradiction = challenger_outperformed
    if ref_eval is not None and action_eval is not None:
        r_e_signed, r_cp_signed, loss_contradiction = compute_search_opportunity_loss(
            ref_eval, action_eval
        )
        contradiction = contradiction or loss_contradiction

    if has_proven:
        regret_kind: RegretKind = "PROVEN_OUTCOME"
    elif contradiction:
        regret_kind = "UNRESOLVED"
    elif r_e_signed is not None or r_cp_signed is not None:
        regret_kind = "CANDIDATE_RESTRICTED" if candidate_restricted else "ESTIMATED_ENGINE"
    else:
        regret_kind = "UNRESOLVED"

    return RegretBounds(
        action_id=action_id,
        action_scope=action_scope,
        regret_kind=regret_kind,
        reference_action_id=reference_action_id,
        r_e_signed=r_e_signed,
        r_cp_signed=r_cp_signed,
        r_lower=r_lower,
        r_upper=r_upper,
        ranking_contradiction_detected=contradiction,
        witness_action_ids=witnesses,
    )


def _outcome_bucket(
    score: EvaluationScore | None, bands: tuple[float, float],
) -> str | None:
    if score is None:
        return None
    if score.eval_type in {EvalType.TERMINAL_CHECKMATE, EvalType.PROVEN_BOUNDED_MATE, EvalType.ENGINE_MATE_ESTIMATE}:
        return "WINNING" if score.mate_delivering else "LOSING"
    if score.eval_type in {
        EvalType.TERMINAL_STALEMATE,
        EvalType.TERMINAL_RULE_DRAW,
        EvalType.AVAILABLE_DRAW_CLAIM,
    }:
        return "DRAWN"
    if score.eval_type == EvalType.EXACT_TABLEBASE_RESULT:
        if score.tb_wdl == 2:
            return "WINNING"
        if score.tb_wdl == 0:
            return "DRAWN"
        if score.tb_wdl == -2:
            return "LOSING"
    if score.expected_score is not None:
        if score.expected_score >= bands[1]:
            return "WINNING"
        if score.expected_score <= bands[0]:
            return "LOSING"
        return "EQUAL_OR_DRAWN"
    return None


def classify_multi_axis_severity(
    *,
    regret: RegretBounds | None = None,
    stability: SearchStability | None = None,
    ref_eval: EvaluationScore | None = None,
    played_eval: EvaluationScore | None = None,
    has_validated_tactical_consequence: bool | None = None,
    acceptable_alternative_count: int | None = None,
    policy_coverage: PolicyCoverage | None = None,
    has_verified_teaching_concept: bool = False,
    thresholds: Thresholds | None = None,
) -> SeverityBreakdown:
    """Classify decision significance across 7 strictly orthogonal axes (REQ-013)."""
    cfg = thresholds if thresholds is not None else load_settings().thresholds
    missing = cfg.missing_axis

    stable_gap = stability is not None and stability.ranking_stable and stability.signed_gap_stable
    stable_outcome = stable_gap and stability.outcome_stable
    if acceptable_alternative_count is not None and acceptable_alternative_count < 0:
        raise ValueError("Acceptable alternative count must be non-negative")

    # 1. Objective deterioration
    if regret is None:
        obj_axis = missing
    elif regret.r_lower is not None and regret.r_lower >= 0.5:
        obj_axis = "DECISIVE_PROVEN_LOSS"
    elif regret.r_upper == 0.0:
        obj_axis = "NONE"
    elif regret.r_lower is not None and regret.r_lower > 0.0:
        obj_axis = "PROVEN_LOSS"
    elif not stable_gap or regret.regret_kind == "UNRESOLVED" or regret.r_e_signed is None:
        obj_axis = missing
    elif regret.r_e_signed <= cfg.subtle_floor_e:
        obj_axis = "NEGLIGIBLE"
    elif regret.r_e_signed <= cfg.practical_tolerance_e:
        obj_axis = "SUBTLE"
    elif regret.r_e_signed <= cfg.objective_loss_e_bands[0]:
        obj_axis = "MODERATE"
    elif regret.r_e_signed <= cfg.objective_loss_e_bands[1]:
        obj_axis = "SEVERE"
    else:
        obj_axis = "DECISIVE"

    # 2. Outcome transition (winning-to-winning stays NO_TRANSITION even on large cp drop!)
    ref_bucket = _outcome_bucket(ref_eval, cfg.outcome_expected_score_bands) if ref_eval is not None and (
        ref_eval.eval_type in CERTIFIED_EVAL_TYPES or stable_outcome
    ) else None
    played_bucket = _outcome_bucket(played_eval, cfg.outcome_expected_score_bands) if played_eval is not None and (
        played_eval.eval_type in CERTIFIED_EVAL_TYPES or stable_outcome
    ) else None
    if ref_bucket is None or played_bucket is None:
        outcome_axis = missing
    elif ref_bucket == played_bucket:
        outcome_axis = f"NO_TRANSITION_{ref_bucket}_TO_{played_bucket}"
    else:
        outcome_axis = f"{ref_bucket}_TO_{played_bucket}"

    # 3. Tactical consequence
    if has_validated_tactical_consequence is None:
        tactical_axis = missing
    elif has_validated_tactical_consequence:
        tactical_axis = "VALIDATED_TACTICAL_CONSEQUENCE"
    else:
        tactical_axis = "NONE_DETECTED"

    # 4. Conversion difficulty & 5. Defensive difficulty
    if ref_bucket is None or not acceptable_alternative_count:
        conv_axis = missing
        def_axis = missing
    else:
        if ref_bucket == "WINNING":
            conv_axis = (
                "NARROW_WINNING_PATH"
                if acceptable_alternative_count <= 1
                else "MULTIPLE_WINNING_PATHS"
            )
            def_axis = "NOT_DEFENSIVE"
        elif ref_bucket in {"EQUAL_OR_DRAWN", "DRAWN"}:
            conv_axis = "NOT_WINNING"
            def_axis = (
                "ONLY_EXAMINED_DEFENSE"
                if acceptable_alternative_count <= 1
                else "MULTIPLE_DEFENSES"
            )
        else:
            conv_axis = "NOT_WINNING"
            def_axis = "ALREADY_LOSING"

    # 6. Human findability (coverage-aware interval when Maia-3 policy is available)
    if policy_coverage is None:
        find_axis = missing
    elif policy_coverage.f_good_upper < cfg.findability_mass_bands[0]:
        find_axis = "VERY_HARD_TO_FIND"
    elif policy_coverage.f_good_lower >= cfg.findability_mass_bands[1]:
        find_axis = "HIGH_FINDABILITY"
    else:
        find_axis = f"INTERVAL_{policy_coverage.f_good_lower:.2f}_{policy_coverage.f_good_upper:.2f}"

    # 7. Educational significance (includes stable subtle 10-30 cp shifts with verified concepts!)
    cp_low, cp_high = cfg.stable_subtle_cp
    is_stable_subtle_cp = (
        regret is not None
        and regret.r_cp_signed is not None
        and cp_low <= regret.r_cp_signed <= cp_high
        and stable_gap
    )
    if has_verified_teaching_concept and (
        is_stable_subtle_cp
        or obj_axis in {"SUBTLE", "MODERATE", "SEVERE", "DECISIVE", "DECISIVE_PROVEN_LOSS", "PROVEN_LOSS"}
    ):
        edu_axis = "HIGH_EDUCATIONAL_VALUE"
    elif obj_axis in {"SEVERE", "DECISIVE", "DECISIVE_PROVEN_LOSS", "PROVEN_LOSS"}:
        edu_axis = "MODERATE_EDUCATIONAL_VALUE"
    elif obj_axis == missing:
        edu_axis = missing
    else:
        edu_axis = "LOW_EDUCATIONAL_VALUE"

    return SeverityBreakdown(
        objective_deterioration=obj_axis,
        outcome_transition=outcome_axis,
        tactical_consequence=tactical_axis,
        conversion_difficulty=conv_axis,
        defensive_difficulty=def_axis,
        human_findability=find_axis,
        educational_significance=edu_axis,
        provisional_uncalibrated=cfg.provisional_uncalibrated,
    )


__all__ = [
    "ActionScope",
    "RegretKind",
    "SeverityBreakdown",
    "classify_multi_axis_severity",
    "compute_e_sf",
    "compute_e_sf_from_score",
    "compute_regret_bounds",
    "compute_search_opportunity_loss",
    "compute_sound_regret_interval",
]
