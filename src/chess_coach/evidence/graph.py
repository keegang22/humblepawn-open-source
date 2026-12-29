"""Content-addressed evidence graph and independent lineage reconstruction."""

from collections import deque
from collections.abc import Iterable
from graphlib import CycleError, TopologicalSorter
from hashlib import sha256
from json import dumps
from threading import RLock
from typing import get_args

from chess_coach.contracts.chess_domain import AnalysisBranch, PositionHistory, RuleConfiguration
from chess_coach.contracts.communication import ApprovedClaim, EvidenceFact, EvidenceRelationship
from chess_coach.contracts.epistemic import DecisionActionKind, EvalType, Quantifier, Source, Status
from chess_coach.contracts.evidence_graph import (
    AdjudicationEvidence, ComparisonBudgetEvidence, DecisionObservation, EvidenceArtifact, EvidenceGraphSnapshot, EvidenceNode,
    ObjectiveClaim, ProbeObservation, ReplyEvidence, SearchBudgetEvidence,
)
from chess_coach.contracts.oracles import HumanPolicy, SearchEvent, SearchResult
from chess_coach.contracts.reasoning import (
    CounterfactualComparison, DecisionDependency, ExplanationCertificate, ExplanationHypothesis, FeatureDifference,
)
from chess_coach.exact import adjudicate_fide_terminal_score
from chess_coach.state import (
    adjudicate_terminal, board_from_history, build_position_history, enumerate_decision_actions, make_action_id,
)

from .lineage import CascadeInvalidationTracker, support_groups
from .topology import CircularJustificationError, FactTopology

_ARTIFACT_TYPES = frozenset(get_args(EvidenceArtifact))
_KINDS = {
    PositionHistory: "REPLAY", RuleConfiguration: "RULE_CONFIG",
    SearchBudgetEvidence: "SEARCH_BUDGET", ComparisonBudgetEvidence: "SEARCH_BUDGET",
    SearchResult: "STOCKFISH_SEARCH",
    SearchEvent: "STOCKFISH_SEARCH", AdjudicationEvidence: "ADJUDICATION",
    HumanPolicy: "HUMAN_POLICY_MODEL", ReplyEvidence: "REPLY_COVERAGE",
}
_LEAF_TYPES = (PositionHistory, RuleConfiguration, SearchBudgetEvidence)


def _make_node(
    artifact: EvidenceArtifact, fingerprint: str, groups: tuple[tuple[str, ...], ...],
) -> EvidenceNode:
    provenance = _KINDS.get(type(artifact), "DERIVED")
    payload = (provenance, type(artifact).__name__, artifact.model_dump(mode="json"), fingerprint, groups)
    encoded = dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return EvidenceNode(
        node_id=sha256(encoded).hexdigest(), dependency_fingerprint=fingerprint,
        provenance=provenance, artifact=artifact, support_groups=groups,
    )


def _references(artifact: EvidenceArtifact) -> set[str]:
    fields = (
        "fact_id", "relation_id", "comparison_id", "certificate_id", "search_id",
        "branch_id", "proof_id", "event_id", "diff_id", "resource_id", "threat_id",
        "feature_id", "plan_id", "evidence_id", "hypothesis_id", "dependency_id", "reply_id", "decision_id",
    )
    # Only owner IDs count. A hypothesis' comparison ID, for example, is a reference.
    owner_field = next(iter(type(artifact).__annotations__))
    refs = {getattr(artifact, owner_field)} if owner_field in fields else set()
    if isinstance(artifact, SearchResult):
        refs.update(line.pv_id for line in artifact.lines)
    return refs


def _require_refs(required: Iterable[str], parents: tuple[EvidenceArtifact, ...]) -> None:
    missing = set(required).difference(*(_references(parent) for parent in parents))
    if missing:
        raise ValueError(f"missing artifact reference: {sorted(missing)}")


def _history(history_id: str, parents: tuple[EvidenceArtifact, ...]) -> PositionHistory:
    for parent in parents:
        if isinstance(parent, PositionHistory) and parent.history_id == history_id:
            return parent
    raise ValueError(f"missing replay history {history_id}")


def _budget(search: SearchResult) -> SearchBudgetEvidence:
    return SearchBudgetEvidence(
        history_id=search.root_history_id, search_id=search.search_id,
        nodes_requested=search.node_budget, nodes_observed=search.nodes_searched,
        completed_depth=search.lines[0].depth if search.status == "COMPLETE" and search.lines else None,
        multipv=search.multipv_requested,
    )


def _validate(node: EvidenceNode, mandatory: tuple[EvidenceArtifact, ...]) -> None:
    artifact = node.artifact
    if not node.support_groups and not isinstance(artifact, _LEAF_TYPES):
        raise ValueError("derived evidence requires supporting leaves")
    if isinstance(artifact, PositionHistory):
        if artifact != build_position_history(artifact.starting_fen, artifact.moves_uci):
            raise ValueError("recorded history differs from fresh replay")
    elif isinstance(artifact, ComparisonBudgetEvidence):
        _history(artifact.root_history_id, mandatory)
    elif isinstance(artifact, ObjectiveClaim):
        _history(artifact.root_history_id, mandatory)
    elif isinstance(artifact, ProbeObservation):
        root = _history(artifact.root_history_id, mandatory)
        _require_refs(artifact.search_ids, tuple(p for p in mandatory if isinstance(p, SearchResult)))
        if any(
            not any(isinstance(p, PositionHistory) and p.starting_fen == root.starting_fen
                    and p.moves_uci == root.moves_uci + path for p in mandatory)
            for path in artifact.paths_uci
        ):
            raise ValueError("probe observation lacks its replayed branch")
    elif isinstance(artifact, SearchResult):
        history = _history(artifact.root_history_id, mandatory)
        if (history.current_position.position_id != artifact.root_position_id
                or _budget(artifact) not in mandatory):
            raise ValueError("search history or budget/depth provenance differs")
        board = board_from_history(history)
        for line in artifact.lines:
            if artifact.restricted_root_move is not None and line.moves_uci[:1] != (artifact.restricted_root_move,):
                raise ValueError("search variation violates the root restriction")
            replay = board.copy(stack=False)
            for move in line.moves_uci:
                replay.push_uci(move)
    elif isinstance(artifact, SearchEvent):
        _require_refs((artifact.search_id,), tuple(p for p in mandatory if isinstance(p, SearchResult)))
    elif isinstance(artifact, HumanPolicy):
        history = _history(artifact.history_id, mandatory)
        if artifact.status == "AVAILABLE" and set(artifact.raw_legal_probs) != set(history.current_position.legal_moves_uci):
            raise ValueError("Maia policy does not cover the legal moves")
    elif isinstance(artifact, AdjudicationEvidence):
        history = _history(artifact.history_id, mandatory)
        score = artifact.evaluation
        low, high = artifact.utility_bounds
        if low > high or (low == high and score.expected_score != low):
            raise ValueError("adjudication disagrees with its utility bounds")
        if artifact.rule_config not in mandatory:
            raise ValueError("adjudication lacks its rule configuration")
        if score.evidence_tag.source == Source.CHESS_RULES:
            terminal = adjudicate_fide_terminal_score(
                history, artifact.rule_config, root_side=artifact.root_side, perspective=score.perspective,
            )
            if terminal is None or terminal.evaluation != score or terminal.utility_bounds != artifact.utility_bounds:
                raise ValueError("terminal adjudication differs from fresh replay")
        elif score.evidence_tag.source != Source.EXACT_TABLEBASE or score.eval_type not in (
            EvalType.EXACT_TABLEBASE_RESULT, EvalType.CONDITIONAL_TABLEBASE_RESULT,
        ) or artifact.tablebase_manifest_digest is None:
            raise ValueError("adjudication requires rule or Syzygy provenance")
    elif isinstance(artifact, ReplyEvidence):
        _validate_reply(artifact, mandatory)
    elif isinstance(artifact, EvidenceFact):
        history = _history(artifact.history_id, mandatory)
        if artifact.position_id != history.current_position.position_id:
            raise ValueError("fact position differs from replay")
        if artifact.evidence_tag.source in (Source.STOCKFISH_SEARCH, Source.HUMAN_POLICY_MODEL):
            if artifact.verification_state == Status.VERIFIED or artifact.evidence_tag.status == Status.VERIFIED:
                raise ValueError("search and policy estimates cannot become verified chess facts")
        _require_refs(artifact.supporting_artifact_ids, mandatory)
    elif isinstance(artifact, EvidenceRelationship):
        _require_refs((artifact.from_fact_id, artifact.to_fact_id),
                      tuple(p for p in mandatory if isinstance(p, EvidenceFact)))
        if artifact.from_fact_id == artifact.to_fact_id:
            raise CircularJustificationError("relationship links a fact to itself")
        if artifact.supporting_certificate_id is not None:
            _require_refs((artifact.supporting_certificate_id,),
                          tuple(p for p in mandatory if isinstance(p, ExplanationCertificate)))
    elif isinstance(artifact, CounterfactualComparison):
        _validate_comparison(artifact, mandatory)
    elif isinstance(artifact, FeatureDifference) and artifact.legality_matrix:
        from chess_coach.verify import verify_legality_matrix

        histories = [parent for parent in mandatory if isinstance(parent, PositionHistory)]
        if len(histories) != 3:
            raise ValueError("legality difference requires its root and two replay histories")
        root, *branches = sorted(histories, key=lambda history: history.ply_index)
        paths = {}
        for branch in branches:
            if (branch.starting_fen != root.starting_fen
                    or branch.moves_uci[:root.ply_index] != root.moves_uci):
                raise ValueError("legality difference branch differs from its root history")
            path = branch.moves_uci[root.ply_index:]
            if not path:
                raise ValueError("legality difference branch has no candidate move")
            paths[make_action_id(DecisionActionKind.PLAY_MOVE, path[0])] = path
        if (artifact.root_position_id != root.current_position.position_id
                or set(paths) != set(artifact.legality_matrix)
                or set(paths) != {artifact.action_a_id, artifact.action_b_id}
                or not verify_legality_matrix(root, paths, artifact.legality_matrix).passed):
            raise ValueError("legality difference disagrees with independent replay")
    elif isinstance(artifact, ExplanationHypothesis):
        _require_refs((artifact.comparison_id, *artifact.supporting_fact_ids, *artifact.distinguishing_fact_ids), mandatory)
    elif isinstance(artifact, ExplanationCertificate):
        root = _history(artifact.history_id, mandatory)
        if root.current_position.position_id != artifact.root_position_id:
            raise ValueError("certificate position differs from replay")
        if artifact.dependency_fingerprint != node.dependency_fingerprint:
            raise ValueError("certificate and graph dependency fingerprints differ")
        _require_refs((
            *artifact.supporting_fact_ids, *artifact.distinguishing_fact_ids,
            *artifact.supporting_variation_ids, *artifact.opponent_response_ids,
            *artifact.alternative_defense_ids, *artifact.proof_ids, *artifact.engine_search_ids,
        ), mandatory)
    elif isinstance(artifact, ApprovedClaim):
        if artifact.dependency_fingerprint != node.dependency_fingerprint:
            raise ValueError("claim and graph dependency fingerprints differ")
        certificate = (artifact.certificate_id,) if artifact.certificate_id is not None else ()
        _require_refs((*artifact.supporting_fact_ids, *artifact.supporting_relation_ids, *certificate), mandatory)
        if artifact.authorized_quantifier in (Quantifier.FOR_ALL, Quantifier.EXACTLY_ONE):
            if any(
                isinstance(parent, EvidenceFact) and (
                    parent.evidence_tag.quantifier in (Quantifier.EXISTS, Quantifier.SOME_EXAMINED)
                    or parent.evidence_tag.source in (Source.STOCKFISH_SEARCH, Source.HUMAN_POLICY_MODEL)
                )
                for parent in mandatory
            ):
                raise ValueError("sampled evidence cannot support a universal or unique claim")
    elif isinstance(artifact, AnalysisBranch):
        root = _history(artifact.root_history_id, mandatory)
        action = artifact.root_action
        path = ((action.move_uci,) if action.kind == "PLAY_MOVE" else ()) + artifact.continuation_uci
        terminal = build_position_history(root.starting_fen, root.moves_uci + path)
        if (root.current_position.position_id != artifact.root_position_id
                or terminal.current_position.position_id != artifact.terminal_position_id):
            raise ValueError("branch positions differ from replay")
    elif isinstance(artifact, DecisionObservation):
        history = _history(artifact.history_id, mandatory)
        if artifact.rule_config not in mandatory or (
            len(enumerate_decision_actions(history, artifact.rule_config)) != artifact.legal_action_count
        ):
            raise ValueError("decision legal-action count differs from replay")
        if artifact.objective_loss is not None and not any(
            (isinstance(p, SearchResult) and p.root_history_id == history.history_id and p.status == "COMPLETE")
            or (isinstance(p, AdjudicationEvidence) and p.history_id == history.history_id
                and p.utility_bounds[0] == p.utility_bounds[1])
            for p in mandatory
        ):
            raise ValueError("objective loss requires an objective observation")
    elif isinstance(artifact, DecisionDependency):
        _require_refs(
            (artifact.from_decision_id, artifact.to_decision_id, artifact.earliest_intervention_decision_id),
            tuple(p for p in mandatory if isinstance(p, DecisionObservation)),
        )
        if artifact.edge_kind == "FINAL_CONSEQUENCE" and artifact.evidence_tag.status != Status.UNKNOWN:
            raise ValueError("a terminal sequence alone does not establish final-result causality")


def _validate_reply(reply: ReplyEvidence, parents: tuple[EvidenceArtifact, ...]) -> None:
    candidate = _history(reply.candidate_history_id, parents)
    child = _history(reply.reply_history_id, parents)
    if (reply.rule_config not in parents or candidate.starting_fen != child.starting_fen
            or child.moves_uci != candidate.moves_uci + (reply.reply_uci,)
            or adjudicate_terminal(candidate, reply.rule_config) is not None):
        raise ValueError("reply does not follow a live candidate history")
    search = next((p for p in parents if isinstance(p, SearchResult) and p.search_id == reply.search_id), None)
    if reply.search_id is not None and search is None:
        raise ValueError("fixed reply references a missing search")
    if search is not None:
        if (search.root_history_id != child.history_id or search.phase != 4
                or search.restricted_root_move is not None):
            raise ValueError("reply requires a search of its fixed continuation")
    if reply.coverage == "OBJECTIVE_SEARCH" and (search is None or search.status != "COMPLETE" or not search.lines):
        raise ValueError("objective reply requires a complete fixed-reply Stockfish result")
    if reply.coverage == "EXACT_ADJUDICATION" and not any(
        isinstance(parent, AdjudicationEvidence) and parent.history_id == child.history_id
        and parent.rule_config == reply.rule_config and parent.utility_bounds[0] == parent.utility_bounds[1]
        for parent in parents
    ):
        raise ValueError("exact reply requires a matching adjudication")
    if reply.coverage == "INCOMPLETE_SEARCH" and (search is None or search.status == "COMPLETE"):
        raise ValueError("incomplete reply requires an incomplete fixed-reply search")
    if reply.coverage == "BUDGET_EXHAUSTED":
        if not any(isinstance(p, ComparisonBudgetEvidence) for p in parents):
            raise ValueError("budget-truncated reply requires its comparison budget")
        if search is not None and search.status != "BUDGET_EXHAUSTED":
            raise ValueError("reply truncation differs from its recorded search")


def _validate_comparison(comparison: CounterfactualComparison, parents: tuple[EvidenceArtifact, ...]) -> None:
    root = _history(comparison.root_history_id, parents)
    if root.current_position.position_id != comparison.root_position_id:
        raise ValueError("comparison position differs from replay")
    if any(diff not in parents for diff in comparison.immediate_diffs):
        raise ValueError("comparison lacks matching feature evidence")
    rules = tuple(parent for parent in parents if isinstance(parent, RuleConfiguration))
    if len(rules) != 1:
        raise ValueError("comparison requires one rule configuration")
    searches = {p.search_id: p for p in parents if isinstance(p, SearchResult)}
    for action_id, label in ((comparison.candidate_a_id, "after_a"), (comparison.candidate_b_id, "after_b")):
        child = next((
            p for p in parents if isinstance(p, PositionHistory)
            and p.starting_fen == root.starting_fen and p.moves_uci[:-1] == root.moves_uci
            and p.moves_uci and make_action_id(DecisionActionKind.PLAY_MOVE, move_uci=p.moves_uci[-1]) == action_id
        ), None)
        if child is None:
            raise ValueError("comparison lacks candidate history")
        expected = set(child.current_position.legal_moves_uci) if adjudicate_terminal(child, rules[0]) is None else set()
        replies = [p for p in parents if isinstance(p, ReplyEvidence)
                   and p.candidate_history_id == child.history_id and p.rule_config == rules[0]]
        coverage = {r.reply_uci: r for r in replies}
        if coverage.keys() != expected or len(coverage) != len(replies):
            raise ValueError("comparison lacks a complete legal-reply inventory")
        tests = {}
        for test in comparison.same_response_tests:
            move, info = test["reply_uci"], test[label]
            if move in tests or info["legal"] != (move in coverage):
                raise ValueError("comparison reply legality differs from replay")
            tests[move] = info
            probe = info.get("fixed_reply_probe")
            if probe is None:
                continue
            reply = coverage.get(move)
            if (reply is None or probe["history_id"] != reply.reply_history_id
                    or tuple(probe["moves_uci"]) != (child.moves_uci[-1], move)
                    or probe["search_id"] != reply.search_id):
                raise ValueError("comparison fixed reply differs from recorded provenance")
            search = searches.get(reply.search_id)
            if probe["status"] == "COMPLETE":
                if (reply.coverage != "OBJECTIVE_SEARCH" or search is None
                        or probe["lines_uci"] != [list(line.moves_uci) for line in search.lines]
                        or probe["evaluation"] != search.lines[0].evaluation.model_dump(mode="json")):
                    raise ValueError("comparison claims an objective result without matching fixed-reply search")
            elif probe["status"] == "EXACT":
                if reply.coverage != "EXACT_ADJUDICATION" or not any(
                    isinstance(p, AdjudicationEvidence) and p.history_id == reply.reply_history_id
                    and p.evaluation.model_dump(mode="json") == probe["evaluation"] for p in parents
                ):
                    raise ValueError("comparison claims an exact result without matching adjudication")
        if any(r.coverage != "SYMBOLIC_ONLY" and not tests.get(r.reply_uci, {}).get("fixed_reply_probe") for r in replies):
            raise ValueError("comparison omits fixed-reply provenance")


class EvidenceGraph(FactTopology):
    """Reconstructible evidence and live lineage over existing domain artifacts.

    The inherited fact/edge view is retained for callers that only check topology.
    Reconstruction and caching require fully bound artifacts through add_artifact.
    """

    def __init__(self) -> None:
        super().__init__()
        self._nodes: dict[str, EvidenceNode] = {}
        self._causal_edges: dict[str, EvidenceRelationship] = {}
        self._lineage = CascadeInvalidationTracker()
        self._lock = RLock()

    def add_artifact(
        self, artifact: EvidenceArtifact, *, dependency_fingerprint: str,
        required: Iterable[str] = (), alternatives: Iterable[Iterable[str]] = (),
    ) -> str:
        model = type(artifact)
        if model not in _ARTIFACT_TYPES:
            raise TypeError(f"unsupported evidence artifact {model.__name__}")
        artifact = model.model_validate_json(artifact.model_dump_json())
        node = _make_node(artifact, dependency_fingerprint, support_groups(required, alternatives))
        with self._lock:
            self._insert(node)
        return node.node_id

    def _insert(self, node: EvidenceNode, *, check_active_causality: bool = True) -> None:
        if node.node_id in self._nodes:
            if not self._lineage.is_valid(node.node_id):
                raise ValueError(f"invalidated evidence {node.node_id} cannot be reused")
            return
        self._check(node, self._nodes)
        if check_active_causality and isinstance(node.artifact, EvidenceRelationship):
            self._check_causal_edges((
                *(r for r_id, r in self._causal_edges.items() if self._lineage.is_valid(r_id)), node.artifact,
            ))
        self._lineage.register(
            node.node_id, kind=node.provenance, dependency_fingerprint=node.dependency_fingerprint,
            alternative_supports=node.support_groups,
        )
        self._nodes[node.node_id] = node
        if isinstance(node.artifact, EvidenceRelationship):
            self._causal_edges[node.node_id] = node.artifact

    @staticmethod
    def _check_causal_edges(relationships: Iterable[EvidenceRelationship]) -> None:
        edges: dict[str, set[str]] = {}
        for relation in relationships:
            edges.setdefault(relation.to_fact_id, set()).add(relation.from_fact_id)
        try:
            TopologicalSorter(edges).prepare()
        except CycleError as exc:
            raise CircularJustificationError("causal relationships contain a cycle") from exc

    @staticmethod
    def _check(
        node: EvidenceNode, nodes: dict[str, EvidenceNode], *, omitted: frozenset[str] = frozenset(),
    ) -> None:
        groups = support_groups((), node.support_groups)
        if node != _make_node(node.artifact, node.dependency_fingerprint, groups):
            raise ValueError(f"invalid evidence digest, provenance or support groups for {node.node_id}")
        refs = {ref for group in groups for ref in group}
        if node.node_id in refs:
            raise CircularJustificationError(f"artifact {node.node_id} depends on itself")
        if missing := refs - nodes.keys() - omitted:
            raise KeyError(f"missing evidence node: {sorted(missing)}")
        if any(len(group) == 1 and group[0] not in nodes for group in groups):
            raise ValueError("missing required evidence")
        mandatory = tuple(
            nodes[group[0]].artifact for group in groups if len(group) == 1
        )
        _validate(node, mandatory)

    def get(self, node_id: str) -> EvidenceNode | None:
        """Return a detached copy of cached live evidence."""
        with self._lock:
            return self._nodes[node_id].model_copy(deep=True) if self._lineage.is_valid(node_id) else None

    def invalidate(self, node_id: str) -> frozenset[str]:
        """Tombstone an observation and every dependent with insufficient remaining support."""
        with self._lock:
            return self._lineage.invalidate_artifact(node_id)

    def invalidate_on_fingerprint_change(self, old: str, new: str) -> frozenset[str]:
        with self._lock:
            return self._lineage.invalidate_on_fingerprint_change(old, new)

    def snapshot(self) -> EvidenceGraphSnapshot:
        with self._lock:
            return EvidenceGraphSnapshot(
                nodes=tuple(self._nodes[node_id].model_copy(deep=True) for node_id in sorted(self._nodes)),
                invalidated_node_ids=tuple(sorted(n for n in self._nodes if not self._lineage.is_valid(n))),
                retired_fingerprints=self._lineage.retired_fingerprints(),
            )

    @classmethod
    def from_snapshot(cls, snapshot: EvidenceGraphSnapshot) -> "EvidenceGraph":
        graph = cls()
        snapshot = EvidenceGraphSnapshot.model_validate_json(snapshot.model_dump_json())
        nodes = {node.node_id: node for node in snapshot.nodes}
        tombstones = set(snapshot.invalidated_node_ids)
        if len(nodes) != len(snapshot.nodes) or len(tombstones) != len(snapshot.invalidated_node_ids):
            raise ValueError("duplicate evidence node or tombstone")
        if tombstones - nodes.keys():
            raise ValueError("tombstone references missing evidence")
        for node in _ordered(nodes):
            graph._insert(node, check_active_causality=False)
        for node_id in sorted(tombstones):
            graph.invalidate(node_id)
        for fingerprint in snapshot.retired_fingerprints:
            graph._lineage.retire_fingerprint(fingerprint)
        if set(graph.snapshot().invalidated_node_ids) != tombstones:
            raise ValueError("snapshot contains valid evidence with invalidated support")
        graph._check_causal_edges(r for r_id, r in graph._causal_edges.items() if r_id not in tombstones)
        return graph

    def reconstruct(self, node_id: str) -> tuple[EvidenceNode, ...]:
        """Replay the live support subgraph without rerunning Stockfish or Maia."""
        with self._lock:
            nodes: dict[str, EvidenceNode] = {}
            queue = deque((node_id,))
            while queue:
                current = queue.popleft()
                if current in nodes:
                    continue
                if not self._lineage.is_valid(current):
                    raise KeyError(f"missing or invalidated evidence {current}")
                node = self._nodes[current]
                nodes[current] = node
                for group in node.support_groups:
                    live = tuple(ref for ref in group if self._lineage.is_valid(ref))
                    if not live:
                        raise ValueError(f"missing live support for {current}")
                    queue.extend(live)
            checked: dict[str, EvidenceNode] = {}
            result = _ordered(nodes, live_only=True)
            omitted = frozenset(self._nodes.keys() - nodes.keys())
            for node in result:
                self._check(node, checked, omitted=omitted)
                checked[node.node_id] = self._nodes[node.node_id]
            self._check_causal_edges(node.artifact for node in result if isinstance(node.artifact, EvidenceRelationship))
            return tuple(node.model_copy(deep=True) for node in result)


def _ordered(nodes: dict[str, EvidenceNode], *, live_only: bool = False) -> tuple[EvidenceNode, ...]:
    edges = {}
    for node_id, node in sorted(nodes.items()):
        parents = {ref for group in node.support_groups for ref in group}
        if not live_only and (missing := parents - nodes.keys()):
            raise KeyError(f"missing evidence node: {sorted(missing)}")
        edges[node_id] = tuple(sorted(parents & nodes.keys()))
    try:
        return tuple(nodes[node_id] for node_id in TopologicalSorter(edges).static_order())
    except CycleError as exc:
        raise CircularJustificationError("evidence support contains a cycle") from exc
