"""10. Deterministic tactical detectors and 9-predicate attack/defense/material engine.

Architectural boundary (strictly ranking-blind):
- NEVER imports evaluation scores, regret bounds, move grades, ranking outputs, or LLMs.
- Uses Static Exchange Evaluation (SEE) strictly as an investigative heuristic, NEVER as proof.
- NEVER declares pieces hanging from raw attacker/defender counts alone.
- Emits TacticalEvidence ONLY for concepts marked ACTIVE in configs/concepts_registry.yaml.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import IntEnum

import chess

from chess_coach.config import load_settings
from chess_coach.contracts.chess_domain import PositionHistory, identity_digest
from chess_coach.contracts.epistemic import (
    EvidenceTag,
    ExplanatoryRelation,
    Quantifier,
    Scope,
    Source,
    Status,
)
from chess_coach.contracts.reasoning import TacticalEvidence
from chess_coach.state import PIECE_MATERIAL_VALUES, board_from_history
from chess_coach.tactics.contrast import _passed_pawns


class AttackPredicateLevel(IntEnum):
    """Nine strictly separated attack, defense, and material predicates (Section 8A)."""

    GEOMETRIC_ATTACK = 1
    LEGAL_CAPTURE = 2
    GEOMETRIC_DEFENSE = 3
    LEGAL_RECAPTURE = 4
    TACTICALLY_SOUND_CAPTURE = 5
    TACTICALLY_EFFECTIVE_DEFENSE = 6
    IMMEDIATE_MATERIAL_CHANGE = 7
    PERSISTENT_MATERIAL_ADVANTAGE = 8
    COMPENSATED_MATERIAL_CONCESSION = 9


@dataclass(frozen=True)
class SquareTacticalRelations:
    """Strictly separated attack/defense predicates for a single target square."""

    target_square: str
    attacker_side: str
    geometric_attackers: tuple[str, ...]
    legal_capture_moves: tuple[str, ...]
    geometric_defenders: tuple[str, ...]
    legal_recapture_map: dict[str, tuple[str, ...]]
    pinned_geometric_attackers: tuple[str, ...]
    pinned_geometric_defenders: tuple[str, ...]
    see_heuristic_by_capture: dict[str, int]


@dataclass(frozen=True)
class TacticalBoardFact:
    """Deterministic ranking-blind tactical observation derived strictly from board rules."""

    fact_kind: str
    predicate_level: AttackPredicateLevel
    actor_square: str | None
    target_squares: tuple[str, ...]
    moves_uci: tuple[str, ...]
    numeric_value: int | None = None
    note: str = ""


def _piece_value(piece_type: chess.PieceType) -> int:
    return PIECE_MATERIAL_VALUES[piece_type]


def geometric_attackers(
    board: chess.Board, color: chess.Color, square: chess.Square
) -> tuple[str, ...]:
    """Predicate 1: Pseudo-legal ray/leap attackers ignoring pins."""
    return tuple(sorted(chess.square_name(sq) for sq in board.attackers(color, square)))


def legal_captures_on(board: chess.Board, square: chess.Square) -> tuple[str, ...]:
    """Predicate 2: Actual legal captures landing on square (for side to move)."""
    return tuple(
        sorted(
            move.uci()
            for move in board.legal_moves
            if move.to_square == square and board.is_capture(move)
        )
    )


def geometric_defenders(
    board: chess.Board, defender_color: chess.Color, square: chess.Square
) -> tuple[str, ...]:
    """Predicate 3: Friendly pieces covering square geometrically, ignoring pins/overloading."""
    return tuple(sorted(chess.square_name(sq) for sq in board.attackers(defender_color, square)))


def legal_recaptures_after(board: chess.Board, capture_move: chess.Move) -> tuple[str, ...]:
    """Predicate 4: Legal recaptures by the opponent on the capture destination square."""
    if not board.is_legal(capture_move):
        return ()
    target = capture_move.to_square
    next_board = board.copy(stack=False)
    next_board.push(capture_move)
    return tuple(
        sorted(
            reply.uci()
            for reply in next_board.legal_moves
            if reply.to_square == target and next_board.is_capture(reply)
        )
    )


def _promotion_gain(move: chess.Move) -> int:
    return _piece_value(move.promotion) - _piece_value(chess.PAWN) if move.promotion else 0


def static_exchange_evaluation(board: chess.Board, move: chess.Move) -> int:
    """Investigative SEE heuristic only (positive favors moving side, in pawn units).

    NEVER treat this return value as tactical proof of soundness or hanging pieces.
    """
    if not board.is_legal(move) or not board.is_capture(move):
        return 0
    sim = board.copy(stack=False)
    target_sq = move.to_square

    if sim.is_en_passant(move):
        captured_value = _piece_value(chess.PAWN)
    else:
        captured = sim.piece_at(target_sq)
        captured_value = _piece_value(captured.piece_type) if captured else 0

    gains: list[int] = [captured_value + _promotion_gain(move)]
    mover = sim.piece_at(move.from_square)
    occupant_value = (
        _piece_value(move.promotion)
        if move.promotion
        else (_piece_value(mover.piece_type) if mover else 0)
    )
    sim.push(move)

    while True:
        candidates: list[tuple[int, chess.Move]] = []
        for reply in sim.legal_moves:
            if reply.to_square == target_sq and sim.is_capture(reply):
                p = sim.piece_at(reply.from_square)
                if p is not None:
                    val = _piece_value(p.piece_type) if p.piece_type != chess.KING else 100
                    candidates.append((val, reply))
        if not candidates:
            break
        candidates.sort(key=lambda item: (item[0], item[1].uci()))
        _, best_recap = candidates[0]
        gains.append(occupant_value + _promotion_gain(best_recap) - gains[-1])
        mover = sim.piece_at(best_recap.from_square)
        occupant_value = (
            _piece_value(best_recap.promotion)
            if best_recap.promotion
            else (_piece_value(mover.piece_type) if mover else 0)
        )
        sim.push(best_recap)

    # Each side may decline to recapture, so the reply is played only when it lowers this gain.
    for idx in range(len(gains) - 2, -1, -1):
        gains[idx] = min(gains[idx], -gains[idx + 1])

    return gains[0]


def immediate_material_change(board: chess.Board, move: chess.Move) -> int:
    """Predicate 7: 1-ply material delta from the moving side's perspective (pawn units)."""
    if not board.is_legal(move):
        return 0
    delta = 0
    if board.is_capture(move):
        if board.is_en_passant(move):
            delta += _piece_value(chess.PAWN)
        else:
            captured = board.piece_at(move.to_square)
            if captured is not None:
                delta += _piece_value(captured.piece_type)
    if move.promotion is not None:
        delta += _piece_value(move.promotion) - _piece_value(chess.PAWN)
    return delta


def material_balance(board: chess.Board, perspective_color: chess.Color) -> int:
    """Total material balance in pawn units from `perspective_color`'s perspective."""
    own = sum(
        _piece_value(pt) * len(board.pieces(pt, perspective_color))
        for pt in (chess.PAWN, chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN)
    )
    opp = sum(
        _piece_value(pt) * len(board.pieces(pt, not perspective_color))
        for pt in (chess.PAWN, chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN)
    )
    return own - opp


def persistent_material_delta_on_branch(
    starting_fen: str,
    prefix_moves_uci: Sequence[str],
    branch_moves_uci: Sequence[str],
    perspective_color: chess.Color,
) -> int:
    """Predicate 8: Material balance change surviving to the end of a legal branch."""
    board = chess.Board(starting_fen)
    for uci in prefix_moves_uci:
        board.push(chess.Move.from_uci(uci))

    start_mat = material_balance(board, perspective_color)
    for uci in branch_moves_uci:
        move = chess.Move.from_uci(uci)
        if not board.is_legal(move):
            raise ValueError(f"illegal move {uci!r} in branch")
        board.push(move)
    return material_balance(board, perspective_color) - start_mat


@dataclass(frozen=True)
class SettledLine:
    """Material after a replayed line, read only where no capture or mate is pending."""

    moves_uci: tuple[str, ...]
    material_delta: int
    material_balance: int
    checkmated: chess.Color | None = None


# A material change this far down a line is no longer a consequence of its first move.
TACTICAL_HORIZON_PLIES = 8


def _has_pending_tactic(board: chess.Board) -> bool:
    """The side to move is in check, can promote or mate, or has a capture that looks profitable.

    SEE is triage here. It can only hold a position back from being read, never prove a gain.
    """
    if board.is_check():
        return True
    for move in board.legal_moves:
        if move.promotion or (board.is_capture(move) and static_exchange_evaluation(board, move) > 0):
            return True
    return bool(find_mate_in_one_moves(board))


def settle_line(
    history: PositionHistory, line_uci: Sequence[str], perspective_color: chess.Color,
) -> SettledLine | None:
    """Predicate 8 input: replay a line and read material at its last quiet point.

    A point counts as quiet when neither side has anything pending on two plies in a row, after
    at least one opponent reply. Returns None when the line never settles or ends in a draw.
    """
    board = board_from_history(history)
    start = material_balance(board, perspective_color)
    settled: SettledLine | None = None
    quiet_before = False
    for ply, uci in enumerate(line_uci, 1):
        move = chess.Move.from_uci(uci)
        if not board.is_legal(move):
            raise ValueError(f"illegal move {uci!r} in branch")
        board.push(move)
        if ply > TACTICAL_HORIZON_PLIES:
            continue
        balance = material_balance(board, perspective_color)
        quiet = not board.is_game_over() and not _has_pending_tactic(board)
        if quiet and quiet_before and ply >= 3:
            settled = SettledLine(tuple(line_uci[:ply]), balance - start, balance)
        quiet_before = quiet
    if board.is_checkmate():
        balance = material_balance(board, perspective_color)
        return SettledLine(tuple(line_uci), balance - start, balance, checkmated=board.turn)
    return None if board.is_game_over() else settled


def evaluate_tactically_sound_capture(
    history: PositionHistory,
    capture_uci: str,
    validated_continuation_uci: Sequence[str],
    *,
    min_persistent_gain: int = 1,
) -> TacticalBoardFact:
    """Predicate 5: Validate capture soundness via a replayed legal continuation, NOT SEE alone."""
    board = board_from_history(history)
    moving_color = board.turn
    move = chess.Move.from_uci(capture_uci)
    if not board.is_legal(move) or not board.is_capture(move):
        raise ValueError(f"{capture_uci!r} is not a legal capture in current position")
    if not validated_continuation_uci or validated_continuation_uci[0] != capture_uci:
        raise ValueError("validated_continuation_uci must begin with capture_uci")
    outcome = settle_line(history, validated_continuation_uci, moving_color)
    if outcome is None:
        kind, note = "UNRESOLVED_CAPTURE", "the examined line never settles"
    elif outcome.checkmated is not None:
        won = outcome.checkmated != moving_color
        kind = "TACTICALLY_SOUND_CAPTURE" if won else "UNSOUND_OR_TEMPORARY_CAPTURE"
        note = "the examined line ends in checkmate " + ("for" if won else "against") + " the capturing side"
    else:
        sound = outcome.material_delta >= min_persistent_gain
        kind = "TACTICALLY_SOUND_CAPTURE" if sound else "UNSOUND_OR_TEMPORARY_CAPTURE"
        note = f"persistent_material_delta={outcome.material_delta} over the examined line"
    return TacticalBoardFact(
        fact_kind=kind,
        predicate_level=AttackPredicateLevel.TACTICALLY_SOUND_CAPTURE,
        actor_square=chess.square_name(move.from_square),
        target_squares=(chess.square_name(move.to_square),),
        moves_uci=outcome.moves_uci if outcome is not None else tuple(validated_continuation_uci),
        numeric_value=outcome.material_delta if outcome is not None else None,
        note=note,
    )


def opponent_threats(board: chess.Board) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Mates and captures the opponent would have if the side to move passed.

    The captures are candidates only. A line must show that one really wins material.
    """
    if board.is_check() or board.is_game_over():
        return (), ()
    passed = board.copy(stack=False)
    passed.push(chess.Move.null())
    captures = tuple(sorted(move.uci() for move in passed.legal_moves if passed.is_capture(move)))
    return tuple(find_mate_in_one_moves(passed)), captures


def evaluate_tactically_effective_defense(
    history: PositionHistory,
    defense_uci: str,
    reply_lines_uci: Sequence[Sequence[str]],
    *,
    threatened_reply_uci: str | None = None,
) -> TacticalBoardFact:
    """Predicate 6: A defense holds when no examined opponent reply mates or wins material anywhere.

    Each line starts with the opponent's reply to the defense. A threatened capture that is still
    legal must be one of the examined replies, otherwise the defense stays unresolved.
    """
    board = board_from_history(history)
    defending_color = board.turn
    mv = chess.Move.from_uci(defense_uci)
    if not board.is_legal(mv):
        raise ValueError(f"{defense_uci!r} is not legal")
    if not reply_lines_uci or not all(reply_lines_uci):
        raise ValueError("a defense needs at least one examined opponent reply")

    def fact(
        kind: str, moves: tuple[str, ...], value: int | None, note: str,
    ) -> TacticalBoardFact:
        return TacticalBoardFact(
            fact_kind=kind,
            predicate_level=AttackPredicateLevel.TACTICALLY_EFFECTIVE_DEFENSE,
            actor_square=chess.square_name(mv.from_square),
            target_squares=(chess.square_name(mv.to_square),),
            moves_uci=moves,
            numeric_value=value,
            note=note,
        )

    after = board.copy(stack=False)
    after.push(mv)
    mates = find_mate_in_one_moves(after)
    if mates:
        return fact("INEFFECTIVE_DEFENSE", (defense_uci, mates[0]), None,
                    f"allows opponent mate-in-1: {mates[0]}")
    outcomes = [settle_line(history, (defense_uci, *line), defending_color) for line in reply_lines_uci]
    worst: int | None = None
    for outcome in outcomes:
        if outcome is None:
            continue
        if outcome.checkmated is not None:
            if outcome.checkmated == defending_color:
                return fact("INEFFECTIVE_DEFENSE", outcome.moves_uci, None, "an examined reply leads to checkmate")
            continue
        if outcome.material_delta < 0:
            return fact("INEFFECTIVE_DEFENSE", outcome.moves_uci, outcome.material_delta,
                        f"an examined reply wins material: persistent_material_delta={outcome.material_delta}")
        worst = outcome.material_delta if worst is None else min(worst, outcome.material_delta)
    examined = {line[0] for line in reply_lines_uci}
    # Once the target has moved away, the same move is no longer a capture and the threat is gone.
    threat = chess.Move.from_uci(threatened_reply_uci) if threatened_reply_uci is not None else None
    unanswered = (
        threat is not None and threatened_reply_uci not in examined
        and after.is_legal(threat) and after.is_capture(threat)
    )
    if unanswered or any(outcome is None for outcome in outcomes):
        return fact("UNRESOLVED_DEFENSE", (defense_uci,), None, "an opponent reply is still unsettled")
    return fact("TACTICALLY_EFFECTIVE_DEFENSE", (defense_uci,), worst,
                f"holds against examined replies: {', '.join(sorted(examined))}")


def _verified_compensation(
    history: PositionHistory, outcome: SettledLine, color: chess.Color,
) -> tuple[str, ...]:
    """Name only compensation that replaying the line shows on the board."""
    if outcome.checkmated is not None:
        return ("mating_attack",) if outcome.checkmated != color else ()
    root = board_from_history(history)
    board = root.copy(stack=False)
    castled = False
    for uci in outcome.moves_uci:
        move = chess.Move.from_uci(uci)
        castled |= board.turn != color and board.is_castling(move)
        board.push(move)
    signals = []
    gained = {side: len(_passed_pawns(board, side)) - len(_passed_pawns(root, side)) for side in chess.COLORS}
    if gained[color] > 0 and gained[not color] <= 0:
        signals.append("passed_pawn")
    if (root.has_castling_rights(not color) and not board.has_castling_rights(not color) and not castled
            and (board.has_castling_rights(color) or not root.has_castling_rights(color))):
        signals.append("opponent_king_cannot_castle")
    return tuple(signals)


def evaluate_compensated_material_concession(
    history: PositionHistory,
    branch_moves_uci: Sequence[str],
    perspective_color: chess.Color,
) -> TacticalBoardFact:
    """Predicate 9: A material deficit with compensation that replaying the line confirms.

    This names what was obtained. Whether it is enough is an objective question for the caller.
    """
    outcome = settle_line(history, branch_moves_uci, perspective_color)
    signals: tuple[str, ...] = ()
    if outcome is None:
        kind, note = "UNRESOLVED_CONCESSION", "the examined line never settles"
    else:
        deficit = outcome.material_delta < 0 and outcome.material_balance < 0
        signals = _verified_compensation(history, outcome, perspective_color) if deficit else ()
        kind = "COMPENSATED_MATERIAL_CONCESSION" if signals else "UNCOMPENSATED_OR_NON_CONCESSION"
        note = f"delta={outcome.material_delta}; compensation={', '.join(signals) or 'none verified'}"
    return TacticalBoardFact(
        fact_kind=kind,
        predicate_level=AttackPredicateLevel.COMPENSATED_MATERIAL_CONCESSION,
        actor_square=None,
        target_squares=(),
        moves_uci=outcome.moves_uci if outcome is not None else tuple(branch_moves_uci),
        numeric_value=outcome.material_delta if outcome is not None else None,
        note=note,
    )


def evaluate_persistent_material_advantage(
    history: PositionHistory, branch_moves_uci: Sequence[str], perspective_color: chess.Color,
) -> TacticalBoardFact:
    """Predicate 8: A material lead gained in the line and still there once it settles."""
    outcome = settle_line(history, branch_moves_uci, perspective_color)
    ahead = (outcome is not None and outcome.checkmated is None
             and outcome.material_delta > 0 and outcome.material_balance > 0)
    return TacticalBoardFact(
        fact_kind="PERSISTENT_MATERIAL_ADVANTAGE" if ahead else "NO_PERSISTENT_MATERIAL_ADVANTAGE",
        predicate_level=AttackPredicateLevel.PERSISTENT_MATERIAL_ADVANTAGE,
        actor_square=None,
        target_squares=(),
        moves_uci=outcome.moves_uci if outcome is not None else tuple(branch_moves_uci),
        numeric_value=outcome.material_delta if outcome is not None else None,
        note=(f"delta={outcome.material_delta}; balance={outcome.material_balance}" if outcome is not None
              else "the examined line never settles"),
    )


def analyze_square_relations(
    board: chess.Board,
    target_square: chess.Square,
    attacker_color: chess.Color,
) -> SquareTacticalRelations:
    """Evaluate predicates 1-4 plus SEE heuristic on a target square."""
    defender_color = not attacker_color
    geo_atk = geometric_attackers(board, attacker_color, target_square)
    geo_def = geometric_defenders(board, defender_color, target_square)

    legal_caps: tuple[str, ...] = ()
    recap_map: dict[str, tuple[str, ...]] = {}
    see_map: dict[str, int] = {}
    if board.turn == attacker_color:
        legal_caps = legal_captures_on(board, target_square)
        for uci in legal_caps:
            mv = chess.Move.from_uci(uci)
            recap_map[uci] = legal_recaptures_after(board, mv)
            see_map[uci] = static_exchange_evaluation(board, mv)

    pinned_atk = tuple(
        sq_name
        for sq_name in geo_atk
        if board.is_pinned(attacker_color, chess.parse_square(sq_name))
    )
    pinned_def = tuple(
        sq_name
        for sq_name in geo_def
        if board.is_pinned(defender_color, chess.parse_square(sq_name))
    )
    return SquareTacticalRelations(
        target_square=chess.square_name(target_square),
        attacker_side="WHITE" if attacker_color == chess.WHITE else "BLACK",
        geometric_attackers=geo_atk,
        legal_capture_moves=legal_caps,
        geometric_defenders=geo_def,
        legal_recapture_map=recap_map,
        pinned_geometric_attackers=pinned_atk,
        pinned_geometric_defenders=pinned_def,
        see_heuristic_by_capture=see_map,
    )


def find_mate_in_one_moves(board: chess.Board) -> tuple[str, ...]:
    """Return all legal moves delivering immediate checkmate on the current board."""
    mates: list[str] = []
    for move in sorted(board.legal_moves, key=lambda m: m.uci()):
        board.push(move)
        try:
            if board.is_checkmate():
                mates.append(move.uci())
        finally:
            board.pop()
    return tuple(mates)


def find_moves_preventing_opponent_mate_in_one(board: chess.Board) -> tuple[str, ...]:
    """Exhaustively find all legal moves after which the opponent has zero mate-in-1 moves."""
    safe_moves: list[str] = []
    for move in sorted(board.legal_moves, key=lambda m: m.uci()):
        board.push(move)
        try:
            if not find_mate_in_one_moves(board):
                safe_moves.append(move.uci())
        finally:
            board.pop()
    return tuple(safe_moves)


def detect_double_attacks(board: chess.Board, color: chess.Color) -> tuple[TacticalBoardFact, ...]:
    """Detect pieces of `color` geometrically attacking >= 2 distinct opponent meaningful targets."""
    facts: list[TacticalBoardFact] = []
    opp = not color
    for sq in sorted(chess.SQUARES):
        piece = board.piece_at(sq)
        if piece is None or piece.color != color:
            continue
        attacked_targets: list[str] = []
        for target_sq in sorted(board.attacks(sq)):
            target_piece = board.piece_at(target_sq)
            if target_piece is None or target_piece.color != opp:
                continue
            if target_piece.piece_type != chess.PAWN or not board.attackers(opp, target_sq):
                attacked_targets.append(chess.square_name(target_sq))
        if len(attacked_targets) >= 2:
            facts.append(
                TacticalBoardFact(
                    fact_kind="DOUBLE_ATTACK",
                    predicate_level=AttackPredicateLevel.GEOMETRIC_ATTACK,
                    actor_square=chess.square_name(sq),
                    target_squares=tuple(attacked_targets),
                    moves_uci=(),
                )
            )
    return tuple(facts)


def detect_absolute_pins(
    board: chess.Board, pinned_color: chess.Color
) -> tuple[TacticalBoardFact, ...]:
    """Detect pieces of `pinned_color` pinned to their own king."""
    king_sq = board.king(pinned_color)
    if king_sq is None:
        return ()
    facts: list[TacticalBoardFact] = []
    for sq in sorted(chess.SQUARES):
        piece = board.piece_at(sq)
        if piece is None or piece.color != pinned_color or piece.piece_type == chess.KING:
            continue
        if board.is_pinned(pinned_color, sq):
            facts.append(
                TacticalBoardFact(
                    fact_kind="ABSOLUTE_PIN",
                    predicate_level=AttackPredicateLevel.GEOMETRIC_ATTACK,
                    actor_square=chess.square_name(sq),
                    target_squares=(chess.square_name(king_sq),),
                    moves_uci=(),
                )
            )
    return tuple(facts)


def detect_checking_moves(board: chess.Board) -> tuple[TacticalBoardFact, ...]:
    """Detect all legal moves for the side to move that give check."""
    facts: list[TacticalBoardFact] = []
    opp_king = board.king(not board.turn)
    opp_king_name = chess.square_name(opp_king) if opp_king is not None else ""
    for move in sorted(board.legal_moves, key=lambda m: m.uci()):
        if board.gives_check(move):
            facts.append(
                TacticalBoardFact(
                    fact_kind="CHECKING_MOVE",
                    predicate_level=AttackPredicateLevel.LEGAL_CAPTURE
                    if board.is_capture(move)
                    else AttackPredicateLevel.GEOMETRIC_ATTACK,
                    actor_square=chess.square_name(move.from_square),
                    target_squares=(chess.square_name(move.to_square), opp_king_name)
                    if opp_king_name
                    else (chess.square_name(move.to_square),),
                    moves_uci=(move.uci(),),
                )
            )
    return tuple(facts)


def detect_discovered_attacks(board: chess.Board) -> tuple[TacticalBoardFact, ...]:
    """Detect legal moves that unmask a friendly slider attack on a valuable enemy piece/king."""
    mover_color = board.turn
    opp = not mover_color
    sliders = (chess.BISHOP, chess.ROOK, chess.QUEEN)
    baseline_attacks: dict[chess.Square, chess.SquareSet] = {}
    for sq in chess.SQUARES:
        p = board.piece_at(sq)
        if p is not None and p.color == mover_color and p.piece_type in sliders:
            baseline_attacks[sq] = board.attacks(sq)

    facts: list[TacticalBoardFact] = []
    for move in sorted(board.legal_moves, key=lambda m: m.uci()):
        sim = board.copy(stack=False)
        sim.push(move)
        for slider_sq, before_set in baseline_attacks.items():
            if slider_sq == move.from_square:
                continue
            after_set = sim.attacks(slider_sq)
            newly_attacked = after_set - before_set
            valuable_targets: list[str] = []
            for tsq in sorted(newly_attacked):
                tp = sim.piece_at(tsq)
                if tp is not None and tp.color == opp and tp.piece_type != chess.PAWN:
                    valuable_targets.append(chess.square_name(tsq))
            if valuable_targets:
                facts.append(
                    TacticalBoardFact(
                        fact_kind="DISCOVERED_ATTACK",
                        predicate_level=AttackPredicateLevel.GEOMETRIC_ATTACK,
                        actor_square=chess.square_name(slider_sq),
                        target_squares=tuple(valuable_targets),
                        moves_uci=(move.uci(),),
                        note=f"unmasked by {move.uci()}",
                    )
                )
    return tuple(facts)


def detect_skewers(board: chess.Board, color: chess.Color) -> tuple[TacticalBoardFact, ...]:
    """Detect geometric skewers by sliders of `color` through a higher-value enemy piece."""
    opp = not color
    rays_by_piece: dict[chess.PieceType, tuple[tuple[int, int], ...]] = {
        chess.BISHOP: ((1, 1), (1, -1), (-1, 1), (-1, -1)),
        chess.ROOK: ((1, 0), (-1, 0), (0, 1), (0, -1)),
        chess.QUEEN: (
            (1, 1),
            (1, -1),
            (-1, 1),
            (-1, -1),
            (1, 0),
            (-1, 0),
            (0, 1),
            (0, -1),
        ),
    }

    def _skewer_rank(pt: chess.PieceType) -> int:
        if pt == chess.KING:
            return 100
        return _piece_value(pt)

    facts: list[TacticalBoardFact] = []
    for sq in sorted(chess.SQUARES):
        piece = board.piece_at(sq)
        if piece is None or piece.color != color or piece.piece_type not in rays_by_piece:
            continue
        f0, r0 = chess.square_file(sq), chess.square_rank(sq)
        for df, dr in rays_by_piece[piece.piece_type]:
            first_enemy: tuple[chess.Square, chess.Piece] | None = None
            second_enemy: tuple[chess.Square, chess.Piece] | None = None
            f, r = f0 + df, r0 + dr
            while 0 <= f < 8 and 0 <= r < 8:
                cur_sq = chess.square(f, r)
                occ = board.piece_at(cur_sq)
                if occ is not None:
                    if occ.color == color:
                        break
                    if first_enemy is None:
                        first_enemy = (cur_sq, occ)
                    else:
                        second_enemy = (cur_sq, occ)
                        break
                f += df
                r += dr
            if first_enemy is not None and second_enemy is not None:
                front_sq, front_p = first_enemy
                rear_sq, rear_p = second_enemy
                if _skewer_rank(front_p.piece_type) > _skewer_rank(rear_p.piece_type) and (
                    rear_p.piece_type != chess.PAWN or not board.attackers(opp, rear_sq)
                ):
                    facts.append(
                        TacticalBoardFact(
                            fact_kind="SKEWER",
                            predicate_level=AttackPredicateLevel.GEOMETRIC_ATTACK,
                            actor_square=chess.square_name(sq),
                            target_squares=(
                                chess.square_name(front_sq),
                                chess.square_name(rear_sq),
                            ),
                            moves_uci=(),
                        )
                    )
    return tuple(facts)


def detect_promotion_threats(board: chess.Board) -> tuple[TacticalBoardFact, ...]:
    """Detect immediate legal pawn promotion moves for the side to move."""
    facts: list[TacticalBoardFact] = []
    seen_pairs: set[tuple[int, int]] = set()
    for move in sorted(board.legal_moves, key=lambda m: m.uci()):
        if move.promotion is not None and (move.from_square, move.to_square) not in seen_pairs:
            seen_pairs.add((move.from_square, move.to_square))
            facts.append(
                TacticalBoardFact(
                    fact_kind="PROMOTION_THREAT",
                    predicate_level=AttackPredicateLevel.IMMEDIATE_MATERIAL_CHANGE,
                    actor_square=chess.square_name(move.from_square),
                    target_squares=(chess.square_name(move.to_square),),
                    moves_uci=(move.uci(),),
                    numeric_value=immediate_material_change(board, move),
                )
            )
    return tuple(facts)


def inspect_immediate_tactics(history: PositionHistory) -> tuple[TacticalBoardFact, ...]:
    """Extract deterministic ranking-blind immediate tactical observations from history."""
    board = board_from_history(history)
    facts: list[TacticalBoardFact] = []
    for mate_uci in find_mate_in_one_moves(board):
        mv = chess.Move.from_uci(mate_uci)
        facts.append(
            TacticalBoardFact(
                fact_kind="MATE_IN_ONE",
                predicate_level=AttackPredicateLevel.LEGAL_CAPTURE
                if board.is_capture(mv)
                else AttackPredicateLevel.GEOMETRIC_ATTACK,
                actor_square=chess.square_name(mv.from_square),
                target_squares=(chess.square_name(mv.to_square),),
                moves_uci=(mate_uci,),
            )
        )
    facts.extend(detect_double_attacks(board, chess.WHITE))
    facts.extend(detect_double_attacks(board, chess.BLACK))
    facts.extend(detect_absolute_pins(board, chess.WHITE))
    facts.extend(detect_absolute_pins(board, chess.BLACK))
    facts.extend(detect_skewers(board, chess.WHITE))
    facts.extend(detect_skewers(board, chess.BLACK))
    facts.extend(detect_promotion_threats(board))
    return tuple(facts)


def extract_tactical_evidence(
    history: PositionHistory,
    *,
    branch_id: str = "root",
    validated_branch_id: str | None = None,
) -> tuple[TacticalEvidence, ...]:
    """Emit frozen TacticalEvidence contracts strictly for ACTIVE registry concepts.

    Ranking-blind: takes only PositionHistory and branch identifiers (zero score/grade inputs).
    Concepts marked REGISTERED_ONLY in configs/concepts_registry.yaml are never emitted.
    """
    active = load_settings().concepts_registry.active_concept_ids()
    board = board_from_history(history)
    pos_id = history.current_position.position_id
    out: list[TacticalEvidence] = []

    def _emit(
        concept_id: str,
        actor_square: str,
        target_squares: tuple[str, ...],
        level: AttackPredicateLevel,
        see_net: int | None,
        source: Source = Source.SYMBOLIC_DETECTOR,
        relation: ExplanatoryRelation = ExplanatoryRelation.DIRECT_BOARD_CHANGE,
        conditions: tuple[str, ...] = (),
    ) -> None:
        if concept_id not in active:
            return
        eid = identity_digest(
            "tactical_evidence",
            concept_id,
            pos_id,
            branch_id,
            actor_square,
            target_squares,
            int(level),
        )
        out.append(
            TacticalEvidence(
                evidence_id=eid,
                concept_id=concept_id,
                position_id=pos_id,
                branch_id=branch_id,
                actor_square=actor_square,
                target_squares=target_squares,
                attack_predicate_level=int(level),
                see_net_material=see_net,
                tactically_validated_branch_id=validated_branch_id,
                evidence_tag=EvidenceTag(
                    source=source,
                    scope=Scope.CURRENT_POSITION,
                    status=Status.VERIFIED,
                    quantifier=Quantifier.EXISTS,
                    relation=relation,
                    conditions=conditions,
                ),
            )
        )

    if "mating_threat" in active:
        for mate_uci in find_mate_in_one_moves(board):
            mv = chess.Move.from_uci(mate_uci)
            _emit(
                "mating_threat",
                chess.square_name(mv.from_square),
                (chess.square_name(mv.to_square),),
                AttackPredicateLevel.LEGAL_CAPTURE
                if board.is_capture(mv)
                else AttackPredicateLevel.GEOMETRIC_ATTACK,
                static_exchange_evaluation(board, mv) if board.is_capture(mv) else None,
                source=Source.CHESS_RULES,
                relation=ExplanatoryRelation.EXACT_OUTCOME_DIFFERENCE,
                conditions=(f"mate_move:{mate_uci}",),
            )

    if "double_attack" in active:
        for color in (chess.WHITE, chess.BLACK):
            for fact in detect_double_attacks(board, color):
                if fact.actor_square is not None:
                    _emit(
                        "double_attack",
                        fact.actor_square,
                        fact.target_squares,
                        fact.predicate_level,
                        None,
                    )

    if "absolute_pin" in active:
        for color in (chess.WHITE, chess.BLACK):
            for fact in detect_absolute_pins(board, color):
                if fact.actor_square is not None:
                    _emit(
                        "absolute_pin",
                        fact.actor_square,
                        fact.target_squares,
                        fact.predicate_level,
                        None,
                        source=Source.CHESS_RULES,
                        relation=ExplanatoryRelation.LEGALITY_CHANGE,
                    )

    if "checking_move" in active:
        for fact in detect_checking_moves(board):
            if fact.actor_square is not None:
                _emit(
                    "checking_move",
                    fact.actor_square,
                    fact.target_squares,
                    fact.predicate_level,
                    None,
                    source=Source.CHESS_RULES,
                    conditions=(f"move:{fact.moves_uci[0]}",) if fact.moves_uci else (),
                )

    if "discovered_attack" in active:
        for fact in detect_discovered_attacks(board):
            if fact.actor_square is not None:
                _emit(
                    "discovered_attack",
                    fact.actor_square,
                    fact.target_squares,
                    fact.predicate_level,
                    None,
                    conditions=(fact.note,) if fact.note else (),
                )

    if "defended_target_capture" in active:
        for move in sorted(board.legal_moves, key=lambda m: m.uci()):
            if not board.is_capture(move):
                continue
            recaps = legal_recaptures_after(board, move)
            see_val = static_exchange_evaluation(board, move)
            _emit(
                "defended_target_capture",
                chess.square_name(move.from_square),
                (chess.square_name(move.to_square),),
                AttackPredicateLevel.LEGAL_RECAPTURE
                if recaps
                else AttackPredicateLevel.LEGAL_CAPTURE,
                see_val,
                source=Source.CHESS_RULES,
                conditions=(
                    f"capture:{move.uci()}",
                    f"legal_recaptures:{len(recaps)}",
                    "see_heuristic_only",
                ),
            )

    if "skewer" in active:
        for color in (chess.WHITE, chess.BLACK):
            for fact in detect_skewers(board, color):
                if fact.actor_square is not None:
                    _emit(
                        "skewer",
                        fact.actor_square,
                        fact.target_squares,
                        fact.predicate_level,
                        None,
                    )

    if "promotion_threat" in active:
        for fact in detect_promotion_threats(board):
            if fact.actor_square is not None:
                _emit(
                    "promotion_threat",
                    fact.actor_square,
                    fact.target_squares,
                    fact.predicate_level,
                    None,
                    source=Source.CHESS_RULES,
                )

    out.sort(key=lambda item: (item.concept_id, item.actor_square, item.target_squares, item.evidence_id))
    return tuple(out)


def sound_capture_evidence(
    history: PositionHistory, capture_uci: str, *, validated_branch_id: str,
) -> tuple[TacticalEvidence, ...]:
    """Emit predicate 5 for a capture that an examined branch showed to be sound.

    The caller names the branch. SEE is reported beside it and never decides anything.
    """
    concept_id = "defended_target_capture"
    if concept_id not in load_settings().concepts_registry.active_concept_ids():
        return ()
    board = board_from_history(history)
    move = chess.Move.from_uci(capture_uci)
    if not board.is_legal(move) or not board.is_capture(move):
        raise ValueError(f"{capture_uci!r} is not a legal capture in current position")
    position_id = history.current_position.position_id
    level = int(AttackPredicateLevel.TACTICALLY_SOUND_CAPTURE)
    actor, target = chess.square_name(move.from_square), chess.square_name(move.to_square)
    return (TacticalEvidence(
        evidence_id=identity_digest(
            "tactical_evidence", concept_id, position_id, validated_branch_id, actor, (target,), level),
        concept_id=concept_id,
        position_id=position_id,
        branch_id=validated_branch_id,
        actor_square=actor,
        target_squares=(target,),
        attack_predicate_level=level,
        see_net_material=static_exchange_evaluation(board, move),
        tactically_validated_branch_id=validated_branch_id,
        evidence_tag=EvidenceTag(
            source=Source.STOCKFISH_SEARCH,
            scope=Scope.EXAMINED_CONTINUATIONS,
            status=Status.SEARCH_SUPPORTED,
            quantifier=Quantifier.SOME_EXAMINED,
            relation=ExplanatoryRelation.CONDITIONAL_CONSEQUENCE,
            conditions=(f"capture:{capture_uci}",),
        ),
    ),)


__all__ = [
    "AttackPredicateLevel",
    "SettledLine",
    "SquareTacticalRelations",
    "TacticalBoardFact",
    "analyze_square_relations",
    "detect_absolute_pins",
    "detect_checking_moves",
    "detect_discovered_attacks",
    "detect_double_attacks",
    "detect_promotion_threats",
    "detect_skewers",
    "evaluate_compensated_material_concession",
    "evaluate_persistent_material_advantage",
    "evaluate_tactically_effective_defense",
    "evaluate_tactically_sound_capture",
    "extract_tactical_evidence",
    "find_mate_in_one_moves",
    "find_moves_preventing_opponent_mate_in_one",
    "geometric_attackers",
    "geometric_defenders",
    "immediate_material_change",
    "inspect_immediate_tactics",
    "legal_captures_on",
    "legal_recaptures_after",
    "material_balance",
    "opponent_threats",
    "persistent_material_delta_on_branch",
    "settle_line",
    "sound_capture_evidence",
    "static_exchange_evaluation",
]
