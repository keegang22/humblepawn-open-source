"""Beta-binomial inference for game-level recurrence of a measured mistake."""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Posterior:
    alpha: int
    beta: int
    mean: float
    lower_95: float


def _beta_cdf(x: float, a: int, b: int) -> float:
    """For integer shapes I_x(a,b) equals P(Binomial(a+b-1, x) >= a).

    Sum the shorter tail in log space to avoid exploding factorials. The
    bisection below evaluates only interior points.
    """
    n = a + b - 1
    if a < b:
        return 1.0 - _beta_cdf(1.0 - x, b, a)
    log_x, log_inverse = math.log(x), math.log1p(-x)
    log_n_factorial = math.lgamma(n + 1)
    return math.fsum(
        math.exp(log_n_factorial - math.lgamma(k + 1) - math.lgamma(n - k + 1)
                 + k * log_x + (n - k) * log_inverse)
        for k in range(a, n + 1)
    )


def posterior(errors: int, successes: int, *, alpha0: int = 1, beta0: int = 1) -> Posterior:
    """Uniform prior by default. Rank by the one-sided 95% lower credible bound."""
    if min(errors, successes) < 0 or min(alpha0, beta0) < 1:
        raise ValueError("Counts must be nonnegative and prior shapes positive")
    a, b = alpha0 + errors, beta0 + successes
    low, high = 0.0, 1.0
    while high - low > 1e-10:
        mid = (low + high) / 2
        if _beta_cdf(mid, a, b) < 0.05:
            low = mid
        else:
            high = mid
    return Posterior(a, b, a / (a + b), (low + high) / 2)
