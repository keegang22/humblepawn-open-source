"""19. Experimental principal-variation entropy S_PV, disabled by default behind REQ-034."""

from __future__ import annotations

import math
from collections.abc import Iterable

from chess_coach.config import MatchedAblation


def compute_pv_variation_entropy_experimental(
    ply_gaps_e: Iterable[float],
    *,
    scale_tau: float = 0.05,
    enabled: bool = False,
    experiment: MatchedAblation | None = None,
) -> float | None:
    """Experimental Barthelemy PV variation entropy S_PV (REQ-034, disabled by default)."""
    if not enabled or experiment is None or (experiment.lift("pv_entropy") or 0) <= 0:
        return None
    if scale_tau <= 0.0:
        raise ValueError("scale_tau must be positive")
    total = 0.0
    for gap in ply_gaps_e:
        g = max(0.0, float(gap))
        # Binary-choice probability proxy from gap / tau: p = sigmoid(gap / tau)
        p = 1.0 / (1.0 + math.exp(-g / scale_tau))
        q = 1.0 - p
        h = 0.0
        if p > 0.0:
            h -= p * math.log2(p)
        if q > 0.0:
            h -= q * math.log2(q)
        total += h
    return total


__all__ = ["compute_pv_variation_entropy_experimental"]
