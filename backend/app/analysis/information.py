"""Information metrics for candidate moves measured in bits.

Stockfish supplies evaluations, not move probabilities. Use a policy proportional
to the positive expected-point advantage over the mean MultiPV candidate. This
is a single regret-matching step from a uniform policy over the returned moves.
Equal payoffs leave that policy uniform. Maia supplies a separate measured policy.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from math import fsum, isfinite, log2

EPSILON = 1e-6


def normalize(weights: Sequence[float]) -> list[float]:
    if any(not isfinite(x) or x < 0 for x in weights):
        raise ValueError("Weights must be finite and nonnegative")
    total = fsum(weights)
    return [x / total for x in weights] if total else []


def entropy(probabilities: Sequence[float]) -> float:
    """A zero-mass vector contains no observed information."""
    return max(0.0, -fsum(p * log2(p) for p in normalize(probabilities) if p))


def kl_divergence(engine: Sequence[float], human: Sequence[float]) -> float:
    """Normalize both distributions, add epsilon to every bin and renormalize."""
    if len(engine) != len(human):
        raise ValueError("Move policies must have aligned support")
    if not engine:
        return 0.0

    def smooth(values: Sequence[float]) -> list[float]:
        distribution = normalize(values) or [0.0] * len(values)
        return normalize([p + EPSILON for p in distribution])

    p, q = smooth(engine), smooth(human)
    return max(0.0, fsum(a * log2(a / b) for a, b in zip(p, q, strict=True)))


def engine_policy(scores: Mapping[str, float]) -> dict[str, float]:
    """Single-PV results give no evidence about the relative policy."""
    if len(scores) < 2:
        return {}
    if any(not 0 <= score <= 1 for score in scores.values()):
        raise ValueError("Expected points must lie in [0, 1]")
    mean = fsum(scores.values()) / len(scores)
    weights = normalize([max(0.0, value - mean) for value in scores.values()])
    return dict(zip(scores, weights or [1 / len(scores)] * len(scores), strict=True))


def policy_information(
    scores: Mapping[str, float], human: Mapping[str, float] | None,
) -> tuple[float | None, float | None, float | None]:
    """Align by UCI. Never treat an absent Maia prediction as a measured zero."""
    engine = engine_policy(scores)
    engine_bits = entropy(list(engine.values())) if engine else None
    if not human or not normalize(list(human.values())):
        return engine_bits, None, None
    human_bits = entropy(list(human.values()))
    if not engine:
        return None, human_bits, None
    # Union support prevents dropping probabilities on moves outside Stockfish's MultiPV set.
    moves = sorted(engine.keys() | human.keys())
    divergence = kl_divergence(
        [engine.get(move, 0.0) for move in moves],
        [human.get(move, 0.0) for move in moves],
    )
    return engine_bits, human_bits, divergence
