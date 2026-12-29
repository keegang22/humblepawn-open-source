"""19. Human-difficulty math: entropy, surprisal, coverage-aware F_good, and bounded V_H1 (REQ-023).

All formulas implement Section 6E, 6F, and 6H purely and deterministically:
- Shannon entropy H(P_H) and surprisal I(a) computed stably from raw masked log_probs.
- Zero-probability surprisal serializes as surprisal_bits=None, is_zero_prob=True.
- Disjoint partition (G, B, U) bounds [f_good_lower, f_good_upper].
- Bounded one-reply V_H1 strictly preserves omitted probability mass epsilon and sets
  adversarial_safety_certified=False.
- Experimental S_PV and multi-ply V_Hk remain disabled by default behind REQ-034.
"""

from __future__ import annotations

from chess_coach.config import MatchedAblation

import math
from collections.abc import Iterable, Mapping

from chess_coach.contracts.oracles import HumanPolicy, PolicyCoverage, PracticalValue

LN2 = math.log(2.0)


def shannon_entropy_bits(
    probs: Mapping[str, float],
    log_probs: Mapping[str, float] | None = None,
) -> float:
    """Compute Shannon entropy H(P_H) in bits stably from probabilities and raw masked log_probs."""
    entropy = 0.0
    for move, p in probs.items():
        if p <= 0.0:
            continue
        if log_probs is not None and move in log_probs and math.isfinite(log_probs[move]):
            log2_p = log_probs[move] / LN2
        else:
            log2_p = math.log2(p)
        entropy -= p * log2_p
    return max(0.0, entropy)


def surprisal_bits(
    move_uci: str,
    probs: Mapping[str, float],
    log_probs: Mapping[str, float] | None = None,
) -> tuple[float | None, bool]:
    """Compute I(a) = -log2(P_H(a)) directly from raw masked log_probs.

    Returns (None, True) when P_H(a) == 0 (representing +infinity safely in JSON).
    """
    p = probs.get(move_uci, 0.0)
    if p <= 0.0:
        return None, True
    if log_probs is not None and move_uci in log_probs:
        lp = log_probs[move_uci]
        if not math.isfinite(lp):
            return None, True
        return max(0.0, -lp / LN2), False
    return max(0.0, -math.log2(p)), False


def compute_policy_coverage(
    policy: HumanPolicy,
    *,
    acceptable_uci: Iterable[str],
    unacceptable_uci: Iterable[str],
    reference_action_id: str,
    acceptance_policy_id: str,
    use_calibrated: bool = False,
) -> PolicyCoverage:
    """Compute disjoint (G, B, U) partition bounds [f_good_lower, f_good_upper] (Section 6E)."""
    if policy.status != "AVAILABLE":
        raise ValueError("cannot compute PolicyCoverage from an UNAVAILABLE HumanPolicy")
    dist = (
        policy.calibrated_legal_probs
        if (use_calibrated and policy.calibrated_legal_probs is not None)
        else policy.raw_legal_probs
    )
    legal_set = set(dist.keys())
    g_set = set(acceptable_uci)
    b_set = set(unacceptable_uci)

    if g_set & b_set:
        raise ValueError("acceptable_uci and unacceptable_uci overlap")
    unknown_moves = (g_set | b_set) - legal_set
    if unknown_moves:
        raise ValueError(f"moves outside legal board policy: {sorted(unknown_moves)}")

    u_set = legal_set - (g_set | b_set)
    mass_g = min(1.0, max(0.0, sum(dist[m] for m in g_set)))
    mass_b = min(1.0, max(0.0, sum(dist[m] for m in b_set)))
    mass_u = min(1.0, max(0.0, sum(dist[m] for m in u_set)))

    # Normalize tiny floating-point rounding drift so sum is strictly within 1e-6 of 1.0
    total = mass_g + mass_b + mass_u
    if total > 0.0:
        mass_g /= total
        mass_b /= total
        mass_u /= total

    f_lower = mass_g
    f_upper = min(1.0, mass_g + mass_u)
    return PolicyCoverage(
        confirmed_acceptable_uci=tuple(sorted(g_set)),
        confirmed_unacceptable_uci=tuple(sorted(b_set)),
        unclassified_uci=tuple(sorted(u_set)),
        f_good_lower=f_lower,
        f_good_upper=f_upper,
        mass_acceptable=mass_g,
        mass_unacceptable=mass_b,
        mass_unclassified=mass_u,
        reference_action_id=reference_action_id,
        acceptance_policy_id=acceptance_policy_id,
    )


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


def select_retained_replies(
    opponent_policy: HumanPolicy, *, target_mass: float, max_replies: int,
) -> tuple[str, ...]:
    """Most likely replies until their total probability reaches the target or the count runs out."""
    if opponent_policy.status != "AVAILABLE":
        raise ValueError("cannot select replies from an UNAVAILABLE HumanPolicy")
    retained: list[str] = []
    mass = 0.0
    for move, probability in sorted(opponent_policy.raw_legal_probs.items(), key=lambda kv: (-kv[1], kv[0])):
        if len(retained) >= max_replies or mass >= target_mass or probability <= 0.0:
            break
        retained.append(move)
        mass += probability
    return tuple(retained)


def compute_bounded_v_h1(
    action_id: str,
    *,
    played_move_uci: str,
    root_policy: HumanPolicy,
    opponent_policy: HumanPolicy,
    retained_reply_bounds: Mapping[str, tuple[float, float]],
    retained_reply_point_values: Mapping[str, float] | None = None,
    use_calibrated: bool = False,
    pv_gaps_e: Iterable[float] | None = None,
    enable_pv_entropy: bool = False,
    experiment: MatchedAblation | None = None,
) -> PracticalValue:
    """Compute bounded one-reply V_H1 preserving exact omitted probability mass epsilon (Section 6F).

    - Sum_{b in R} p_b * l_b <= V_H1(s, a) <= Sum_{b in R} p_b * u_b + epsilon
    - Always sets adversarial_safety_certified = False.
    - S_PV remains None unless explicitly opted in via enable_pv_entropy=True (REQ-034).
    """
    if root_policy.status != "AVAILABLE" or opponent_policy.status != "AVAILABLE":
        raise ValueError("compute_bounded_v_h1 requires AVAILABLE root and opponent HumanPolicy")

    root_dist = (
        root_policy.calibrated_legal_probs
        if (use_calibrated and root_policy.calibrated_legal_probs is not None)
        else root_policy.raw_legal_probs
    )
    opp_dist = (
        opponent_policy.calibrated_legal_probs
        if (use_calibrated and opponent_policy.calibrated_legal_probs is not None)
        else opponent_policy.raw_legal_probs
    )

    ent = shannon_entropy_bits(root_dist, root_policy.raw_legal_log_probs if not use_calibrated else None)
    surp, is_zero = surprisal_bits(
        played_move_uci,
        root_dist,
        root_policy.raw_legal_log_probs if not use_calibrated else None,
    )

    retained_mass = 0.0
    v_low = 0.0
    v_high = 0.0
    v_point = 0.0
    for reply_uci, (lb, ub) in retained_reply_bounds.items():
        if not (0.0 <= lb <= ub <= 1.0):
            raise ValueError(f"invalid reply value bounds for {reply_uci!r}: ({lb}, {ub})")
        if reply_uci not in opp_dist:
            raise ValueError(f"retained reply {reply_uci!r} is not in opponent legal policy")
        p_b = opp_dist[reply_uci]
        retained_mass += p_b
        v_low += p_b * lb
        v_high += p_b * ub
        if retained_reply_point_values is not None and reply_uci in retained_reply_point_values:
            pt = retained_reply_point_values[reply_uci]
        else:
            pt = 0.5 * (lb + ub)
        v_point += p_b * pt

    epsilon = min(1.0, max(0.0, 1.0 - retained_mass))
    v_low_clamped = min(1.0, max(0.0, v_low))
    v_high_clamped = min(1.0, max(v_low_clamped, v_high + epsilon))
    v_point_clamped = min(1.0, max(0.0, v_point))

    pv_ent = (
        compute_pv_variation_entropy_experimental(pv_gaps_e, enabled=True, experiment=experiment)
        if (enable_pv_entropy and pv_gaps_e is not None)
        else None
    )

    return PracticalValue(
        action_id=action_id,
        retained_reply_count=len(retained_reply_bounds),
        omitted_probability_mass=epsilon,
        v_h1_lower=v_low_clamped,
        v_h1_upper=v_high_clamped,
        v_h1_point_retained=v_point_clamped,
        entropy_bits=ent,
        surprisal_bits=surp,
        is_zero_prob=is_zero,
        pv_variation_entropy_bits=pv_ent,
        adversarial_safety_certified=False,
    )


__all__ = [
    "compute_bounded_v_h1",
    "compute_policy_coverage",
    "compute_pv_variation_entropy_experimental",
    "select_retained_replies",
    "shannon_entropy_bits",
    "surprisal_bits",
]
