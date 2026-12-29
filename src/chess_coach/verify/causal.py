"""Independent replay of typed causal links."""

import chess

from chess_coach.config import Profile, load_settings
from chess_coach.contracts.chess_domain import PositionHistory, RuleConfiguration, identity_digest
from chess_coach.contracts.communication import EvidenceFact, EvidenceRelationship, VerificationResult, VerificationViolation
from chess_coach.contracts.epistemic import ExplanatoryRelation, Source
from chess_coach.contracts.evidence_graph import AdjudicationEvidence, ComparisonBudgetEvidence
from chess_coach.exact import SyzygyProber
from chess_coach.state import build_position_history
from chess_coach.stockfish import MIN_SEARCH_NODES, StockfishPool, search_stops_session

from . import _allows_mate, _fresh_board_replay, verify_position_history
from .ports import EvidenceLedger, observed_allowance


def _endpoints(history: PositionHistory, relation: EvidenceRelationship, facts: tuple[EvidenceFact, ...]):
    nodes = {fact.fact_id: fact for fact in facts}
    source = nodes.get(relation.from_fact_id)
    target = nodes.get(relation.to_fact_id)
    if (source is None or target is None or source == target or source.decision_id != target.decision_id
            or source.moves_uci == target.moves_uci):
        return None
    for fact in (source, target):
        if (fact.history_id != history.history_id or fact.position_id != history.current_position.position_id
                or fact.ply != history.ply_index or not fact.moves_uci):
            return None
    return source, target


def replayed_rule_link(history: PositionHistory, relation: EvidenceRelationship, facts: tuple[EvidenceFact, ...]) -> bool:
    """Verify a specific legality or resource contrast without producer flags."""
    pair = _endpoints(history, relation, facts)
    if pair is None:
        return False
    source, target = pair
    if relation.explanatory_relation == ExplanatoryRelation.LEGALITY_CHANGE:
        if ({source.predicate, target.predicate} != {"legal_move", "illegal_move"}
                or source.moves_uci[-1] != target.moves_uci[-1]):
            return False
        for fact in pair:
            board, errors = _fresh_board_replay(history.starting_fen, history.moves_uci + fact.moves_uci[:-1])
            if errors or board is None or board.is_legal(chess.Move.from_uci(fact.moves_uci[-1])) != (fact.predicate == "legal_move"):
                return False
        return True
    if relation.explanatory_relation == ExplanatoryRelation.RESOURCE_PREVENTED:
        if source.predicate != "allows_mate_in_one" or target.predicate != "prevents_mate_in_one":
            return False
        if len(source.moves_uci) != 1 or len(target.moves_uci) != 1:
            return False
        a, errors_a = _fresh_board_replay(history.starting_fen, history.moves_uci + source.moves_uci)
        b, errors_b = _fresh_board_replay(history.starting_fen, history.moves_uci + target.moves_uci)
        return bool(a is not None and b is not None and not errors_a and not errors_b
                    and a.turn == b.turn and _allows_mate(a) and not b.is_game_over() and not _allows_mate(b))
    return False


def verify_causal_link(
    graph: EvidenceLedger,
    relation_node_id: str,
    history: PositionHistory,
    *,
    rule_config: RuleConfiguration,
    syzygy: SyzygyProber,
    stockfish: StockfishPool | None = None,
    profile: Profile | None = None,
    node_cap: int = 0,
) -> tuple[VerificationResult, str | None]:
    """Reconstruct graph support and test the causal proposition on fresh boards."""
    try:
        witnesses = graph.reconstruct(relation_node_id)
    except (KeyError, ValueError):
        witnesses = ()
    relation = witnesses[-1].artifact if witnesses else None
    facts = tuple(n.artifact for n in witnesses if isinstance(n.artifact, EvidenceFact))
    passed = False
    parents = [relation_node_id]
    checked = ["live_graph_reconstruction", "causal_endpoint_binding", "fresh_branch_replay"]
    if isinstance(relation, EvidenceRelationship) and verify_position_history(history).passed:
        passed = replayed_rule_link(history, relation, facts)
        pair = _endpoints(history, relation, facts)
        fingerprint = witnesses[-1].dependency_fingerprint
        root = graph.add_artifact(history, dependency_fingerprint=fingerprint)
        rules = graph.add_artifact(rule_config, dependency_fingerprint=fingerprint)
        parents.extend((root, rules))
        if relation.explanatory_relation == ExplanatoryRelation.EXACT_OUTCOME_DIFFERENCE and pair is not None:
            checked.append("independent_exact_adjudication")
            utilities = []
            for fact in pair:
                if fact.predicate != "exact_expected_utility" or fact.unit != "expected_score":
                    break
                board, errors = _fresh_board_replay(history.starting_fen, history.moves_uci + fact.moves_uci)
                if errors or board is None:
                    break
                branch = build_position_history(history.starting_fen, history.moves_uci + fact.moves_uci)
                exact = syzygy.adjudicate(branch, rule_config, root_side=history.current_position.turn)
                lower, upper = exact.utility_bounds
                if lower != upper or fact.numeric_value != lower:
                    break
                position = graph.add_artifact(branch, dependency_fingerprint=fingerprint, required=(root,))
                parents.append(graph.add_artifact(AdjudicationEvidence(
                    history_id=branch.history_id, rule_config=rule_config, root_side=history.current_position.turn,
                    tablebase_manifest_digest=syzygy.manifest_digest
                    if exact.evaluation.evidence_tag.source == Source.EXACT_TABLEBASE else None,
                    evaluation=exact.evaluation, utility_bounds=exact.utility_bounds,
                ), dependency_fingerprint=fingerprint, required=(position, rules)))
                utilities.append(lower)
            passed = len(utilities) == 2 and utilities[0] < utilities[1]
        elif (relation.explanatory_relation == ExplanatoryRelation.SEARCH_SUPPORTED_MECHANISM
              and pair is not None and stockfish is not None and profile is not None
              and replayed_rule_link(history, relation.model_copy(update={
                  "explanatory_relation": ExplanatoryRelation.RESOURCE_PREVENTED,
              }), facts)):
            checked.append("matched_independent_stockfish_search")
            cap = min(node_cap, profile.max_nodes_per_game)
            grant = min(profile.confirmation_nodes, cap * 20 // 42)
            if grant >= MIN_SEARCH_NODES:
                budget = graph.add_artifact(ComparisonBudgetEvidence(
                    root_history_id=history.history_id, node_cap=cap,
                ), dependency_fingerprint=fingerprint, required=(root,))
                utilities = []
                for fact in pair:
                    branch = build_position_history(history.starting_fen, history.moves_uci + fact.moves_uci)
                    position = graph.add_artifact(branch, dependency_fingerprint=fingerprint, required=(root,))
                    search = stockfish.search_sync(
                        branch, node_budget=grant, clear_hash=True, phase=4, root_side=history.current_position.turn,
                    )
                    allocation = graph.add_artifact(observed_allowance(search), dependency_fingerprint=fingerprint,
                                                    required=(position, budget))
                    parents.append(graph.add_artifact(search, dependency_fingerprint=fingerprint,
                                                      required=(position, allocation)))
                    if search_stops_session(search) or search.status != "COMPLETE" or not search.lines:
                        break
                    value = search.lines[0].evaluation.expected_score
                    if value is None:
                        break
                    utilities.append(value)
                passed = (len(utilities) == 2 and utilities[1] - utilities[0]
                          > load_settings().thresholds.practical_tolerance_e)
    violations = () if passed else (VerificationViolation(
        code="UNSUPPORTED_CAUSAL_WORDING", severity="ERROR", offending_id=relation_node_id,
        detail="live, independently replayed endpoints do not establish this causal link",
    ),)
    result = VerificationResult(
        verification_id=identity_digest("verify_causal", relation_node_id, passed),
        target_artifact_id=relation_node_id, passed=passed, violations=violations,
        checked_procedures=tuple(checked), repaired=False, abstained_sections=() if passed else ("causal_link",),
    )
    result_id = graph.add_artifact(
        result, dependency_fingerprint=witnesses[-1].dependency_fingerprint, required=parents,
    ) if witnesses else None
    return result, result_id
