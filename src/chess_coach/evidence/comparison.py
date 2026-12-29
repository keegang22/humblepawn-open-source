"""Bind existing M4 observations to the evidence graph without repeating search."""

from collections.abc import Sequence

from chess_coach.contracts.chess_domain import DecisionAction, PositionHistory, RuleConfiguration, identity_digest
from chess_coach.contracts.evidence_graph import AdjudicationEvidence, ComparisonBudgetEvidence, ReplyEvidence
from chess_coach.contracts.epistemic import Source
from chess_coach.contracts.oracles import HumanPolicy
from chess_coach.contracts.reasoning import ExplanationHypothesis
from chess_coach.counterfactual import CounterfactualBundle
from chess_coach.state import adjudicate_terminal, build_position_history

from .graph import EvidenceGraph, _budget


def bind_comparison_evidence(
    graph: EvidenceGraph,
    history: PositionHistory,
    actions: tuple[DecisionAction, DecisionAction],
    bundle: CounterfactualBundle,
    *,
    rule_config: RuleConfiguration,
    dependency_fingerprint: str,
    reply_policies: Sequence[HumanPolicy] = (),
    hypotheses: Sequence[ExplanationHypothesis] = (),
) -> str:
    """Record a comparison, all legal reply coverage, and any ranked hypotheses."""
    comparison = bundle.comparison
    if ((comparison.candidate_a_id, comparison.candidate_b_id) != tuple(a.action_id for a in actions)
            or comparison.root_history_id != history.history_id):
        raise ValueError("comparison does not belong to the supplied root and actions")

    def add(artifact, *parents: str) -> str:
        return graph.add_artifact(artifact, dependency_fingerprint=dependency_fingerprint, required=parents)

    root = add(history)
    rule = add(rule_config)
    histories = {(): (history, root)}

    def branch(path: tuple[str, ...]) -> tuple[PositionHistory, str]:
        if path not in histories:
            parent, parent_id = branch(path[:-1])
            child = build_position_history(parent.starting_fen, parent.moves_uci + path[-1:])
            histories[path] = (child, add(child, parent_id))
        return histories[path]

    budget = (add(ComparisonBudgetEvidence(root_history_id=history.history_id,
                                         node_cap=bundle.search_node_cap), root),) if bundle.search_node_cap is not None else ()
    dependencies = [root, rule, *budget]
    observations = {}
    seen_searches = set()
    for probe in bundle.probe_observations:
        position, position_id = branch(probe.moves_uci)
        if position.history_id != probe.history_id:
            raise ValueError("probe recorded a different replay history")
        parents = []
        if probe.search is not None:
            if probe.search not in bundle.searches:
                raise ValueError("probe search is absent from the comparison bundle")
            seen_searches.add(probe.search.search_id)
            budget_id = add(_budget(probe.search), position_id, *budget)
            parents.append(add(probe.search, position_id, budget_id))
        if probe.adjudication is not None:
            parents.append(add(AdjudicationEvidence(
                history_id=position.history_id, rule_config=rule_config,
                root_side=history.current_position.turn,
                tablebase_manifest_digest=(
                    bundle.tablebase_manifest_digest
                    if probe.adjudication.evaluation.evidence_tag.source == Source.EXACT_TABLEBASE else None
                ),
                evaluation=probe.adjudication.evaluation, utility_bounds=probe.adjudication.utility_bounds,
            ), position_id, rule))
        dependencies.extend(parents)
        observations.setdefault(probe.moves_uci, []).append((probe, tuple(parents)))
    if seen_searches != {search.search_id for search in bundle.searches}:
        raise ValueError("comparison contains a search without a replayable probe")

    for action, label in zip(actions, ("after_a", "after_b"), strict=True):
        if action.kind != "PLAY_MOVE" or action.move_uci is None:
            raise ValueError("comparison evidence requires two played-move candidates")
        candidate, candidate_id = branch((action.move_uci,))
        dependencies.append(candidate_id)
        for policy in reply_policies:
            if policy.history_id == candidate.history_id:
                dependencies.append(add(policy, candidate_id))

        tests = {test["reply_uci"]: test[label] for test in comparison.same_response_tests}
        if adjudicate_terminal(candidate, rule_config) is not None:
            continue
        for reply in sorted(candidate.current_position.legal_moves_uci):
            path = (action.move_uci, reply)
            child, child_id = branch(path)
            coverage = "SYMBOLIC_ONLY"
            parents = ()
            search_id = None
            recorded = tests.get(reply, {}).get("fixed_reply_probe")
            if recorded is not None:
                matching = next((
                    (probe, support) for probe, support in observations.get(path, ())
                    if probe.evidence() == recorded
                ), None)
                if matching is None:
                    raise ValueError("fixed reply lacks matching probe provenance")
                probe, parents = matching
                search_id = probe.search.search_id if probe.search is not None else None
                if probe.status == "EXACT":
                    coverage = "EXACT_ADJUDICATION"
                elif probe.status == "BUDGET_EXHAUSTED":
                    coverage = "BUDGET_EXHAUSTED"
                elif probe.search is not None:
                    coverage = "OBJECTIVE_SEARCH" if probe.replies else "INCOMPLETE_SEARCH"
                else:
                    coverage = "OBJECTIVE_UNAVAILABLE"
            dependencies.append(add(ReplyEvidence(
                reply_id=identity_digest("reply_evidence", candidate.history_id, reply),
                candidate_history_id=candidate.history_id, reply_uci=reply,
                reply_history_id=child.history_id, rule_config=rule_config, search_id=search_id, coverage=coverage,
            ), candidate_id, child_id, rule, *parents, *(budget if recorded is not None else ())))

    features = {}
    legality_paths = {diff_id: (path_a, path_b) for diff_id, path_a, path_b in bundle.legality_paths}
    for diff in comparison.immediate_diffs:
        paths = legality_paths.get(diff.diff_id, ())
        features[diff.diff_id] = add(diff, root, rule, *(branch(path)[1] for path in paths))
    for resource in bundle.resource_accesses:
        features[resource.resource_id] = add(resource, root, rule)
    for threat in bundle.threats:
        features[threat.threat_id] = add(threat, root, rule)
    comparison_id = add(comparison, *dependencies, *features.values())
    for hypothesis in hypotheses:
        supports = set(hypothesis.supporting_fact_ids) | set(hypothesis.distinguishing_fact_ids)
        add(hypothesis, comparison_id, *(features[support] for support in sorted(supports)))
    return comparison_id
