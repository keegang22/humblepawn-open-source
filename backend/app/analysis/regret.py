"""Expected game points from the mover's perspective, independent of CP accuracy."""

from __future__ import annotations

import math

import chess

from backend.app.schemas import EngineLine, MoveLabel


def expected_score(line: EngineLine, mover: chess.Color, *, win_pct: float) -> float:
    """Use certain mates, then normalized W/D/L, then a calibrated logistic proxy."""
    mate = line.mate_for(mover)
    if mate is not None:
        return float(mate > 0 or (mate == 0 and line.is_mate_win_for(mover)))
    wdl = line.wdl_for(mover)
    if wdl is not None:
        wins, draws, losses = wdl
        if min(wdl) < 0:
            raise ValueError("WDL counts cannot be negative")
        total = wins + draws + losses
        if total:
            return (wins + draws / 2) / total
    if not 0 <= win_pct <= 100:
        raise ValueError("Win percentage must lie in [0, 100]")
    return win_pct / 100


def expected_points_loss(best: float, played: float) -> float:
    """Regret is nonnegative even if a deeper reply search raises the evaluation."""
    if not (0 <= best <= 1 and 0 <= played <= 1):
        raise ValueError("Expected points must lie in [0, 1]")
    return max(0.0, best - played)


def grade_loss(loss: float) -> MoveLabel:
    """Apply the existing two, five, ten and twenty percentage-point bands."""
    if not 0 <= loss <= 1:
        raise ValueError("Regret must lie in [0, 1]")
    for cutoff, label in ERROR_BANDS:
        if loss >= cutoff or math.isclose(loss, cutoff, rel_tol=0, abs_tol=1e-15):
            return label
    return "best"


ERROR_BANDS: tuple[tuple[float, MoveLabel], ...] = (
    (0.20, "blunder"), (0.10, "mistake"), (0.05, "inaccuracy"), (0.02, "good"),
)
