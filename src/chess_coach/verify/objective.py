"""Independent bounded search and exact verification for objective claims."""

from dataclasses import dataclass
import chess

from chess_coach.config import Profile
from chess_coach.contracts.chess_domain import PositionHistory, RuleConfiguration, identity_digest
from chess_coach.contracts.communication import VerificationResult, VerificationViolation
from chess_coach.contracts.epistemic import DecisionActionKind, ProofVerdict, Source
from chess_coach.contracts.evidence_graph import AdjudicationEvidence, ComparisonBudgetEvidence, ObjectiveClaim
from chess_coach.contracts.reasoning import ProofCertificate
from chess_coach.exact import SyzygyProber
from chess_coach.proof.checker import verify_proof_certificate
from chess_coach.state import advance_history, build_position_history, enumerate_decision_actions
from chess_coach.stockfish import MIN_SEARCH_NODES, StockfishPool, search_stops_session

from . import verify_position_history
from .ports import EvidenceLedger, observed_allowance


@dataclass(frozen=True)
class ObjectiveVerification:
    result: VerificationResult
    result_node_id: str
    stockfish_calls: int
    uci_nodes: int
    node_cap: int


def verify_objective_claim(
    graph: EvidenceLedger,
    history: PositionHistory,
    claim: ObjectiveClaim,
    *,
    rule_config: RuleConfiguration,
    profile: Profile,
    pool: StockfishPool | None,
    syzygy: SyzygyProber,
    node_cap: int,
    dependency_fingerprint: str,
    supporting_nodes: tuple[str, ...] = (),
    proof: ProofCertificate | None = None,
) -> ObjectiveVerification:
    """Reconstruct legal alternatives and gather fresh local oracle observations.

    Stockfish can supply refuting variations and scoped estimates. Exact WDL
    or a complete, independently checked proof is required for publication.
    """
    if node_cap < 0:
        raise ValueError("negative verification node cap")
    if claim.root_history_id != history.history_id or not verify_position_history(history).passed:
        raise ValueError("cannot verify an objective claim against an invalid history")
    for support in supporting_nodes:
        graph.reconstruct(support)
    fresh_history = build_position_history(history.starting_fen, history.moves_uci)
    root_side = fresh_history.current_position.turn
    cap = min(node_cap, profile.max_nodes_per_game)
    root = graph.add_artifact(fresh_history, dependency_fingerprint=dependency_fingerprint)
    rule = graph.add_artifact(rule_config, dependency_fingerprint=dependency_fingerprint)
    budget = graph.add_artifact(
        ComparisonBudgetEvidence(root_history_id=fresh_history.history_id, node_cap=cap),
        dependency_fingerprint=dependency_fingerprint, required=(root,),
    )
    proposition = graph.add_artifact(claim, dependency_fingerprint=dependency_fingerprint, required=(root, rule))
    dependencies = [root, rule, budget, proposition, *supporting_nodes]
    violations = []
    checked = ["fresh_history_replay", "legal_action_inventory", "independent_local_oracles"]
    searches = []
    consumed = 0
    stopped = False

    def reject(code: str, detail: str) -> None:
        violations.append(VerificationViolation(code=code, severity="ERROR", detail=detail, offending_id=claim.claim_id))

    actions = enumerate_decision_actions(fresh_history, rule_config)
    ordered = sorted(
        (a for a in actions if a.kind == DecisionActionKind.PLAY_MOVE),
        key=lambda a: (a.move_uci != claim.played_uci, a.action_id),
    )
    utilities: dict[str, float] = {
        a.action_id: 0.5 for a in actions if a.kind != DecisionActionKind.PLAY_MOVE
    }
    selected = "play:" + claim.played_uci
    if not ordered or ordered[0].action_id != selected:
        reject("ILLEGAL_MOVE", "claimed action is outside the independent legal inventory")
    elif claim.kind == "FORCED_MATE" and (
        proof is not None and proof.verdict == ProofVerdict.PROVED and proof.rule_config == rule_config
        and proof.proving_side == root_side and claim.horizon_plies is not None
        and 0 < proof.horizon_plies <= claim.horizon_plies <= profile.proof_max_plies
        and proof.proof_tree_nodes.get("root", {}).get("witness_move_uci") == claim.played_uci
        and proof.target_predicate == f"forced_checkmate_within({root_side}, {proof.horizon_plies})"
        and verify_proof_certificate(fresh_history, proof).passed
    ):
        dependencies.append(graph.add_artifact(proof, dependency_fingerprint=dependency_fingerprint, required=(root, rule)))
        checked.append("universal_defense_proof")
    else:
        # For a forced consequence only the selected branch is relevant. A
        # uniqueness/optimality claim also needs every competing legal action.
        candidates = ordered if claim.kind in {"UNIQUE_OPTIMAL", "OPTIMAL"} else ordered[:1]
        for action in candidates:
            branch = advance_history(fresh_history, action.move_uci)
            branch_id = graph.add_artifact(branch, dependency_fingerprint=dependency_fingerprint, required=(root,))
            dependencies.append(branch_id)
            adjudication = syzygy.adjudicate(branch, rule_config, root_side=root_side)
            score = adjudication.evaluation
            if score.evidence_tag.source in (Source.CHESS_RULES, Source.EXACT_TABLEBASE):
                dependencies.append(graph.add_artifact(
                    AdjudicationEvidence(
                        history_id=branch.history_id, rule_config=rule_config, root_side=root_side,
                        tablebase_manifest_digest=syzygy.manifest_digest
                        if score.evidence_tag.source == Source.EXACT_TABLEBASE else None,
                        evaluation=score, utility_bounds=adjudication.utility_bounds,
                    ), dependency_fingerprint=dependency_fingerprint, required=(branch_id, rule),
                ))
            low, high = adjudication.utility_bounds
            if low == high:
                utilities[action.action_id] = low
            remaining = cap - consumed
            grant = min(profile.confirmation_nodes, remaining * 20 // 21)
            if low != high and pool is not None and not stopped and grant >= MIN_SEARCH_NODES:
                result = pool.search_sync(branch, node_budget=grant, clear_hash=True, phase=4, root_side=root_side)
                consumed += result.nodes_searched
                stopped = search_stops_session(result)
                searches.append(result)
                allowance = graph.add_artifact(observed_allowance(result), dependency_fingerprint=dependency_fingerprint,
                                               required=(branch_id, budget))
                dependencies.append(graph.add_artifact(result, dependency_fingerprint=dependency_fingerprint,
                                                       required=(branch_id, allowance)))
        if claim.kind == "FORCED_MATE":
            board = chess.Board(fresh_history.starting_fen)
            for move in (*fresh_history.moves_uci, claim.played_uci):
                board.push_uci(move)
            if not (board.is_checkmate() and claim.horizon_plies is not None and claim.horizon_plies >= 1):
                reject("MISSING_DEFENSE_BRANCH", "forced mate requires complete proof covering legal defenses and draw claims")
        elif claim.kind == "FORCED_WIN":
            if utilities.get(selected) != 1.0:
                reject("MISSING_DEFENSE_BRANCH", "selected action lacks an exact winning adjudication")
        elif len(utilities) != len(actions):
            reject("MISSING_DEFENSE_BRANCH", "at least one legal competing action lacks exact objective adjudication")
        elif claim.kind in {"UNIQUE_OPTIMAL", "OPTIMAL"}:
            rivals = (utility for action_id, utility in utilities.items() if action_id != selected)
            own = utilities[selected]
            if any(utility > own or (utility == own and claim.kind == "UNIQUE_OPTIMAL") for utility in rivals):
                reject("FORBIDDEN_CONVERSION", "the independently adjudicated alternatives contradict the claim")
        else:
            reject("FORBIDDEN_CONVERSION", "unknown objective claim kind")
    if violations and searches:
        checked.append("stockfish_search_observations")
    result = VerificationResult(
        verification_id=identity_digest("objective_verification", claim.claim_id, dependencies,
                                        [v.code for v in violations]),
        target_artifact_id=claim.claim_id, passed=not violations, violations=tuple(violations),
        checked_procedures=tuple(checked), repaired=False,
        abstained_sections=("objective_claim",) if violations else (),
    )
    result_id = graph.add_artifact(result, dependency_fingerprint=dependency_fingerprint, required=dependencies)
    return ObjectiveVerification(result, result_id, len(searches), consumed, cap)
