"""Budgeted falsification over explicit, reserved counterfactual continuations."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

import chess

from chess_coach.audit import AuditStore
from chess_coach.config import Profile, load_settings
from chess_coach.contracts.chess_domain import PositionHistory, RuleConfiguration, identity_digest
from chess_coach.contracts.epistemic import FalsificationOutcome, Source
from chess_coach.contracts.evidence_graph import AdjudicationEvidence, ComparisonBudgetEvidence, ProbeObservation
from chess_coach.contracts.oracles import SearchResult
from chess_coach.contracts.reasoning import CounterfactualComparison, ExplanationHypothesis
from chess_coach.counterfactual.search import BranchSearch, comparable_scores
from chess_coach.evidence import EvidenceGraph
from chess_coach.evidence.graph import _budget
from chess_coach.exact import SyzygyProber
from chess_coach.hypotheses import hypothesis_composite_score
from chess_coach.state import adjudicate_terminal, board_from_history, canonical_fide_key
from chess_coach.stockfish import StockfishPool, search_stops_session
from chess_coach.tactics import find_mate_in_one_moves, material_balance

from . import CRITICAL_PROBES, PROBE_NAMES

Path = tuple[str, ...]
_NECESSITY, _SUFFICIENCY, _DEFENSE, _RECREATED, _TACTICAL, _COMPENSATION, _REPAIR, _TRANSPOSITION, _REVERSAL, _EVAPORATION, _COOPERATION = PROBE_NAMES
_OBJECTIVE = frozenset({_NECESSITY, _SUFFICIENCY, _COMPENSATION, _EVAPORATION, _COOPERATION})


@dataclass(frozen=True)
class BoardTarget:
    """A testable mechanism predicate, always relative to the root mover."""

    predicate: Literal["OPPONENT_MATE_THREAT", "MATERIAL_ADVANTAGE", "CONTROLS_SQUARE", "IN_CHECK"]
    square: str | None = None

    def holds(self, board: chess.Board, mover: chess.Color) -> bool:
        if self.predicate == "OPPONENT_MATE_THREAT":
            return board.turn != mover and bool(find_mate_in_one_moves(board))
        if self.predicate == "MATERIAL_ADVANTAGE":
            return material_balance(board, mover) > 0
        if self.predicate == "CONTROLS_SQUARE" and self.square is not None:
            return board.is_attacked_by(mover, chess.parse_square(self.square))
        if self.predicate == "IN_CHECK":
            return board.turn == mover and board.is_check()
        raise ValueError("target needs a supported board predicate and any required square")


@dataclass(frozen=True)
class ProbeChallenge:
    probe_name: str
    control_uci: Path
    challenge_uci: Path
    target: BoardTarget


@dataclass(frozen=True)
class RankedFalsification:
    hypothesis_id: str
    outcome: FalsificationOutcome
    probe_node_ids: tuple[str, ...]
    invalidated_node_ids: frozenset[str]


@dataclass(frozen=True)
class FalsificationRun:
    hypotheses: tuple[RankedFalsification, ...]
    stockfish_calls: int
    uci_nodes: int
    node_cap: int


def _challenge_paths(challenge: ProbeChallenge, comparison: CounterfactualComparison) -> tuple[Path, Path]:
    control, opponent = challenge.control_uci, challenge.challenge_uci
    candidates = {comparison.candidate_a_id.removeprefix("play:"), comparison.candidate_b_id.removeprefix("play:")}
    if not control or not opponent or control[0] not in candidates or control == opponent:
        raise ValueError("challenge must compare distinct legal continuations of the decision")
    name = challenge.probe_name
    if name not in PROBE_NAMES:
        raise ValueError(f"unknown falsification probe {name}")
    if name in {_DEFENSE, _COOPERATION} and (
        min(len(control), len(opponent)) < 2 or control[0] != opponent[0] or control[1] == opponent[1]
    ):
        raise ValueError("defense and cooperation require alternative opponent replies")
    if name == _REPAIR and (
        len(control) != 2 or len(opponent) != 3 or opponent[:-1] != control
    ):
        raise ValueError("immediate repair must extend the inferior branch by one mover reply")
    if name in {_RECREATED, _TRANSPOSITION, _REVERSAL, _EVAPORATION, _COMPENSATION} and (
        opponent[0] not in candidates or opponent[0] == control[0] or len(control) != len(opponent)
    ):
        raise ValueError("probe requires comparable continuations of both candidates")
    if name in {_NECESSITY, _SUFFICIENCY} and (
        control[0] == opponent[0] or len(control) != len(opponent)
    ):
        raise ValueError("feature controls must have different root moves and the same horizon")
    if name == _EVAPORATION and len(control) < 2:
        raise ValueError("advantage decay requires continuation beyond the initial decision")
    return control, opponent


def _counterexample(
    challenge: ProbeChallenge,
    control: chess.Board,
    branch: chess.Board,
    mover: chess.Color,
    terminal_scores: tuple[float, float] | None,
    initial_scores: tuple[float, float] | None,
    tolerance: float,
) -> bool:
    name = challenge.probe_name
    if name in {_TRANSPOSITION, _REVERSAL}:
        if canonical_fide_key(control) != canonical_fide_key(branch):
            return False
        if name == _REVERSAL:
            a, b = challenge.control_uci, challenge.challenge_uci
            return len(a) == len(b) == 3 and a == (b[2], b[1], b[0])
        return True
    before = challenge.target.holds(control, mover)
    after = challenge.target.holds(branch, mover)
    if name == _DEFENSE:
        return before and not after
    if name == _RECREATED:
        return before and after
    if name == _TACTICAL:
        return branch.is_checkmate() and branch.turn == mover
    if name == _REPAIR:
        return before and not after and not branch.is_checkmate()
    if terminal_scores is None:
        raise ValueError("objective probe requires matched observations")
    reference, alternative = terminal_scores
    if name == _NECESSITY:
        return before and not after and alternative >= reference - tolerance
    if name == _SUFFICIENCY:
        return before and after and alternative < reference - tolerance
    if name == _COMPENSATION:
        return material_balance(branch, mover) < material_balance(control, mover) and alternative >= reference - tolerance
    if name == _COOPERATION:
        return before and not after and alternative < reference - tolerance
    if initial_scores is None:
        raise ValueError("advantage decay requires an initial comparison")
    return initial_scores[0] - initial_scores[1] > tolerance and reference - alternative <= tolerance


def falsify_ranked_hypotheses(
    graph: EvidenceGraph,
    comparison_node_id: str,
    hypothesis_nodes: Sequence[str],
    challenges: Mapping[str, Sequence[ProbeChallenge]],
    *,
    history: PositionHistory,
    rule_config: RuleConfiguration,
    profile: Profile,
    pool: StockfishPool | None,
    syzygy: SyzygyProber,
    node_cap: int,
    discovery_continuations: Sequence[Path] = (),
    targeted_probe_cap: int = 4,
    audit_store: AuditStore | None = None,
) -> FalsificationRun:
    """Execute zero-node falsifiers first, then bounded, matched local search."""
    if not 4 <= targeted_probe_cap <= 8:
        raise ValueError("targeted probe cap must be between four and eight")
    if node_cap < 0:
        raise ValueError("negative falsification node cap")
    comparison_node = graph.get(comparison_node_id)
    if (comparison_node is None or not isinstance(comparison_node.artifact, CounterfactualComparison)
            or comparison_node.artifact.root_history_id != history.history_id):
        raise ValueError("missing live comparison for falsification")
    comparison = comparison_node.artifact
    lineage = graph.reconstruct(comparison_node_id)
    fingerprint = comparison_node.dependency_fingerprint
    root = next(n.node_id for n in lineage if n.artifact == history)
    rules = next(n.node_id for n in lineage if n.artifact == rule_config)
    discovery = {line[:2] for line in discovery_continuations if len(line) >= 2}
    discovery.update(
        (action.removeprefix("play:"), test["reply_uci"])
        for action, label in ((comparison.candidate_a_id, "after_a"), (comparison.candidate_b_id, "after_b"))
        for test in comparison.same_response_tests if test[label]["legal"]
    )
    prior = {n.artifact.search_id: n.artifact for n in lineage if isinstance(n.artifact, SearchResult)}
    remaining = max(0, profile.max_nodes_per_game - sum(search.nodes_searched for search in prior.values()))
    if any(search_stops_session(search) for search in prior.values()):
        remaining = 0
    session = BranchSearch(history, pool, syzygy, profile, rule_config, min(node_cap, remaining))
    budget = graph.add_artifact(
        ComparisonBudgetEvidence(root_history_id=history.history_id, node_cap=session.node_cap),
        dependency_fingerprint=fingerprint, required=(root,),
    )
    nodes_by_path = {(): root}
    objective_cache: dict[tuple[Path, ...], tuple[tuple[float, float] | None, tuple, tuple]] = {}

    def position_node(path: Path) -> str:
        if path not in nodes_by_path:
            parent = position_node(path[:-1])
            if adjudicate_terminal(session.history(path[:-1]), rule_config) is not None:
                raise ValueError("a validation continuation extends a terminal decision")
            nodes_by_path[path] = graph.add_artifact(
                session.history(path), dependency_fingerprint=fingerprint, required=(parent,),
            )
        return nodes_by_path[path]

    def objective(paths: tuple[Path, Path]):
        if paths not in objective_cache:
            probes = session.probe(*paths)
            evidence = []
            for probe in probes:
                position = position_node(probe.moves_uci)
                if probe.search is not None:
                    allocation = graph.add_artifact(
                        _budget(probe.search), dependency_fingerprint=fingerprint, required=(position, budget),
                    )
                    evidence.append(graph.add_artifact(
                        probe.search, dependency_fingerprint=fingerprint, required=(position, allocation),
                    ))
                if probe.adjudication is not None:
                    adjudication = probe.adjudication
                    evidence.append(graph.add_artifact(
                        AdjudicationEvidence(
                            history_id=probe.history_id, rule_config=rule_config, root_side=session.root_side,
                            tablebase_manifest_digest=syzygy.manifest_digest
                            if adjudication.evaluation.evidence_tag.source == Source.EXACT_TABLEBASE else None,
                            evaluation=adjudication.evaluation, utility_bounds=adjudication.utility_bounds,
                        ), dependency_fingerprint=fingerprint, required=(position, rules),
                    ))
            objective_cache[paths] = comparable_scores(*probes), tuple(evidence), probes
        return objective_cache[paths]

    ranked = []
    for node_id in hypothesis_nodes:
        node = graph.get(node_id)
        if (node is None or not isinstance(node.artifact, ExplanationHypothesis)
                or node.artifact.comparison_id != comparison.comparison_id):
            raise ValueError("hypothesis lacks a live comparison binding")
        ranked.append(node)
    ranked.sort(key=lambda node: (-hypothesis_composite_score(node.artifact),
                                 node.artifact.proposed_mechanism, node.artifact.hypothesis_id))
    tolerance = load_settings().thresholds.practical_tolerance_e
    mover = board_from_history(history).turn
    results = []
    for node in ranked:
        hypothesis = node.artifact
        scoped_fingerprint = identity_digest(fingerprint, hypothesis.hypothesis_id, "falsification")
        supports = tuple(group[0] for group in node.support_groups if len(group) == 1)
        graph.add_artifact(hypothesis, dependency_fingerprint=scoped_fingerprint, required=(node.node_id, *supports))
        ordered = sorted(challenges.get(hypothesis.hypothesis_id, ()),
                         key=lambda c: (c.probe_name in _OBJECTIVE, PROBE_NAMES.index(c.probe_name),
                                        c.control_uci, c.challenge_uci))
        if len({challenge.target for challenge in ordered}) > 1:
            raise ValueError("a falsification plan must use a single explicit mechanism target")
        observations = []
        verdicts: dict[str, set[str]] = {}
        counterexamples = []
        targeted = 0
        for challenge in ordered:
            paths = _challenge_paths(challenge, comparison)
            parents = [root, comparison_node_id, rules, budget, *(position_node(path) for path in paths)]
            boards = tuple(board_from_history(session.history(path)) for path in paths)
            searches = []
            scores = initial = None
            verdict = "PASSED"
            overlaps = any(len(path) >= 2 and path[:2] in discovery for path in paths)
            if challenge.probe_name in _OBJECTIVE:
                if counterexamples:
                    verdict = "UNVERIFIED"
                elif targeted >= targeted_probe_cap:
                    verdict = "BUDGET_TRUNCATED"
                else:
                    targeted += 1
                    requests = [paths]
                    if challenge.probe_name == _EVAPORATION:
                        requests.insert(0, (paths[0][:1], paths[1][:1]))
                    for request in requests:
                        if overlaps:
                            bounds = (syzygy.adjudicate(
                                session.history(path), rule_config, root_side=session.root_side,
                            ).utility_bounds for path in request)
                            if any(low != high for low, high in bounds):
                                verdict = "UNVERIFIED"
                                break
                        scores, evidence, probes = objective(request)
                        parents.extend(evidence)
                        searches.extend(p.search.search_id for p in probes if p.search is not None)
                        if scores is None:
                            verdict = ("BUDGET_TRUNCATED" if any(p.status == "BUDGET_EXHAUSTED" for p in probes)
                                       else "UNVERIFIED")
                            break
                        if len(requests) == 2 and request == requests[0]:
                            initial = scores
            if verdict == "PASSED" and _counterexample(
                challenge, *boards, mover, scores, initial, tolerance,
            ):
                verdict = "COUNTEREXAMPLE_FOUND"
                counterexamples.append(f"{challenge.probe_name}: {' '.join(paths[1])}")
            verdicts.setdefault(challenge.probe_name, set()).add(verdict)
            observation = ProbeObservation(
                observation_id=identity_digest("probe", hypothesis.hypothesis_id, challenge.probe_name, paths,
                                               verdict, searches),
                root_history_id=history.history_id, hypothesis_id=hypothesis.hypothesis_id,
                probe_name=challenge.probe_name, target_predicate=challenge.target.predicate,
                target_square=challenge.target.square, paths_uci=paths, verdict=verdict,
                search_ids=tuple(dict.fromkeys(searches)), detail=verdict.lower(),
            )
            observations.append(graph.add_artifact(observation, dependency_fingerprint=fingerprint, required=parents))
        invalidated = frozenset()
        if counterexamples:
            outcome = FalsificationOutcome.REFUTED
            invalidated = graph.invalidate_on_fingerprint_change(scoped_fingerprint, fingerprint)
            invalidated |= graph.invalidate(node.node_id)
            if audit_store is not None:
                audit_store.record_refuted_hypothesis(
                    hypothesis_id=hypothesis.hypothesis_id, comparison_id=comparison.comparison_id,
                    proposed_mechanism=hypothesis.proposed_mechanism, falsification_outcome=outcome.value,
                    counterexamples=tuple(counterexamples),
                    probes=[graph.get(item).artifact.model_dump(mode="json") for item in observations],
                )
        elif (not CRITICAL_PROBES.issubset(verdicts)
              or any(outcomes != {"PASSED"} for outcomes in verdicts.values())):
            outcome = FalsificationOutcome.INSUFFICIENT_SEARCH
        elif hypothesis.falsification_outcome == FalsificationOutcome.REQUIRES_QUALIFICATION:
            outcome = FalsificationOutcome.REQUIRES_QUALIFICATION
        else:
            outcome = FalsificationOutcome.SURVIVED
        results.append(RankedFalsification(hypothesis.hypothesis_id, outcome, tuple(observations), invalidated))
    return FalsificationRun(tuple(results), len(session.results),
                            sum(search.nodes_searched for search in session.results), session.node_cap)
