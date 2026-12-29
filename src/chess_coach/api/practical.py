"""Bounded one-reply practical values for the moves a decision turns on (REQ-023).

Each value is the engine quality expected against a modelled opponent. It is not a winning
probability, and it says nothing about the replies whose probability was left out.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from ..config import Profile, Thresholds
from ..contracts.chess_domain import PositionHistory, RuleConfiguration
from ..contracts.oracles import HumanPolicy, PracticalValue, SearchResult
from ..counterfactual.search import BranchProbe, BranchSearch
from ..decision import compute_e_sf_from_score
from ..difficulty import compute_bounded_v_h1, select_retained_replies
from ..exact import SyzygyProber
from ..stockfish import MIN_SEARCH_NODES
from ..stockfish.cached import CachedSearchPool
from ..verify import verify_decision_arithmetic


@dataclass(frozen=True)
class PracticalAssessment:
    values: tuple[PracticalValue, ...] = ()
    searches: tuple[SearchResult, ...] = ()
    failed_checks: int = 0
    budget_exhausted: bool = False


def _value(probe: BranchProbe) -> float | None:
    if probe.evaluation is None or probe.status not in {"COMPLETE", "EXACT"}:
        return None
    native, _ = compute_e_sf_from_score(probe.evaluation)
    return native if native is not None else probe.evaluation.expected_score


def assess_practical_values(
    history: PositionHistory,
    root_policy: HumanPolicy,
    reply_policies: Mapping[str, HumanPolicy],
    *,
    pool: CachedSearchPool,
    syzygy: SyzygyProber | None,
    profile: Profile,
    thresholds: Thresholds,
    rule_config: RuleConfiguration,
    node_cap: int,
) -> PracticalAssessment:
    """Value each move over the opponent's likely replies, spending at most node_cap.

    Every retained reply is searched at two budgets with a cleared hash, and the two results are
    its bounds. A reply without both results is not retained, so its probability stays omitted.
    """
    retained = {
        move: select_retained_replies(
            policy, target_mass=thresholds.retained_reply_mass, max_replies=thresholds.top_replies,
        )
        for move, policy in reply_policies.items() if policy.status == "AVAILABLE"
    }
    paths = [(move, reply) for move, replies in retained.items() for reply in replies]
    if not paths:
        return PracticalAssessment()
    prober = syzygy if syzygy is not None else SyzygyProber()
    cheap = max(MIN_SEARCH_NODES, profile.baseline_nodes // 2)
    searches: list[SearchResult] = []
    rounds: list[dict[tuple[str, ...], float | None]] = []
    exhausted = False
    # The split keeps the second, larger search of every reply affordable before the first is spent.
    spent = 0
    for budget, cap in ((cheap, node_cap // 3), (max(profile.baseline_nodes, 2 * cheap), node_cap)):
        ledger = BranchSearch(
            history, pool, prober, profile.model_copy(update={"baseline_nodes": budget}), rule_config,
            max(0, cap - spent),
        )
        probes = ledger.probe(*paths)
        searches.extend(ledger.results)
        spent += sum(result.nodes_searched for result in ledger.results)
        exhausted |= any(probe.status == "BUDGET_EXHAUSTED" for probe in probes)
        rounds.append({probe.moves_uci: _value(probe) for probe in probes})
        if ledger.stop_reason:
            exhausted = True
            break
    values: list[PracticalValue] = []
    failed = 0
    if len(rounds) == 2:
        for move, replies in retained.items():
            bounds: dict[str, tuple[float, float]] = {}
            points: dict[str, float] = {}
            for reply in replies:
                first, second = (found[(move, reply)] for found in rounds)
                if first is not None and second is not None:
                    bounds[reply] = (min(first, second), max(first, second))
                    points[reply] = second
            if not bounds:
                continue
            policy = reply_policies[move]
            value = compute_bounded_v_h1(
                "play:" + move, played_move_uci=move, root_policy=root_policy, opponent_policy=policy,
                retained_reply_bounds=bounds, retained_reply_point_values=points,
            )
            if verify_decision_arithmetic(
                practical_value=value, reply_bounds=bounds, opponent_probs=policy.raw_legal_probs,
            ).passed:
                values.append(value)
            else:
                failed += 1
    return PracticalAssessment(tuple(values), tuple(searches), failed, exhausted)


__all__ = ["PracticalAssessment", "assess_practical_values"]
