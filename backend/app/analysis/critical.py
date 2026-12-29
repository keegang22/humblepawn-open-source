"""Prioritize actionable decisions without mixing probability points and bits."""

from __future__ import annotations

from collections.abc import Sequence
from math import isclose

import chess

from backend.app.schemas import CriticalMomentCandidate, EngineLine, PlyEvaluation


def _mate_status_changed(line_before: EngineLine, line_after: EngineLine, mover: chess.Color) -> bool:
    before_mate = line_before.mate_for(mover)
    after_mate = line_after.mate_for(mover)
    if (before_mate is None) != (after_mate is None):
        return True
    if before_mate is not None and after_mate is not None:
        before_sign = 1 if line_before.is_mate_win_for(mover) or before_mate > 0 else -1
        after_sign = 1 if line_after.is_mate_win_for(mover) or after_mate > 0 else -1
        return before_sign != after_sign
    return False


def _priority(candidate: CriticalMomentCandidate) -> tuple[int, float, float, float]:
    # Compare errors within a band by disagreement and uncertainty. No arbitrary
    # coefficients convert information in bits into expected game points.
    band = {"blunder": 3, "mistake": 2, "inaccuracy": 1}.get(candidate.label, 0)
    divergence = candidate.policy_kl_bits or 0.0
    entropy = candidate.human_entropy_bits
    if entropy is None:
        entropy = candidate.engine_entropy_bits
    return band, divergence, entropy or 0.0, candidate.impact_score


def select_critical_moments(
    plies: Sequence[PlyEvaluation],
    *,
    max_moments: int = 10,
    min_win_drop: float = 5.0,
    min_sharp_swing: float = 5.0,
    include_search_swings: bool = False,
) -> list[CriticalMomentCandidate]:
    """Use search swings for local refinement only. Do not buy coaching on forced replies."""
    if max_moments <= 0:
        return []
    candidates: list[CriticalMomentCandidate] = []
    for item in plies:
        if not item.eval_before.lines or not item.eval_after.lines:
            continue
        mate_changed = _mate_status_changed(
            item.eval_before.lines[0], item.eval_after.lines[0], item.mover == "white",
        )
        swing = abs(item.win_pct_after - item.win_pct_before)
        loss = max(item.expected_points_loss or 0.0, item.win_pct_drop / 100)
        played_best = item.played_uci == item.best_uci
        refine = include_search_swings and (mate_changed or swing >= min_sharp_swing)
        cutoff = min_win_drop / 100
        below_threshold = loss < cutoff and not isclose(loss, cutoff, rel_tol=0, abs_tol=1e-15)
        if not refine and (played_best or below_threshold):
            continue
        if chess.Board(item.fen_before).legal_moves.count() <= 1:
            continue
        reasons = [f"Win% loss {item.win_pct_drop:.1f} points"]
        if item.expected_points_loss is not None:
            reasons.append(f"Expected points lost {item.expected_points_loss:.3f}")
        if mate_changed:
            reasons.append("Forced mate status changed")
        if item.policy_kl_bits is not None:
            reasons.append(f"Policy divergence {item.policy_kl_bits:.2f} bits")
        candidates.append(CriticalMomentCandidate(
            ply=item.ply, mover=item.mover, played_uci=item.played_uci, played_san=item.played_san,
            best_uci=item.best_uci, best_san=item.best_san, win_pct_before=item.win_pct_before,
            win_pct_after=item.win_pct_after, win_pct_drop=item.win_pct_drop,
            expected_points_loss=item.expected_points_loss, engine_entropy_bits=item.engine_entropy_bits,
            human_entropy_bits=item.human_entropy_bits, policy_kl_bits=item.policy_kl_bits,
            win_pct_swing=swing, mate_changed=mate_changed, impact_score=loss,
            label=item.label, reason=" · ".join(reasons),
        ))

    top = sorted(candidates, key=_priority, reverse=True)[:max_moments]
    return sorted(top, key=lambda c: c.ply)
