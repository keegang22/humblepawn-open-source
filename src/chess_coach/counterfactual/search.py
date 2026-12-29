"""Bounded M4 branch probes through the M2 local oracles."""

from __future__ import annotations

from dataclasses import dataclass

from chess_coach.config import Profile
from chess_coach.contracts.chess_domain import PositionHistory, RuleConfiguration
from chess_coach.contracts.epistemic import EvalType, Side
from chess_coach.contracts.oracles import EvaluationScore, SearchResult
from chess_coach.exact import ExactAdjudication, SyzygyProber
from chess_coach.state import advance_history
from chess_coach.stockfish import MIN_SEARCH_NODES, StockfishPool, search_stops_session


@dataclass(frozen=True)
class BranchProbe:
    moves_uci: tuple[str, ...]
    history_id: str
    status: str
    evaluation: EvaluationScore | None = None
    search: SearchResult | None = None
    adjudication: ExactAdjudication | None = None

    @property
    def replies(self) -> tuple[tuple[str, ...], ...]:
        if self.search is None or self.search.status != "COMPLETE":
            return ()
        return tuple(line.moves_uci for line in self.search.lines)

    def evidence(self) -> dict:
        return {
            "moves_uci": list(self.moves_uci),
            "history_id": self.history_id,
            "status": self.status,
            "evaluation": self.evaluation.model_dump(mode="json") if self.evaluation else None,
            "search_id": self.search.search_id if self.search else None,
            "lines_uci": [list(line) for line in self.replies],
        }


class BranchSearch:
    """One node ledger for the pair and all its perturbations."""

    def __init__(
        self, root: PositionHistory, pool: StockfishPool | None, syzygy: SyzygyProber,
        profile: Profile, rule_config: RuleConfiguration, node_cap: int | None,
    ) -> None:
        if node_cap is not None and node_cap < 0:
            raise ValueError("Counterfactual node cap must be nonnegative")
        self.root_side: Side = root.current_position.turn
        self.pool = pool
        self.syzygy = syzygy
        self.profile = profile
        self.rule_config = rule_config
        self.node_cap = min(profile.max_nodes_per_game, node_cap) if node_cap is not None else profile.max_nodes_per_game
        self.remaining = self.node_cap
        self.results: list[SearchResult] = []
        self.observations: list[BranchProbe] = []
        self.stop_reason: str | None = None
        self.histories = {(): root}

    def history(self, path: tuple[str, ...]) -> PositionHistory:
        if path not in self.histories:
            self.histories[path] = advance_history(self.history(path[:-1]), path[-1])
        return self.histories[path]

    def probe(self, *paths: tuple[str, ...], multipv: int = 1) -> tuple[BranchProbe, ...]:
        histories = tuple(self.history(path) for path in paths)
        exact = tuple(
            self.syzygy.adjudicate(history, self.rule_config, root_side=self.root_side)
            for history in histories
        )
        # Reserve equal allocations before dispatching a comparison. If observed
        # work consumes a reservation, withhold the incomplete comparison.
        calls = sum(bounds.utility_bounds[0] != bounds.utility_bounds[1] for bounds in exact)
        allocation = min(self.profile.baseline_nodes, self.remaining // calls) if calls else 0
        probes = []
        for path, history, adjudication in zip(paths, histories, exact, strict=True):
            if adjudication.utility_bounds[0] == adjudication.utility_bounds[1]:
                probes.append(BranchProbe(path, history.history_id, "EXACT", adjudication.evaluation,
                                          adjudication=adjudication))
                continue
            conditional = adjudication.evaluation if adjudication.evaluation.eval_type == EvalType.CONDITIONAL_TABLEBASE_RESULT else None
            if self.pool is None:
                probes.append(BranchProbe(path, history.history_id, "OBJECTIVE_ENGINE_UNAVAILABLE", conditional,
                                          adjudication=adjudication if conditional is not None else None))
                continue
            if self.stop_reason or allocation < MIN_SEARCH_NODES or self.remaining < allocation:
                probes.append(BranchProbe(path, history.history_id, "BUDGET_EXHAUSTED", conditional,
                                          adjudication=adjudication if conditional is not None else None))
                continue
            result = self.pool.search_sync(
                history, node_budget=allocation, multipv=min(multipv, self.profile.multipv),
                clear_hash=True, phase=4, root_side=self.root_side,
            )
            self.results.append(result)
            self.remaining -= result.nodes_searched
            if search_stops_session(result):
                self.stop_reason = result.error_detail or result.status
            score = result.lines[0].evaluation if result.status == "COMPLETE" and result.lines else conditional
            probes.append(BranchProbe(path, history.history_id, result.status, score, result,
                                      adjudication if conditional is not None else None))
        self.observations.extend(probes)
        return tuple(probes)


def comparable_scores(first: BranchProbe, second: BranchProbe) -> tuple[float, float] | None:
    """Compare matched search estimates, or two certified exact outcomes."""
    if first.evaluation is None or second.evaluation is None or first.status != second.status:
        return None
    if first.status == "COMPLETE":
        if (first.search is None or second.search is None
                or first.search.node_budget != second.search.node_budget
                or first.search.multipv_requested != second.search.multipv_requested):
            return None
    elif first.status != "EXACT":
        return None
    a, b = first.evaluation.expected_score, second.evaluation.expected_score
    return (a, b) if a is not None and b is not None else None
