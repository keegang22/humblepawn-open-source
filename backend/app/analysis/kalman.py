"""Scalar random-walk Kalman filter in accuracy percentage points."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from math import isfinite
from statistics import fmean


@dataclass(frozen=True, slots=True)
class Estimate:
    mean: float
    variance: float


def fit_noise(observations: Sequence[float]) -> tuple[float, float]:
    """Method of moments for x[t]=x[t-1]+w and y[t]=x[t]+v.

    E[delta²] = Q + 2R and E[delta[t] delta[t-1]] = -R. Project the
    estimated R onto the feasible interval. With only one change we cannot
    identify drift, so initialize with Q=0. Refit on the selected sample.
    """
    changes = [b - a for a, b in zip(observations, observations[1:])]
    if not changes:
        return 0.0, 0.0
    energy = fmean(d * d for d in changes)
    if len(changes) == 1:
        return 0.0, energy / 2
    covariance = fmean(a * b for a, b in zip(changes, changes[1:]))
    r = max(0.0, min(energy / 2, -covariance))
    return max(0.0, energy - 2 * r), r


def filter_accuracy(
    observations: Sequence[float], *, q: float, r: float,
) -> list[Estimate]:
    """Use the first observation as the initial estimate, with variance R."""
    if not all(isfinite(v) and v >= 0 for v in (q, r)):
        raise ValueError("Noise variances must be finite and nonnegative")
    if any(not 0 <= value <= 100 for value in observations):
        raise ValueError("Accuracy must lie in [0, 100]")
    if not observations:
        return []
    mean, variance = observations[0], r
    estimates = [Estimate(mean, variance)]
    for value in observations[1:]:
        predicted = variance + q
        gain = predicted / (predicted + r) if predicted + r else 1.0
        mean += gain * (value - mean)
        variance = (1 - gain) * predicted
        estimates.append(Estimate(mean, variance))
    return estimates
