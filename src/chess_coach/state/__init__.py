"""02. Immutable PositionState, PositionHistory, DecisionAction, and FIDE 2023 rules.

FIDE Laws of Chess (effective 2023-01-01, handbook.fide.com/chapter/E012023) references:
- Article 5.1.1: Checkmate immediately ends the game and takes precedence over draw claims
  and automatic 75-move / fivefold-repetition draws.
- Article 5.2.1: Stalemate immediately ends the game in a draw.
- Article 5.2.2: Dead position (this module implements the conservative
  KNOWN_INSUFFICIENT_MATERIAL subset only, never claiming full dead-position decidability
  over blocked fortresses).
- Article 9.2.1 & 9.2.3: Threefold repetition claim (immediate or by intended move);
  two positions are the same under Art. 9.2.3 iff piece placement, side to move,
  castling rights, and LEGAL en passant capture availability are identical.
- Article 9.3: Fifty-move rule claim (halfmove clock >= 100, immediate or by intended move).
- Article 9.6.1: Fivefold repetition automatic draw (unless checkmate on the move).
- Article 9.6.2: Seventy-five-move automatic draw (halfmove clock >= 150, unless checkmate).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import chess

from chess_coach.contracts.chess_domain import (
    DecisionAction,
    PositionHistory,
    PositionState,
    RuleConfiguration,
    identity_digest,
)
from chess_coach.contracts.epistemic import (
    DecisionActionKind,
    DrawClaimReason,
    Side,
)

TerminalKind = Literal[
    "CHECKMATE",
    "STALEMATE",
    "KNOWN_INSUFFICIENT_MATERIAL",
    "FIVEFOLD_REPETITION",
    "SEVENTYFIVE_MOVES",
]

PIECE_MATERIAL_VALUES: dict[chess.PieceType, int] = {
    chess.PAWN: 1,
    chess.KNIGHT: 3,
    chess.BISHOP: 3,
    chess.ROOK: 5,
    chess.QUEEN: 9,
    chess.KING: 0,
}

DEFAULT_RULE_CONFIGURATION = RuleConfiguration(
    ruleset="FIDE_2023",
    allow_threefold_claim=True,
    allow_fifty_move_claim=True,
    enforce_fivefold_auto=True,
    enforce_75_move_auto=True,
    halfmove_clock_trustworthy=True,
    history_complete=True,
)


class IllegalStateTransitionError(ValueError):
    """Raised when a move transition violates standard chess legality."""

    def __init__(self, detail: str, code: str = "ILLEGAL_STATE_TRANSITION") -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class TerminalAdjudication:
    """Result of evaluating FIDE 2023 automatic terminal conditions."""

    kind: TerminalKind
    winner: Side | None


def turn_to_side(turn: chess.Color) -> Side:
    return "WHITE" if turn == chess.WHITE else "BLACK"


def castling_mask(board: chess.Board) -> int:
    """Encode legal standard-chess castling rights into a 4-bit integer mask."""
    mask = 0
    if board.has_kingside_castling_rights(chess.WHITE):
        mask |= 1
    if board.has_queenside_castling_rights(chess.WHITE):
        mask |= 2
    if board.has_kingside_castling_rights(chess.BLACK):
        mask |= 4
    if board.has_queenside_castling_rights(chess.BLACK):
        mask |= 8
    return mask


def legal_en_passant_square(board: chess.Board) -> str | None:
    """Return the en passant target square iff a LEGAL en passant capture exists (FIDE Art. 9.2.3)."""
    if board.ep_square is not None and board.has_legal_en_passant():
        return chess.square_name(board.ep_square)
    return None


def canonical_fide_key(board: chess.Board) -> tuple[str, Side, int, str | None]:
    """Compute FIDE Art. 9.2.3 same-position key requiring legal en passant capture."""
    return (
        board.board_fen(),
        turn_to_side(board.turn),
        castling_mask(board),
        legal_en_passant_square(board),
    )


def canonical_fide_key_str(key: tuple[str, Side, int, str | None]) -> str:
    """Serialize canonical FIDE key deterministically for dictionary indexing."""
    placement, turn, mask, ep_sq = key
    return f"{placement}|{turn}|{mask}|{ep_sq or '-'}"


def compute_material_score_sf(board: chess.Board) -> int:
    """Return White minus Black standard piece-value balance (P=1, N=3, B=3, R=5, Q=9)."""
    score = 0
    for piece_type, value in PIECE_MATERIAL_VALUES.items():
        if value == 0:
            continue
        score += value * (
            len(board.pieces(piece_type, chess.WHITE))
            - len(board.pieces(piece_type, chess.BLACK))
        )
    return score


def is_known_insufficient_material(board: chess.Board) -> bool:
    """Conservative FIDE Art. 5.2.2 subset (K vs K, K+N vs K, K+B vs K, same-color K+B vs K+B)."""
    if (
        board.pawns
        or board.rooks
        or board.queens
    ):
        return False
    white_minors = list(board.pieces(chess.KNIGHT, chess.WHITE)) + list(
        board.pieces(chess.BISHOP, chess.WHITE)
    )
    black_minors = list(board.pieces(chess.KNIGHT, chess.BLACK)) + list(
        board.pieces(chess.BISHOP, chess.BLACK)
    )
    total_minors = len(white_minors) + len(black_minors)
    if total_minors <= 1:
        return True
    if (
        len(white_minors) == 1
        and len(black_minors) == 1
        and len(board.pieces(chess.BISHOP, chess.WHITE)) == 1
        and len(board.pieces(chess.BISHOP, chess.BLACK)) == 1
    ):
        wb_sq = next(iter(board.pieces(chess.BISHOP, chess.WHITE)))
        bb_sq = next(iter(board.pieces(chess.BISHOP, chess.BLACK)))
        wb_color = (chess.square_file(wb_sq) + chess.square_rank(wb_sq)) % 2
        bb_color = (chess.square_file(bb_sq) + chess.square_rank(bb_sq)) % 2
        return wb_color == bb_color
    return False


def build_position_state(board: chess.Board) -> PositionState:
    """Construct an immutable PositionState from a chess.Board."""
    key = canonical_fide_key(board)
    pos_id = identity_digest(key, board.halfmove_clock, board.fullmove_number)
    legal_uci = tuple(sorted(move.uci() for move in board.legal_moves))
    return PositionState(
        position_id=pos_id,
        fen_standard=board.fen(en_passant="fen"),
        fen_legal_ep=board.fen(en_passant="legal"),
        canonical_fide_key=key,
        turn=turn_to_side(board.turn),
        halfmove_clock=board.halfmove_clock,
        fullmove_number=board.fullmove_number,
        legal_moves_uci=legal_uci,
        is_check=board.is_check(),
        material_score_sf=compute_material_score_sf(board),
    )


def _is_irreversible_move(board: chess.Board, move: chess.Move, next_board: chess.Board) -> bool:
    piece = board.piece_at(move.from_square)
    if piece is not None and piece.piece_type == chess.PAWN:
        return True
    if board.is_capture(move):
        return True
    if castling_mask(board) != castling_mask(next_board):
        return True
    return False


def build_position_history(
    starting_fen: str,
    moves_uci: Sequence[str] = (),
) -> PositionHistory:
    """Replay starting_fen + moves_uci and return an immutable PositionHistory."""
    try:
        board = chess.Board(starting_fen)
    except ValueError as exc:
        raise IllegalStateTransitionError(f"invalid starting FEN: {exc}") from exc

    key_counts: dict[str, int] = {}
    root_key_s = canonical_fide_key_str(canonical_fide_key(board))
    key_counts[root_key_s] = 1
    recent_fens: list[str] = [board.fen(en_passant="legal")]

    san_list: list[str] = []
    uci_list: list[str] = []
    irreversible_reset_ply = 0

    for ply_idx, raw_uci in enumerate(moves_uci, start=1):
        try:
            move = chess.Move.from_uci(raw_uci)
        except ValueError as exc:
            raise IllegalStateTransitionError(
                f"malformed UCI move {raw_uci!r} at ply {ply_idx}"
            ) from exc
        if not board.is_legal(move):
            raise IllegalStateTransitionError(
                f"illegal move {raw_uci!r} at ply {ply_idx} from FEN {board.fen()}"
            )
        san = board.san(move)
        prev_board = board.copy(stack=False)
        board.push(move)
        if _is_irreversible_move(prev_board, move, board):
            irreversible_reset_ply = ply_idx
        uci_list.append(move.uci())
        san_list.append(san)
        cur_key_s = canonical_fide_key_str(canonical_fide_key(board))
        key_counts[cur_key_s] = key_counts.get(cur_key_s, 0) + 1
        recent_fens.append(board.fen(en_passant="legal"))
        if len(recent_fens) > 8:
            recent_fens = recent_fens[-8:]

    current_pos = build_position_state(board)
    cur_key_s = canonical_fide_key_str(current_pos.canonical_fide_key)
    moves_uci_t = tuple(uci_list)
    return PositionHistory(
        history_id=identity_digest(starting_fen, moves_uci_t),
        starting_fen=starting_fen,
        moves_uci=moves_uci_t,
        moves_san=tuple(san_list),
        canonical_key_counts=key_counts,
        current_position=current_pos,
        current_occurrence_count=key_counts[cur_key_s],
        irreversible_reset_ply=irreversible_reset_ply,
        ply_index=len(moves_uci_t),
        prior_8_fens=tuple(recent_fens),
    )


def board_from_history(history: PositionHistory) -> chess.Board:
    """Reconstruct a fresh chess.Board by replaying starting_fen + moves_uci."""
    board = chess.Board(history.starting_fen)
    for raw_uci in history.moves_uci:
        move = chess.Move.from_uci(raw_uci)
        if not board.is_legal(move):
            raise IllegalStateTransitionError(f"illegal move {raw_uci!r} in history replay")
        board.push(move)
    return board


def advance_history(history: PositionHistory, move_uci: str) -> PositionHistory:
    """Return the immutable PositionHistory after applying one legal UCI move."""
    return build_position_history(history.starting_fen, (*history.moves_uci, move_uci))


def adjudicate_terminal(
    history: PositionHistory,
    rule_config: RuleConfiguration = DEFAULT_RULE_CONFIGURATION,
) -> TerminalAdjudication | None:
    """Evaluate FIDE 2023 automatic terminals with strict checkmate precedence.

    Precedence order:
    1. Checkmate (Art. 5.1.1 — strictly before 75-move or fivefold automatic draws)
    2. Stalemate (Art. 5.2.1)
    3. Known insufficient material (conservative Art. 5.2.2 subset)
    4. Fivefold repetition automatic draw (Art. 9.6.1)
    5. 75-move automatic draw (Art. 9.6.2)
    """
    board = board_from_history(history)
    if board.is_checkmate():
        winner: Side = "BLACK" if board.turn == chess.WHITE else "WHITE"
        return TerminalAdjudication(kind="CHECKMATE", winner=winner)
    if board.is_stalemate():
        return TerminalAdjudication(kind="STALEMATE", winner=None)
    if is_known_insufficient_material(board):
        return TerminalAdjudication(kind="KNOWN_INSUFFICIENT_MATERIAL", winner=None)
    if (
        rule_config.enforce_fivefold_auto
        and rule_config.history_complete
        and history.current_occurrence_count >= 5
    ):
        return TerminalAdjudication(kind="FIVEFOLD_REPETITION", winner=None)
    if (
        rule_config.enforce_75_move_auto
        and rule_config.halfmove_clock_trustworthy
        and history.current_position.halfmove_clock >= 150
    ):
        return TerminalAdjudication(kind="SEVENTYFIVE_MOVES", winner=None)
    return None


def make_action_id(
    kind: DecisionActionKind,
    move_uci: str | None = None,
    claim_reason: DrawClaimReason | None = None,
) -> str:
    """Generate a deterministic stable action_id."""
    if kind == DecisionActionKind.PLAY_MOVE:
        return f"play:{move_uci}"
    if kind == DecisionActionKind.CLAIM_DRAW_NOW:
        return f"claim_now:{claim_reason.value if claim_reason else ''}"
    return f"claim_move:{move_uci}:{claim_reason.value if claim_reason else ''}"


def enumerate_decision_actions(
    history: PositionHistory,
    rule_config: RuleConfiguration = DEFAULT_RULE_CONFIGURATION,
) -> tuple[DecisionAction, ...]:
    """Enumerate all legal DecisionActions under FIDE 2023 rules.

    Separates PLAY_MOVE, CLAIM_DRAW_NOW, and CLAIM_DRAW_BY_INTENDED_MOVE.
    Enforces Art. 5.1.1 checkmate precedence over draw claims and automatic draws.
    """
    if adjudicate_terminal(history, rule_config) is not None:
        return ()

    board = board_from_history(history)
    actions: list[DecisionAction] = []

    # Immediate draw claims (Art. 9.2.1 & Art. 9.3)
    if (
        rule_config.allow_threefold_claim
        and rule_config.history_complete
        and history.current_occurrence_count >= 3
    ):
        actions.append(
            DecisionAction(
                action_id=make_action_id(
                    DecisionActionKind.CLAIM_DRAW_NOW,
                    claim_reason=DrawClaimReason.THREEFOLD_REPETITION,
                ),
                kind=DecisionActionKind.CLAIM_DRAW_NOW,
                move_uci=None,
                move_san=None,
                claim_reason=DrawClaimReason.THREEFOLD_REPETITION,
            )
        )
    if (
        rule_config.allow_fifty_move_claim
        and rule_config.halfmove_clock_trustworthy
        and history.current_position.halfmove_clock >= 100
    ):
        actions.append(
            DecisionAction(
                action_id=make_action_id(
                    DecisionActionKind.CLAIM_DRAW_NOW,
                    claim_reason=DrawClaimReason.FIFTY_MOVE_RULE,
                ),
                kind=DecisionActionKind.CLAIM_DRAW_NOW,
                move_uci=None,
                move_san=None,
                claim_reason=DrawClaimReason.FIFTY_MOVE_RULE,
            )
        )

    # Legal board moves and draw claims by intended move
    for move in sorted(board.legal_moves, key=lambda m: m.uci()):
        uci = move.uci()
        san = board.san(move)
        actions.append(
            DecisionAction(
                action_id=make_action_id(DecisionActionKind.PLAY_MOVE, move_uci=uci),
                kind=DecisionActionKind.PLAY_MOVE,
                move_uci=uci,
                move_san=san,
                claim_reason=None,
            )
        )

        board.push(move)
        try:
            # Art. 5.1.1: checkmate immediately ends the game; cannot claim draw on a mating move
            if not board.is_checkmate():
                next_key_s = canonical_fide_key_str(canonical_fide_key(board))
                next_count = history.canonical_key_counts.get(next_key_s, 0) + 1
                if (
                    rule_config.allow_threefold_claim
                    and rule_config.history_complete
                    and next_count >= 3
                ):
                    actions.append(
                        DecisionAction(
                            action_id=make_action_id(
                                DecisionActionKind.CLAIM_DRAW_BY_INTENDED_MOVE,
                                move_uci=uci,
                                claim_reason=DrawClaimReason.THREEFOLD_REPETITION,
                            ),
                            kind=DecisionActionKind.CLAIM_DRAW_BY_INTENDED_MOVE,
                            move_uci=uci,
                            move_san=san,
                            claim_reason=DrawClaimReason.THREEFOLD_REPETITION,
                        )
                    )
                if (
                    rule_config.allow_fifty_move_claim
                    and rule_config.halfmove_clock_trustworthy
                    and board.halfmove_clock >= 100
                ):
                    actions.append(
                        DecisionAction(
                            action_id=make_action_id(
                                DecisionActionKind.CLAIM_DRAW_BY_INTENDED_MOVE,
                                move_uci=uci,
                                claim_reason=DrawClaimReason.FIFTY_MOVE_RULE,
                            ),
                            kind=DecisionActionKind.CLAIM_DRAW_BY_INTENDED_MOVE,
                            move_uci=uci,
                            move_san=san,
                            claim_reason=DrawClaimReason.FIFTY_MOVE_RULE,
                        )
                    )
        finally:
            board.pop()

    return tuple(actions)


__all__ = [
    "DEFAULT_RULE_CONFIGURATION",
    "IllegalStateTransitionError",
    "PIECE_MATERIAL_VALUES",
    "TerminalAdjudication",
    "TerminalKind",
    "adjudicate_terminal",
    "advance_history",
    "board_from_history",
    "build_position_history",
    "build_position_state",
    "canonical_fide_key",
    "canonical_fide_key_str",
    "castling_mask",
    "compute_material_score_sf",
    "enumerate_decision_actions",
    "is_known_insufficient_material",
    "legal_en_passant_square",
    "make_action_id",
    "turn_to_side",
]
