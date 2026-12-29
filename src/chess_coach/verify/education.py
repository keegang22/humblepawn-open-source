"""Independent registry predicates for educational contrasts.

The checker uses only fresh standard-chess boards, never producer feature flags
or evaluation rankings. Counts describe the precise registry property, not
the objective desirability of the move.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import chess

from chess_coach.contracts.chess_domain import PositionHistory, identity_digest
from chess_coach.contracts.communication import EvidenceFact, VerificationResult, VerificationViolation
from chess_coach.contracts.epistemic import (
    AttributionStatus, ExplanatoryRelation, MechanismStatus, Quantifier, RankingVerdict,
    Scope, Source, Status,
)
from chess_coach.contracts.reasoning import CounterfactualComparison, ExplanationCertificate
from chess_coach.verify import verify_position_history

BoardMeasure = Callable[[chess.Board, chess.Color], int]
MoveMeasure = Callable[[chess.Board, chess.Move], int]
CENTER = (chess.D4, chess.D5, chess.E4, chess.E5)


def _file(square: int) -> int:
    return chess.square_file(square)


def _rank(square: int, color: chess.Color) -> int:
    rank = chess.square_rank(square)
    return rank if color else 7 - rank


def _pawns(board: chess.Board, color: chess.Color) -> tuple[int, ...]:
    return tuple(board.pieces(chess.PAWN, color))


def _passed(board: chess.Board, color: chess.Color) -> tuple[int, ...]:
    return tuple(p for p in _pawns(board, color) if not any(
        abs(_file(p) - _file(q)) <= 1 and _rank(q, color) > _rank(p, color)
        for q in _pawns(board, not color)
    ))


def _fork_targets(board: chess.Board, square: int, color: chess.Color) -> tuple[int, ...]:
    return tuple(t for t in board.attacks(square) if (
        (piece := board.piece_at(t)) is not None and piece.color != color
        and (piece.piece_type != chess.PAWN or not board.is_attacked_by(not color, t))
    ))


def _forks(board: chess.Board, color: chess.Color) -> int:
    return sum(len(_fork_targets(board, sq, color)) >= 2 for sq in board.piece_map()
               if board.color_at(sq) == color)


def fork_reply_witnesses(board: chess.Board, move: chess.Move) -> tuple[str, ...]:
    """Legal opponent moves that attack two targets and cannot be immediately captured.

    This is a bounded legal/geometric observation, never a material-win claim.
    """
    child = board.copy(stack=True)
    child.push(move)
    if child.is_game_over():
        return ()
    result = []
    for reply in list(child.legal_moves):
        child.push(reply)
        if (len(_fork_targets(child, reply.to_square, not child.turn)) >= 2
                and not any(c.to_square == reply.to_square and child.is_capture(c)
                            for c in child.legal_moves)):
            result.append(reply.uci())
        child.pop()
    return tuple(sorted(result))


def _dangerous_fork_replies(board: chess.Board, move: chess.Move) -> int:
    return len(fork_reply_witnesses(board, move))


def _pins(board: chess.Board, color: chess.Color) -> int:
    return sum(board.is_pinned(not color, sq) for sq, piece in board.piece_map().items()
               if piece.color != color and piece.piece_type != chess.KING)


def _skewers(board: chess.Board, color: chess.Color) -> int:
    ranks = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5,
             chess.QUEEN: 9, chess.KING: 100}
    count = 0
    for actor, piece in board.piece_map().items():
        if piece.color != color or piece.piece_type not in (chess.BISHOP, chess.ROOK, chess.QUEEN):
            continue
        for front in board.attacks(actor):
            target = board.piece_at(front)
            if target is None or target.color == color or target.piece_type not in (
                    chess.KING, chess.QUEEN, chess.ROOK):
                continue
            dx = _file(front) - _file(actor)
            dy = chess.square_rank(front) - chess.square_rank(actor)
            dx, dy = (dx > 0) - (dx < 0), (dy > 0) - (dy < 0)
            x, y = _file(front) + dx, chess.square_rank(front) + dy
            while 0 <= x < 8 and 0 <= y < 8:
                rear = board.piece_at(chess.square(x, y))
                if rear is not None:
                    count += int(rear.color != color and ranks[rear.piece_type] <= ranks[target.piece_type])
                    break
                x, y = x + dx, y + dy
    return count


def _discovery(board: chess.Board, move: chess.Move) -> int:
    child = board.copy(stack=True)
    child.push(move)
    count = 0
    for sq, piece in board.piece_map().items():
        if (sq == move.from_square or piece.color != board.turn
                or piece.piece_type not in (chess.BISHOP, chess.ROOK, chess.QUEEN)
                or child.piece_at(sq) != piece):
            continue
        for target in child.attacks(sq) - board.attacks(sq):
            occupant = child.piece_at(target)
            if (occupant and occupant.color != piece.color and occupant.piece_type != chess.PAWN
                    and move.from_square in chess.SquareSet(chess.between(sq, target))):
                count += 1
    return count


def _recapturable(board: chess.Board, move: chess.Move) -> int:
    if not board.is_capture(move):
        return 0
    child = board.copy(stack=True)
    child.push(move)
    return int(any(m.to_square == move.to_square and child.is_capture(m) for m in child.legal_moves))


def _mate_after(board: chess.Board, move: chess.Move) -> int:
    child = board.copy(stack=True)
    child.push(move)
    return int(child.is_checkmate())


def _mate_reply(board: chess.Board, move: chess.Move) -> int:
    child = board.copy(stack=True)
    child.push(move)
    if child.is_game_over():
        return 0
    return sum(_mate_after(child, reply) for reply in child.legal_moves)


def _bishop_pair(board: chess.Board, color: chess.Color) -> int:
    def pair(side):
        return len({(_file(sq) + chess.square_rank(sq)) % 2 for sq in board.pieces(chess.BISHOP, side)}) == 2
    return int(pair(color) and not pair(not color))


def _open_files(board: chess.Board, color: chess.Color) -> int:
    return 8 - len({_file(p) for p in board.pieces(chess.PAWN, True) | board.pieces(chess.PAWN, False)})


def _semi_open(board: chess.Board, color: chess.Color) -> int:
    return len({_file(p) for p in _pawns(board, not color)} - {_file(p) for p in _pawns(board, color)})


def _mobility(board: chess.Board, color: chess.Color) -> int:
    if board.turn != color:
        raise ValueError("Mobility requires the actual side to move")
    return sum(board.piece_type_at(m.from_square) != chess.KING for m in board.legal_moves)


def _outposts(board: chess.Board, color: chess.Color) -> int:
    return sum(bool(set(board.attackers(color, sq)) & set(_pawns(board, color)))
               and not any(abs(_file(p) - _file(sq)) == 1 and _rank(p, color) > _rank(sq, color)
                           for p in _pawns(board, not color))
               for sq in chess.SQUARES if _rank(sq, color) in (3, 4, 5))


def _flexibility(board: chess.Board, color: chess.Color) -> int:
    home = 1 if color else 6
    step = 1 if color else -1
    return sum(board.piece_at(chess.square(f, home)) == chess.Piece(chess.PAWN, color)
               and board.piece_at(chess.square(f, home + step)) is None for f in (2, 5))


def _isolated(board: chess.Board, color: chess.Color) -> int:
    pawns = _pawns(board, color)
    return sum(not any(abs(_file(p) - _file(q)) == 1 for q in pawns) for p in pawns)


def _doubled(board: chess.Board, color: chess.Color) -> int:
    files = [_file(p) for p in _pawns(board, color)]
    return sum(files.count(f) >= 2 for f in files)


def _connected(board: chess.Board, color: chess.Color) -> int:
    pawns = _pawns(board, color)
    return sum(any(abs(_file(p) - _file(q)) == 1 and abs(_rank(p, color) - _rank(q, color)) <= 1
                   for q in pawns) for p in pawns)


def _islands(board: chess.Board, color: chess.Color) -> int:
    files = {_file(p) for p in _pawns(board, color)}
    return sum(f - 1 not in files for f in files)


def _backward(board: chess.Board, color: chess.Color) -> int:
    pawns = _pawns(board, color)
    return sum(not any(abs(_file(q) - _file(p)) == 1 and _rank(q, color) <= _rank(p, color)
                       for q in pawns)
               and bool(set(board.attackers(not color, p + (8 if color else -8))) &
                        set(_pawns(board, not color))) for p in pawns)


def _shelter(board: chess.Board, color: chess.Color) -> int:
    king = board.king(color)
    return sum(abs(_file(p) - _file(king)) <= 1 and _rank(p, color) - _rank(king, color) in (1, 2)
               for p in _pawns(board, color))


def _escapes(board: chess.Board, color: chess.Color) -> int:
    return sum(board.color_at(sq) != color and not board.is_attacked_by(not color, sq)
               for sq in board.attacks(board.king(color)))


def _near_king(board: chess.Board, color: chess.Color) -> int:
    return sum(abs(f - _file(board.king(color))) <= 1
               and all(_file(p) != f for p in _pawns(board, color)) for f in range(8))


def _queenless(board: chess.Board) -> None:
    if board.queens:
        raise ValueError("Endgame predicate requires queenless position")


def _king_activity(board: chess.Board, color: chess.Color) -> int:
    _queenless(board)
    return 3 - min(chess.square_distance(board.king(color), c) for c in CENTER)


def _opposition(board: chess.Board, color: chess.Color) -> int:
    _queenless(board)
    a, b = board.king(color), board.king(not color)
    return int(board.turn != color and abs(_file(a) - _file(b)) + abs(
        chess.square_rank(a) - chess.square_rank(b)) == 2 and
        (_file(a) == _file(b) or chess.square_rank(a) == chess.square_rank(b))
        and not board.occupied & chess.BB_SQUARES[(a + b) // 2])


def _rook_behind(board: chess.Board, color: chess.Color) -> int:
    return sum(_file(r) == _file(p) and _rank(r, side) < _rank(p, side)
               for r in board.pieces(chess.ROOK, color) for side in (True, False)
               for p in _passed(board, side))


@dataclass(frozen=True)
class Predicate:
    family: str
    description: str
    measure: MoveMeasure
    engine_required: bool = False


def _after(measure: BoardMeasure, *, opponent: bool = False) -> MoveMeasure:
    def count(board, move):
        child = board.copy(stack=True)
        child.push(move)
        return measure(child, child.turn if opponent else board.turn)
    return count


# Only exact operational registry properties; no assessment of strategic value.
PREDICATES = {
    "mating_threat": Predicate("Tactics", "immediate mating replies available to the opponent", _mate_reply),
    "double_attack": Predicate("Tactics", "opponent replies creating a double attack without immediate legal capture of the attacking piece", _dangerous_fork_replies, True),
    "absolute_pin": Predicate("Tactics", "opposing pieces absolutely pinned to their king", _after(_pins)),
    "checking_move": Predicate("Tactics", "whether the move gives check (1 = yes, 0 = no)", lambda b, m: int(b.gives_check(m))),
    "discovered_attack": Predicate("Tactics", "new sliding attacks uncovered onto opposing non-pawn pieces", _discovery),
    "defended_target_capture": Predicate("Tactics", "whether the capture admits an immediate legal recapture on its destination (1 = yes, 0 = no)", _recapturable),
    "skewer": Predicate("Tactics", "geometric skewer alignments by the mover", _after(_skewers)),
    "promotion_threat": Predicate("Tactics", "whether the move legally promotes (1 = yes, 0 = no)", lambda b, m: int(m.promotion is not None)),
    "central_control": Predicate("Positional Play", "central squares geometrically controlled by the mover", _after(lambda b, c: sum(bool(b.attackers(c, s)) for s in CENTER))),
    "bishop_pair": Predicate("Positional Play", "whether the mover has an exclusive bishop pair (1 = yes, 0 = no)", _after(_bishop_pair)),
    "open_file": Predicate("Positional Play", "files containing no pawns", _after(_open_files)),
    "semi_open_file": Predicate("Positional Play", "files with enemy pawns but no friendly pawn", _after(_semi_open)),
    "effective_mobility": Predicate("Positional Play", "legal non-king moves available to the opponent", _after(_mobility, opponent=True)),
    "outpost_square": Predicate("Positional Play", "mover's pawn-defended squares satisfying the registry adjacent-file pawn test", _after(_outposts)),
    "piece_development": Predicate("Positional Play", "mover's minor pieces off their home rank", _after(lambda b, c: sum(_rank(s, c) != 0 for p in (chess.KNIGHT, chess.BISHOP) for s in b.pieces(p, c)))),
    "square_occupation_flexibility": Predicate("Positional Play", "unoccupied c- and f-pawn advance squares with the mover's pawn still on its home square", _after(_flexibility)),
    "isolated_pawn": Predicate("Pawn Structure", "isolated pawns of the mover", _after(_isolated)),
    "doubled_pawns": Predicate("Pawn Structure", "mover's pawns sharing a file with another friendly pawn", _after(_doubled)),
    "passed_pawn": Predicate("Pawn Structure", "passed pawns of the mover", _after(lambda b, c: len(_passed(b, c)))),
    "connected_pawns": Predicate("Pawn Structure", "connected pawns of the mover", _after(_connected)),
    "pawn_islands": Predicate("Pawn Structure", "pawn islands belonging to the mover", _after(_islands)),
    "backward_pawn": Predicate("Pawn Structure", "backward pawns of the mover under the adjacent-file and enemy-pawn stop-square test", _after(_backward)),
    "castling_rights": Predicate("King Safety", "mover's remaining castling rights", _after(lambda b, c: int(b.has_kingside_castling_rights(c)) + int(b.has_queenside_castling_rights(c)))),
    "king_pawn_shelter": Predicate("King Safety", "friendly shelter pawns one or two ranks ahead of the mover's king", _after(_shelter)),
    "king_escape_squares": Predicate("King Safety", "adjacent squares not friendly-occupied or geometrically attacked by the enemy", _after(_escapes)),
    "open_lines_near_king": Predicate("King Safety", "files on or beside the mover's king containing no friendly pawn", _after(_near_king)),
    "king_activity": Predicate("Endgames", "mover's king centrality (3 minus its nearest Chebyshev distance to the four central squares)", _after(_king_activity)),
    "king_opposition": Predicate("Endgames", "whether the mover holds direct opposition across an empty square (1 = yes, 0 = no)", _after(_opposition)),
    "rook_behind_passed_pawn": Predicate("Endgames", "mover's rook/passed-pawn alignments with the rook behind the pawn", _after(_rook_behind)),
}


def replay_contrast(history: PositionHistory, moves: tuple[str, str], concept_id: str,
                    comparison: CounterfactualComparison | None = None) -> tuple[int, int]:
    """Verify root identity and legal candidates, then evaluate on a fresh board."""
    if not verify_position_history(history).passed:
        raise ValueError("Invalid exercise history")
    if comparison is not None and (
            comparison.root_history_id != history.history_id
            or comparison.root_position_id != history.current_position.position_id
            or (comparison.candidate_a_id, comparison.candidate_b_id) != tuple("play:" + m for m in moves)):
        raise ValueError("Exercise comparison does not match replay")
    board = chess.Board(history.starting_fen)
    for uci in history.moves_uci:
        board.push_uci(uci)
    actions = tuple(chess.Move.from_uci(m) for m in moves)
    if board.is_game_over() or len(set(actions)) != 2 or any(m not in board.legal_moves for m in actions):
        raise ValueError("Exercise requires two distinct legal candidates in a nonterminal position")
    predicate = PREDICATES[concept_id]
    return tuple(predicate.measure(board, m) for m in actions)


def verify_education_certificate(history: PositionHistory, certificate: ExplanationCertificate,
                                 facts: tuple[EvidenceFact, ...]) -> VerificationResult:
    """Check the education-only numeric observation certificate.

    Its proof obligation is deliberately limited to two exact board-property
    counts. It never authorizes a causal, best-move, or engine-ranking claim.
    """
    concept_id = certificate.target_predicate
    from chess_coach.config import load_settings
    violations = []
    strength = certificate.permitted_claim_strength
    try:
        if (concept_id not in load_settings().concepts_registry.active_concept_ids()
                or certificate.proposed_mechanism != "education:" + concept_id
                or certificate.history_id != history.history_id
                or certificate.root_position_id != history.current_position.position_id
                or certificate.comparison_scope != Scope.SPECIFIC_ACTION
                or not certificate.candidate_A.startswith("play:") or not certificate.candidate_B.startswith("play:")
                or strength.ranking_verdict != RankingVerdict.UNAVAILABLE
                or strength.mechanism_status != MechanismStatus.VERIFIED_BOARD_DIFFERENCE
                or strength.attribution_status != AttributionStatus.ILLUSTRATIVE_DIFFERENCE
                or certificate.supporting_variation_ids or certificate.opponent_response_ids
                or certificate.alternative_defense_ids or certificate.counterexample_searches
                or certificate.counterexamples_found or certificate.compensation_evidence
                or certificate.proof_ids or certificate.engine_search_ids):
            raise ValueError("Education certificate exceeds its exact board-property scope")
        pair = (certificate.candidate_A[5:], certificate.candidate_B[5:])
        scores = replay_contrast(history, pair, concept_id)
        ids = {fact.fact_id for fact in facts}
        if (scores[0] == scores[1] or len(facts) != 2 or len(ids) != 2
                or set(certificate.supporting_fact_ids) != ids
                or set(certificate.distinguishing_fact_ids) != ids):
            raise ValueError("Education certificate lacks distinct replayed observations")
        expected = {move: score for move, score in zip(pair, scores, strict=True)}
        for fact in facts:
            tag = fact.evidence_tag
            if (len(fact.moves_uci) != 1 or fact.moves_uci[0] not in expected
                    or fact.numeric_value != expected.pop(fact.moves_uci[0])
                    or fact.predicate != certificate.proposed_mechanism
                    or fact.position_id != certificate.root_position_id or fact.history_id != history.history_id
                    or fact.decision_id != certificate.decision_id or fact.ply != history.ply_index
                    or fact.analysis_config_hash != certificate.dependency_fingerprint
                    or fact.branch_id != "play:" + fact.moves_uci[0]
                    or fact.perspective != "DECISION_MAKER" or fact.squares or fact.pieces
                    or fact.unit != "registry_property_count" or fact.uncertainty_note is not None
                    or fact.verification_state != Status.VERIFIED
                    or tag.source != Source.CHESS_RULES or tag.status != Status.VERIFIED
                    or tag.scope != Scope.SPECIFIC_ACTION or tag.quantifier != Quantifier.EXISTS
                    or tag.relation != ExplanatoryRelation.DIRECT_BOARD_CHANGE
                    or tag.conditions or len(fact.supporting_artifact_ids) != 1):
                raise ValueError("Education fact differs from independent replay or exceeds its scope")
        if expected:
            raise ValueError("Education facts omit a candidate")
    except (ValueError, KeyError) as exc:
        violations.append(VerificationViolation(code="FORBIDDEN_CONVERSION", severity="ERROR",
                                                detail=str(exc), offending_id=certificate.certificate_id))
    return VerificationResult(
        verification_id=identity_digest("education_verify", certificate.certificate_id,
                                        [v.model_dump(mode="json") for v in violations]),
        target_artifact_id=certificate.certificate_id, passed=not violations,
        violations=tuple(violations), checked_procedures=("fresh_history_replay", "exact_registry_predicate",
                                                        "education_scope_check"),
        repaired=False, abstained_sections=() if not violations else ("education",),
    )
