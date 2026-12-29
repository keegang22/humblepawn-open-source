"""Compile publication claims from the live, replayable support of an analysis request."""

from dataclasses import dataclass

import chess

from chess_coach.claims import compile_approved_claims
from chess_coach.contracts.chess_domain import AnalysisBranch, PositionHistory, RuleConfiguration, identity_digest
from chess_coach.contracts.communication import ApprovedClaim, EvidenceFact, EvidenceRelationship
from chess_coach.contracts.epistemic import EvalType, Quantifier, Source, Status
from chess_coach.contracts.evidence_graph import AdjudicationEvidence, DecisionObservation
from chess_coach.contracts.oracles import SearchResult
from chess_coach.contracts.reasoning import ExplanationCertificate, FeatureDifference, ProofCertificate
from chess_coach.evidence import EvidenceGraph
from chess_coach.exact import SyzygyProber, adjudicate_fide_terminal_score
from chess_coach.state import enumerate_decision_actions
from chess_coach.verify import verify_decision_arithmetic, verify_legality_matrix, verify_position_history
from chess_coach.verify.causal import replayed_rule_link
from chess_coach.verify.contrast import CONCEPT_OF


class _ClaimSlots(dict):
    """Read-only scalar slots with the existing dictionary serialization."""

    def _immutable(self, *args, **kwargs):
        raise TypeError("Approved claim slots are immutable")

    __setitem__ = __delitem__ = __ior__ = clear = pop = popitem = setdefault = update = _immutable

    def __deepcopy__(self, memo):
        return self


@dataclass(frozen=True)
class ClaimRequest:
    """Server-owned input, including the current graph and a unique request identifier."""

    graph: EvidenceGraph
    history: PositionHistory
    evidence_nodes: tuple[str, ...]
    request_id: str
    game_id: str
    decision_id: str
    analysis_revision: int
    player_profile_hash: str
    learner_rating: int | None = None
    syzygy: SyzygyProber | None = None
    played_action_id: str | None = None
    issued_certificate_fingerprint: str | None = None

    @property
    def fingerprint(self) -> str:
        if self.issued_certificate_fingerprint is not None:
            return self.issued_certificate_fingerprint
        return identity_digest(
            "claim_request", self.request_id, self.game_id, self.decision_id, self.history.history_id,
            self.analysis_revision, self.player_profile_hash, self.evidence_nodes, self.played_action_id,
        )


def _tail(root: PositionHistory, child: PositionHistory) -> tuple[str, ...] | None:
    if root.starting_fen == child.starting_fen and child.moves_uci[:root.ply_index] == root.moves_uci:
        return child.moves_uci[root.ply_index:]
    return None


def _replay(history: PositionHistory) -> chess.Board:
    board = chess.Board(history.starting_fen)
    for move in history.moves_uci:
        board.push_uci(move)
    return board


def _line_notation(board: chess.Board, tokens: tuple[str, ...]) -> str:
    try:
        moves = tuple(chess.Move.from_uci(token) for token in tokens)
        if len(moves) == 1:
            return board.san(moves[0]) if board.is_legal(moves[0]) else ""
        return board.variation_san(moves) if moves else ""
    except ValueError:
        return ""


def _mate_witness(board: chess.Board, action: str) -> chess.Move | None:
    branch = board.copy()
    branch.push_uci(action.removeprefix("play:"))
    return next((reply for reply in sorted(branch.legal_moves, key=chess.Move.uci)
                 if branch.gives_check(reply) and branch.san(reply).endswith("#")), None)


def _concept_slots(board: chess.Board, slots: dict) -> dict[str, str]:
    """Name the pieces on a verified difference's squares by replaying the move."""
    branch = board.copy()
    squares = str(slots["squares"]).split(",")
    if slots["predicate"] == "castling_rights":
        king, rook = (chess.parse_square(name) for name in squares)
        return {"wing": "kingside" if rook > king else "queenside"}
    branch.push_uci(str(slots["moves"]))
    named = {}
    if slots["predicate"] == "allows_double_attack":
        reply = chess.Move(chess.parse_square(squares[0]), chess.parse_square(squares[1]))
        named["san_reply"] = branch.san(reply)
        branch.push(reply)
        squares = squares[1:]
    pieces = [chess.piece_name(branch.piece_type_at(chess.parse_square(name))) for name in squares]
    return {**named, "pieces": ",".join(pieces), "squares": ",".join(squares)}


def _coaching_slots(
    claim: ApprovedClaim, board: chess.Board, contrast: ApprovedClaim | None,
    contrast_fact: ApprovedClaim | None = None,
) -> dict[str, str | int | float]:
    """Translate replayed moves for display while retaining the original evidence slots."""
    slots = dict(claim.slot_values)
    for field in ("candidate_a", "candidate_b", "action"):
        action = str(slots.get(field, ""))
        if action.startswith("play:"):
            slots[f"san_{field}"] = _line_notation(board, (action.removeprefix("play:"),))
    for field in ("path", "moves"):
        tokens = tuple(str(slots.get(field, "")).replace(",", " ").split())
        if tokens:
            display = tokens[:6] if claim.template_key == "search_observation" else tokens
            slots[f"san_{field}"] = _line_notation(board, display)
    if claim.template_key == "observable_board_fact" and slots["predicate"] == "mate_in_one_threat":
        branch = board.copy()
        moves = str(slots["moves"]).split(",")
        for token in moves:
            branch.push_uci(token)
        king = branch.king(branch.turn)
        if branch.is_checkmate() and king is not None:
            slots["king_square"] = chess.square_name(king)
            destination = chess.Move.from_uci(moves[-1]).to_square
            attacker = branch.piece_at(destination)
            if (attacker and destination in branch.checkers()
                    and chess.square_distance(destination, king) == 1):
                slots["adjacent_checker"] = chess.piece_name(attacker.piece_type)
                slots["check_square"] = chess.square_name(destination)
    if (claim.template_key == "observable_board_fact" and slots["predicate"] == "prevents_mate_in_one"
            and contrast is not None):
        mate = _mate_witness(board, str(contrast.slot_values["candidate_b"]))
        defense = board.copy()
        defense.push_uci(str(slots["moves"]))
        if mate is not None and defense.is_legal(mate):
            same_move = defense.san(mate)
            defense.push(mate)
            if defense.is_check():
                reply = min(defense.legal_moves, key=lambda move: (move.to_square != mate.to_square, move.uci()),
                            default=None)
                if reply is not None:
                    slots["same_check"] = same_move
                    slots["evasion"] = defense.san(reply)
    if claim.template_key == "observable_board_fact" and slots["predicate"] in CONCEPT_OF:
        slots.update(_concept_slots(board, slots))
    if (claim.template_key == "verified_board_difference_no_ranking" and slots["mechanism"] == "castling_rights"
            and contrast_fact is not None):
        slots.update(_concept_slots(board, contrast_fact.slot_values))
    if claim.template_key == "branch_move_legality":
        branch = board.copy()
        for token in str(slots["path"]).split():
            branch.push_uci(token)
        probe = chess.Move.from_uci(str(slots["probe"]))
        if branch.is_legal(probe):
            slots["san_probe"] = branch.san(probe)
        piece = branch.piece_at(probe.from_square)
        if (piece == chess.Piece(chess.PAWN, branch.turn)
                and chess.square_file(probe.from_square) == chess.square_file(probe.to_square)
                and abs(chess.square_rank(probe.from_square) - chess.square_rank(probe.to_square)) == 1):
            slots["pawn_push"] = chess.square_name(probe.to_square)
            blocker = branch.piece_at(probe.to_square)
            if blocker is not None:
                slots["blocker"] = chess.piece_name(blocker.piece_type)
    if claim.template_key == "verified_board_difference_no_ranking" and slots["mechanism"] in {
        "prevents_mate_in_one", "mate_in_one_threat",
    }:
        action = str(slots["candidate_b"])
        reply = _mate_witness(board, action)
        if reply is not None:
            branch = board.copy()
            branch.push_uci(action.removeprefix("play:"))
            slots["mate_reply"] = branch.san(reply)
    return slots


def _pawn_recapture(board: chess.Board, played: str, alternative: str) -> dict[str, str] | None:
    first, second = chess.Move.from_uci(played), chess.Move.from_uci(alternative)
    if (first.to_square != second.to_square or board.piece_type_at(first.from_square) != chess.PAWN
            or board.piece_type_at(second.from_square) == chess.PAWN
            or not board.is_capture(first) or not board.is_capture(second)):
        return None
    file = chess.BB_FILES[chess.square_file(first.to_square)]
    pawns = board.pieces_mask(chess.PAWN, board.turn)
    if chess.popcount(pawns & file) != 1 or first.promotion is not None:
        return None
    return {
        "candidate_a": "play:" + played, "candidate_b": "play:" + alternative,
        "front": chess.square_name(first.to_square), "other": chess.square_name(chess.msb(pawns & file)),
    }


def compile_live_claims(request: ClaimRequest) -> tuple[ApprovedClaim, ...]:
    """Reconstruct live support on each call. Invalidated evidence has no authority."""
    root = request.history
    if not request.request_id or not request.evidence_nodes or not verify_position_history(root).passed:
        return ()
    if request.issued_certificate_fingerprint is not None and (
        request.issued_certificate_fingerprint != request.request_id or len(request.evidence_nodes) != 1
    ):
        return ()
    claims: dict[str, ApprovedClaim] = {}
    exact_actions: dict[str, tuple[float, str, RuleConfiguration]] = {}
    observations: list[tuple[RuleConfiguration, str]] = []

    def emit(template, slots, fact_ids, relation_ids=(), connectives=(), quantifier=Quantifier.EXISTS, cert=None):
        cid = identity_digest(request.fingerprint, template, slots, fact_ids, relation_ids, connectives, quantifier, cert)
        claims[cid] = ApprovedClaim(
            claim_id=cid, template_key=template, slot_values=slots, authorized_connectives=connectives,
            authorized_quantifier=quantifier, supporting_fact_ids=fact_ids, supporting_relation_ids=relation_ids,
            certificate_id=cert, dependency_fingerprint=request.fingerprint,
        )

    for evidence_id in request.evidence_nodes:
        try:
            lineage = request.graph.reconstruct(evidence_id)
        except (KeyError, ValueError):
            return ()
        artifacts = tuple(node.artifact for node in lineage)
        artifact = lineage[-1].artifact
        histories = {p.history_id: p for p in artifacts if isinstance(p, PositionHistory)}
        if root.history_id not in histories:
            return ()
        if request.issued_certificate_fingerprint is not None and (
            not isinstance(artifact, ExplanationCertificate)
            or artifact.dependency_fingerprint != request.issued_certificate_fingerprint
        ):
            return ()
        if isinstance(artifact, ExplanationCertificate):
            if artifact.decision_id != request.decision_id:
                return ()
            facts = tuple(p for p in artifacts if isinstance(p, EvidenceFact))
            relations = tuple(p for p in artifacts if isinstance(p, EvidenceRelationship))
            proofs = {p.proof_id: p for p in artifacts if isinstance(p, ProofCertificate)}
            approved = compile_approved_claims(
                artifact, root_history=root, facts=facts, relations=relations, proofs_by_id=proofs,
                branches=tuple(p for p in artifacts if isinstance(p, AnalysisBranch)),
                searches=tuple(p for p in artifacts if isinstance(p, SearchResult)),
            )
            if not approved:
                return ()
            for claim in approved:
                if request.issued_certificate_fingerprint is not None:
                    claims[claim.claim_id] = claim
                else:
                    emit(claim.template_key, claim.slot_values, claim.supporting_fact_ids,
                         claim.supporting_relation_ids, claim.authorized_connectives,
                         claim.authorized_quantifier, claim.certificate_id)
        elif isinstance(artifact, DecisionObservation) and artifact.history_id == root.history_id:
            if artifact.decision_id != request.decision_id:
                return ()
            board = _replay(root)
            actions = enumerate_decision_actions(root, artifact.rule_config)
            observations.append((artifact.rule_config, evidence_id))
            emit("legal_move_count", {"count": board.legal_moves.count()}, (evidence_id,))
            for action in actions:
                if action.kind == "CLAIM_DRAW_NOW":
                    emit("draw_claim_available", {"reason": action.claim_reason.value}, (evidence_id,))
            emit("repetition_count", {"count": root.current_occurrence_count}, (evidence_id,))
            if board.ep_square is not None and board.has_pseudo_legal_en_passant() and not board.has_legal_en_passant():
                emit("en_passant_illegal", {"square": chess.square_name(board.ep_square)}, (evidence_id,))
        elif isinstance(artifact, FeatureDifference) and artifact.legality_matrix:
            paths = {}
            direct = {parent for group in lineage[-1].support_groups for parent in group}
            for node in lineage:
                child = node.artifact
                if node.node_id not in direct or not isinstance(child, PositionHistory):
                    continue
                path = _tail(root, child)
                if path:
                    paths["play:" + path[0]] = path
            if not verify_legality_matrix(root, paths, artifact.legality_matrix).passed:
                return ()
            if request.played_action_id in paths and len(paths) == 2:
                alternative = next(action for action in paths if action != request.played_action_id)
                recapture = _pawn_recapture(_replay(root), paths[request.played_action_id][0], paths[alternative][0])
                if recapture:
                    emit("pawn_recapture_contrast", recapture, (evidence_id,))
                    emit("pawn_recapture_alternative", recapture, (evidence_id,))
            for action, probes in artifact.legality_matrix.items():
                for probe, legal in probes.items():
                    other = artifact.action_b_id if action == artifact.action_a_id else artifact.action_a_id
                    if legal != artifact.legality_matrix[other].get(probe):
                        emit("branch_move_legality", {"path": " ".join(paths[action]), "probe": probe,
                                                     "legal": int(legal)}, (evidence_id,))
        elif isinstance(artifact, EvidenceRelationship):
            facts = tuple(p for p in artifacts if isinstance(p, EvidenceFact))
            if (artifact.verification_state == Status.VERIFIED
                    and artifact.evidence_tag.status == Status.VERIFIED
                    and replayed_rule_link(root, artifact, facts)):
                endpoints = {fact.fact_id: fact for fact in facts}
                first, second = endpoints[artifact.from_fact_id], endpoints[artifact.to_fact_id]
                if any(fact.decision_id != request.decision_id or fact.verification_state != Status.VERIFIED
                       for fact in (first, second)):
                    continue
                emit("verified_rule_relationship",
                     {"relation": artifact.explanatory_relation.value, "first": " ".join(first.moves_uci),
                      "second": " ".join(second.moves_uci), "first_predicate": first.predicate},
                     (first.fact_id, second.fact_id), (artifact.relation_id,))
        elif isinstance(artifact, AdjudicationEvidence):
            position = histories[artifact.history_id]
            path = _tail(root, position)
            if path is None or artifact.root_side != root.current_position.turn:
                return ()
            score = artifact.evaluation
            if score.evidence_tag.source == Source.CHESS_RULES:
                checked = adjudicate_fide_terminal_score(position, artifact.rule_config, root_side=artifact.root_side,
                                                         perspective=score.perspective)
            elif (score.evidence_tag.source == Source.EXACT_TABLEBASE and request.syzygy is not None
                  and request.syzygy.available and request.syzygy.manifest_digest == artifact.tablebase_manifest_digest):
                checked = request.syzygy.adjudicate(position, artifact.rule_config, root_side=artifact.root_side)
            else:
                return ()
            if checked is None or checked.evaluation != score or checked.utility_bounds != artifact.utility_bounds:
                return ()
            low, high = checked.utility_bounds
            if low == high:
                ending = _replay(position).outcome(claim_draw=False)
                emit("exact_outcome", {"path": " ".join(path), "utility": low,
                                       "source": score.evidence_tag.source.value,
                                       "ending": ending.termination.name if ending is not None else ""}, (evidence_id,))
                if len(path) == 1:
                    exact_actions["play:" + path[0]] = (low, evidence_id, artifact.rule_config)
        elif isinstance(artifact, SearchResult) and artifact.root_history_id == root.history_id:
            if artifact.status != "COMPLETE" or not artifact.lines:
                return ()
            line = artifact.lines[0]
            score = line.evaluation
            if (score.eval_type == EvalType.ENGINE_FINITE_EVALUATION and score.cp is not None
                    and score.evidence_tag.source == Source.STOCKFISH_SEARCH
                    and verify_decision_arithmetic(score=score).passed):
                emit("search_observation", {"path": " ".join(line.moves_uci), "cp": score.cp, "depth": line.depth,
                                            "perspective": score.perspective}, (evidence_id,),
                     quantifier=Quantifier.SOME_EXAMINED)

    if request.played_action_id is not None and len(observations) == 1:
        rules, observation = observations[0]
        actions = enumerate_decision_actions(root, rules)
        utilities = {action.action_id: (0.5, observation) for action in actions if action.kind != "PLAY_MOVE"}
        utilities.update({action: (value, node) for action, (value, node, config) in exact_actions.items()
                          if config == rules})
        best_is_exact = set(utilities) == {action.action_id for action in actions} or any(
            value == 1.0 for value, _ in utilities.values()
        )
        if best_is_exact and request.played_action_id in utilities:
            played_utility = utilities[request.played_action_id][0]
            best_utility = max(value for value, _ in utilities.values())
            all_evidence = tuple(sorted({evidence for _, evidence in utilities.values()} | {observation}))
            emit("exact_decision_regret", {"action": request.played_action_id, "regret": best_utility - played_utility,
                                           "played_utility": played_utility, "best_utility": best_utility},
                 all_evidence)
    replay = _replay(root)
    contrasts = {claim.certificate_id: claim for claim in claims.values()
                 if claim.template_key == "verified_board_difference_no_ranking"}
    observed = {claim.certificate_id: claim for claim in claims.values()
                if claim.template_key == "observable_board_fact"}
    return tuple(claim.model_copy(update={"slot_values": _ClaimSlots(
        _coaching_slots(claim, replay, contrasts.get(claim.certificate_id), observed.get(claim.certificate_id)),
    )}) for claim in claims.values())
