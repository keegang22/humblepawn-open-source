"""Information metrics for candidate moves measured in bits.

Stockfish supplies evaluations, not move probabilities. Use a policy proportional
to the positive expected-point advantage over the mean MultiPV candidate. This
is a single regret-matching step from a uniform policy over the returned moves.
Equal payoffs leave that policy uniform.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from math import fsum, isfinite, log2


def normalize(weights: Sequence[float]) -> list[float]:
    if any(not isfinite(x) or x < 0 for x in weights):
        raise ValueError("Weights must be finite and nonnegative")
    total = fsum(weights)
    return [x / total for x in weights] if total else []


def entropy(probabilities: Sequence[float]) -> float:
    """A zero-mass vector contains no observed information."""
    return max(0.0, -fsum(p * log2(p) for p in normalize(probabilities) if p))


def engine_policy(scores: Mapping[str, float]) -> dict[str, float]:
    """Single-PV results give no evidence about the relative policy."""
    if len(scores) < 2:
        return {}
    if any(not 0 <= score <= 1 for score in scores.values()):
        raise ValueError("Expected points must lie in [0, 1]")
    mean = fsum(scores.values()) / len(scores)
    weights = normalize([max(0.0, value - mean) for value in scores.values()])
    return dict(zip(scores, weights or [1 / len(scores)] * len(scores), strict=True))


def engine_entropy(scores: Mapping[str, float]) -> float | None:
    """Measure how evenly the engine rates its candidates. A single line has no measurement."""
    engine = engine_policy(scores)
    return entropy(list(engine.values())) if engine else None
