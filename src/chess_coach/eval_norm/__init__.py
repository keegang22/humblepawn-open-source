"""07. Typed evaluations, perspective normalization, and Stockfish 19 TB-score separation.

Verified upstream Stockfish 19 constants (tag sf_19, commit edb0d9db6731067ec50ce619ff372b463bc4dd5d):
- Stockfish-sf_19/src/types.h:116: constexpr int MAX_PLY = 246;
- Stockfish-sf_19/src/types.h:157-163:
    VALUE_MATE = 32000
    VALUE_MATE_IN_MAX_PLY = VALUE_MATE - MAX_PLY (31754)
    VALUE_TB = VALUE_MATE_IN_MAX_PLY - 1 (31753)
    VALUE_TB_WIN_IN_MAX_PLY = VALUE_TB - MAX_PLY (31507)
    VALUE_TB_LOSS_IN_MAX_PLY = -VALUE_TB_WIN_IN_MAX_PLY (-31507)
- Stockfish-sf_19/src/score.cpp:36-40:
    When VALUE_TB_WIN_IN_MAX_PLY <= |v| <= VALUE_TB, distance = VALUE_TB - |v| in [0, 246],
    encoded as Tablebase{distance, true} for v > 0 and Tablebase{-distance, false} for v < 0.
- Stockfish-sf_19/src/uci.cpp:566-581 (UCIEngine::format_score):
    constexpr int TB_CP = 20000;
    Tablebase formats as "cp " + ((tb.win ? TB_CP : -TB_CP) - tb.plies),
    giving UCI cp in [19754, 20000] for TB wins and [-20000, -19754] for TB losses.
"""

from __future__ import annotations

from typing import Literal

from chess_coach.contracts.epistemic import (
    EvalType,
    EvidenceTag,
    Perspective,
    Quantifier,
    Scope,
    Side,
    Source,
    Status,
)
from chess_coach.contracts.oracles import Bound, EvaluationScore, WDLDistribution

SF19_MAX_PLY: int = 246
SF19_VALUE_MATE: int = 32000
SF19_VALUE_MATE_IN_MAX_PLY: int = SF19_VALUE_MATE - SF19_MAX_PLY  # 31754
SF19_VALUE_TB: int = SF19_VALUE_MATE_IN_MAX_PLY - 1  # 31753
SF19_VALUE_TB_WIN_IN_MAX_PLY: int = SF19_VALUE_TB - SF19_MAX_PLY  # 31507
SF19_TB_CP: int = 20000
SF19_TB_MIN_ABS_CP: int = SF19_TB_CP - SF19_MAX_PLY  # 19754

CERTIFIED_EVAL_TYPES: frozenset[EvalType] = frozenset(
    {
        EvalType.TERMINAL_CHECKMATE,
        EvalType.TERMINAL_STALEMATE,
        EvalType.TERMINAL_RULE_DRAW,
        EvalType.AVAILABLE_DRAW_CLAIM,
        EvalType.EXACT_TABLEBASE_RESULT,
        EvalType.PROVEN_BOUNDED_MATE,
    }
)


def is_stockfish_tb_cp(raw_cp: int) -> bool:
    """Return True iff raw UCI cp falls inside Stockfish 19's TB_CP encoding band."""
    return SF19_TB_MIN_ABS_CP <= abs(raw_cp) <= SF19_TB_CP


def decode_stockfish_tb_cp(raw_cp: int) -> tuple[Literal[-2, 2], int]:
    """Decode Stockfish 19 UCI tablebase cp into (tb_wdl_sign, search_plies_to_tb)."""
    if not is_stockfish_tb_cp(raw_cp):
        raise ValueError(f"cp value {raw_cp} is outside Stockfish 19 TB band [{SF19_TB_MIN_ABS_CP}, {SF19_TB_CP}]")
    tb_sign: Literal[-2, 2] = 2 if raw_cp > 0 else -2
    plies = SF19_TB_CP - abs(raw_cp)
    return tb_sign, plies


def expected_score_from_wdl(wdl: WDLDistribution) -> float:
    """Compute E_SF = (w + 0.5 * d) / 1000 from a validated WDLDistribution."""
    return (wdl.win_permille + 0.5 * wdl.draw_permille) / 1000.0


def normalize_wdl(
    raw_wdl: tuple[int, int, int],
    *,
    side_to_move: Side,
    root_side: Side,
    perspective: Perspective = "DECISION_MAKER",
    source: Source = Source.STOCKFISH_SEARCH,
) -> WDLDistribution:
    """Normalize a side-to-move permille (w, d, l) tuple into target perspective."""
    w, d, l = raw_wdl
    if perspective == "DECISION_MAKER":
        invert = side_to_move != root_side
    else:
        invert = side_to_move != perspective
    if invert:
        w, l = l, w
    return WDLDistribution(
        win_permille=w,
        draw_permille=d,
        loss_permille=l,
        perspective=perspective,
        source=source,
    )


def flip_bound(bound: Bound | None) -> Bound | None:
    if bound == "LOWERBOUND":
        return "UPPERBOUND"
    if bound == "UPPERBOUND":
        return "LOWERBOUND"
    return bound


def flip_evaluation_perspective(
    score: EvaluationScore,
    new_perspective: Perspective,
) -> EvaluationScore:
    """Invert an EvaluationScore into the opposite side's perspective."""
    flipped_wdl = (
        WDLDistribution(
            win_permille=score.wdl.loss_permille,
            draw_permille=score.wdl.draw_permille,
            loss_permille=score.wdl.win_permille,
            perspective=new_perspective,
            source=score.wdl.source,
        )
        if score.wdl is not None
        else None
    )
    flipped_tb_wdl: Literal[-2, -1, 0, 1, 2] | None = (
        -score.tb_wdl if score.tb_wdl is not None else None  # type: ignore[assignment]
    )
    return EvaluationScore(
        eval_type=score.eval_type,
        perspective=new_perspective,
        cp=-score.cp if score.cp is not None else None,
        mate_in_moves=score.mate_in_moves,
        mate_delivering=(
            not score.mate_delivering if score.mate_delivering is not None else None
        ),
        wdl=flipped_wdl,
        expected_score=(
            round(1.0 - score.expected_score, 12)
            if score.expected_score is not None
            else None
        ),
        tb_wdl=flipped_tb_wdl,
        tb_dtz=-score.tb_dtz if score.tb_dtz is not None else None,
        tb_rounding_ambiguous=score.tb_rounding_ambiguous,
        bound_type=flip_bound(score.bound_type),
        evidence_tag=score.evidence_tag,
    )


def normalize_uci_score(
    raw_score_type: str,
    raw_score_value: int,
    *,
    side_to_move: Side,
    root_side: Side,
    bound: Bound = "EXACT",
    raw_wdl: tuple[int, int, int] | None = None,
    perspective: Perspective = "DECISION_MAKER",
    mate_delivering_if_zero: bool | None = None,
    scope: Scope = Scope.SPECIFIC_ACTION,
    status: Status = Status.SEARCH_SUPPORTED,
) -> EvaluationScore:
    """Convert raw Stockfish 19 UCI score fields into a typed, perspective-normalized EvaluationScore."""
    target_side: Side = root_side if perspective == "DECISION_MAKER" else perspective
    invert = side_to_move != target_side
    effective_bound: Bound = flip_bound(bound) if invert else bound  # type: ignore[assignment]

    wdl_obj: WDLDistribution | None = None
    expected: float | None = None
    if raw_wdl is not None:
        wdl_obj = normalize_wdl(
            raw_wdl,
            side_to_move=side_to_move,
            root_side=root_side,
            perspective=perspective,
            source=Source.STOCKFISH_SEARCH,
        )
        expected = expected_score_from_wdl(wdl_obj)

    tag = EvidenceTag(
        source=Source.STOCKFISH_SEARCH,
        scope=scope,
        status=status,
        quantifier=Quantifier.SOME_EXAMINED,
    )

    if raw_score_type == "mate":
        if raw_score_value == 0:
            if mate_delivering_if_zero is None:
                return EvaluationScore(
                    eval_type=EvalType.UNKNOWN,
                    perspective=perspective,
                    cp=None,
                    mate_in_moves=None,
                    mate_delivering=None,
                    wdl=None,
                    expected_score=None,
                    tb_wdl=None,
                    tb_dtz=None,
                    tb_rounding_ambiguous=False,
                    bound_type=None,
                    evidence_tag=EvidenceTag(
                        source=Source.UNAVAILABLE,
                        scope=scope,
                        status=Status.UNKNOWN,
                        quantifier=Quantifier.EXISTS,
                        conditions=("AMBIGUOUS_MATE_ZERO_SIGN",),
                    ),
                )
            delivering_stm = mate_delivering_if_zero
        else:
            delivering_stm = raw_score_value > 0
        delivering_target = (not delivering_stm) if invert else delivering_stm
        return EvaluationScore(
            eval_type=EvalType.ENGINE_MATE_ESTIMATE,
            perspective=perspective,
            cp=None,
            mate_in_moves=abs(raw_score_value),
            mate_delivering=delivering_target,
            wdl=wdl_obj,
            expected_score=expected,
            tb_wdl=None,
            tb_dtz=None,
            tb_rounding_ambiguous=False,
            bound_type=effective_bound,
            evidence_tag=tag,
        )

    if raw_score_type == "cp":
        if is_stockfish_tb_cp(raw_score_value):
            tb_sign_stm, plies_to_tb = decode_stockfish_tb_cp(raw_score_value)
            tb_sign_target: Literal[-2, 2] = (-tb_sign_stm) if invert else tb_sign_stm  # type: ignore[assignment]
            return EvaluationScore(
                eval_type=EvalType.ENGINE_TABLEBASE_ENCODING,
                perspective=perspective,
                cp=None,
                mate_in_moves=None,
                mate_delivering=None,
                wdl=wdl_obj,
                expected_score=expected,
                tb_wdl=tb_sign_target,
                tb_dtz=None,
                tb_rounding_ambiguous=False,
                bound_type=effective_bound,
                evidence_tag=EvidenceTag(
                    source=Source.STOCKFISH_SEARCH,
                    scope=scope,
                    status=status,
                    quantifier=Quantifier.SOME_EXAMINED,
                    conditions=(f"sf19_tb_plies={plies_to_tb}",),
                ),
            )
        signed_cp = -raw_score_value if invert else raw_score_value
        eval_type = (
            EvalType.ENGINE_FINITE_EVALUATION
            if effective_bound == "EXACT"
            else EvalType.ENGINE_BOUND
        )
        return EvaluationScore(
            eval_type=eval_type,
            perspective=perspective,
            cp=signed_cp,
            mate_in_moves=None,
            mate_delivering=None,
            wdl=wdl_obj,
            expected_score=expected,
            tb_wdl=None,
            tb_dtz=None,
            tb_rounding_ambiguous=False,
            bound_type=effective_bound,
            evidence_tag=tag,
        )

    return EvaluationScore(
        eval_type=EvalType.UNKNOWN,
        perspective=perspective,
        cp=None,
        mate_in_moves=None,
        mate_delivering=None,
        wdl=None,
        expected_score=None,
        tb_wdl=None,
        tb_dtz=None,
        tb_rounding_ambiguous=False,
        bound_type=None,
        evidence_tag=EvidenceTag(
            source=Source.UNAVAILABLE,
            scope=scope,
            status=Status.UNKNOWN,
            quantifier=Quantifier.EXISTS,
            conditions=(f"MALFORMED_UCI_SCORE_TYPE:{raw_score_type}",),
        ),
    )


def certified_utility_interval(score: EvaluationScore) -> tuple[float, float]:
    """Return sound game-theoretic utility interval [L, H] ONLY from certified sources.

    Engine estimates, conditional tablebase hits, and unknown evals ALWAYS return (0.0, 1.0).
    """
    if score.eval_type not in CERTIFIED_EVAL_TYPES:
        return (0.0, 1.0)
    if score.eval_type in {
        EvalType.TERMINAL_STALEMATE,
        EvalType.TERMINAL_RULE_DRAW,
        EvalType.AVAILABLE_DRAW_CLAIM,
    }:
        return (0.5, 0.5)
    if score.eval_type in {EvalType.TERMINAL_CHECKMATE, EvalType.PROVEN_BOUNDED_MATE}:
        if score.mate_delivering is True:
            return (1.0, 1.0)
        if score.mate_delivering is False:
            return (0.0, 0.0)
        return (0.0, 1.0)
    if score.eval_type == EvalType.EXACT_TABLEBASE_RESULT:
        if score.tb_wdl == 2:
            return (1.0, 1.0)
        if score.tb_wdl == 0:
            return (0.5, 0.5)
        if score.tb_wdl == -2:
            return (0.0, 0.0)
    return (0.0, 1.0)


__all__ = [
    "CERTIFIED_EVAL_TYPES",
    "SF19_MAX_PLY",
    "SF19_TB_CP",
    "SF19_TB_MIN_ABS_CP",
    "SF19_VALUE_MATE",
    "SF19_VALUE_MATE_IN_MAX_PLY",
    "SF19_VALUE_TB",
    "SF19_VALUE_TB_WIN_IN_MAX_PLY",
    "certified_utility_interval",
    "decode_stockfish_tb_cp",
    "expected_score_from_wdl",
    "flip_bound",
    "flip_evaluation_perspective",
    "is_stockfish_tb_cp",
    "normalize_uci_score",
    "normalize_wdl",
]
