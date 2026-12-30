"""Load, verify and rewind server-generated Play AI matches."""

from __future__ import annotations

import sqlite3

import chess

from backend.app.analysis.openings import identify_opening, is_opening_book_position
from backend.app.db import get_match
from backend.app.engines.stockfish_pool import InvalidMoveError
from backend.app.schemas import MatchRevision, SavedMatch, SparringStartResponse
from backend.app.sparring import (
    DEFAULT_COACH_ID,
    _build_pgn,
    _game_termination_status,
    _replay_or_validate_board,
    active_coach,
)


def load_saved_match(
    conn: sqlite3.Connection, owner: str | None, *, lock_revision: MatchRevision | None = None,
) -> SavedMatch | None:
    saved = get_match(conn, owner, lock_revision=lock_revision)
    if saved is not None:
        validate_saved_match(saved)
        if saved.settings.coach_id is not None:
            try:
                active_coach(saved.settings.coach_id)
            except InvalidMoveError:
                # The chosen opponent has been retired. Continue against the default one.
                settings = saved.settings.model_copy(update={"coach_id": DEFAULT_COACH_ID})
                saved = saved.model_copy(update={"settings": settings})
    return saved


def validate_saved_match(match: SavedMatch) -> None:
    """Reconstruct a saved Play AI position from the standard start before using it."""
    settings, pos = match.settings, match.position
    if (not settings.save_match or pos.awaiting_client_reply or settings.defer_bot_move
            or settings.bot_move_uci is not None or settings.bot_move_source is not None):
        raise ValueError("Uncommitted match")
    # Each committed turn adds one revision. Undo removes a turn and adds a revision.
    turns = (len(pos.moves_uci) + int(settings.user_color == "white")) // 2
    if match.revision < turns or (match.revision - turns) % 2:
        raise ValueError("Match history does not fit revision")
    board = chess.Board()
    for uci in pos.moves_uci:
        move = chess.Move.from_uci(uci)
        if move not in board.legal_moves or board.is_game_over(claim_draw=True):
            raise ValueError("Invalid match history")
        board.push(move)
    over, result, termination = _game_termination_status(board)
    turn = "white" if board.turn else "black"
    if (pos.fen != board.fen() or pos.turn != turn or (not over and turn != settings.user_color)
            or (pos.game_over, pos.result, pos.termination) != (over, result, termination)):
        raise ValueError("Match position or result mismatch")
    opening = identify_opening(board)
    eco, name = (opening.eco, opening.name) if opening else (None, None)
    pgn, san = _build_pgn(
        moves_uci=pos.moves_uci, user_color=settings.user_color, bot_elo=settings.bot_elo,
        result=result, opening_eco=eco, opening_name=name,
    )
    if (pgn, san, eco, name) != (pos.pgn, pos.moves_san, pos.opening_eco, pos.opening_name):
        raise ValueError("Match notation mismatch")
    if isinstance(pos, SparringStartResponse):
        if (over or pos.session_id != match.session_id or pos.user_color != settings.user_color
                or pos.bot_elo != settings.bot_elo
                or pos.bot_move_uci != (pos.moves_uci[-1] if san else None)
                or pos.bot_move_san != (san[-1] if san else None)):
            raise ValueError("Match settings mismatch")
    else:
        if pos.take_back_triggered or not match.revision or not board.move_stack:
            raise ValueError("Invalid saved turn")
        if board.turn == (settings.user_color == "white"):
            if (pos.bot_move_uci, pos.bot_move_san) != (board.peek().uci(), san[-1]):
                raise ValueError("Bot move mismatch")
            board.pop()
        elif pos.bot_move_uci is not None or pos.bot_move_san is not None:
            raise ValueError("Unexpected bot move")
        if not board.move_stack or pos.fen_after_user != board.fen():
            raise ValueError("User position mismatch")
        move = board.pop()
        if (pos.fen_before, pos.user_move_uci, pos.user_move_san) != (board.fen(), move.uci(), board.san(move)):
            raise ValueError("User move mismatch")


def previous_turn(current: SavedMatch) -> SavedMatch:
    if not current.can_undo:
        raise InvalidMoveError("There is no earlier turn to restore.")
    settings = current.settings
    board, moves = _replay_or_validate_board(current.position.fen, current.position.moves_uci)
    player = chess.WHITE if settings.user_color == "white" else chess.BLACK
    # A game-ending player move has no corresponding bot reply.
    board.pop()
    if board.turn != player:
        board.pop()
    moves = moves[:len(board.move_stack)]
    opening = identify_opening(board)
    pgn, san = _build_pgn(
        moves_uci=moves, user_color=settings.user_color, bot_elo=settings.bot_elo,
        result="*", opening_eco=opening.eco if opening else None,
        opening_name=opening.name if opening else None,
    )
    restored = SparringStartResponse(
        session_id=current.session_id, user_color=settings.user_color, bot_elo=settings.bot_elo,
        target_weakest_openings=settings.target_weakest_openings,
        live_take_back_coach=settings.live_take_back_coach, fen=board.fen(), turn=settings.user_color,
        moves_uci=moves, moves_san=san, pgn=pgn,
        bot_move_uci=moves[-1] if moves else None, bot_move_san=san[-1] if san else None,
        opening_name=opening.name if opening else None, opening_eco=opening.eco if opening else None,
        is_book_position=is_opening_book_position(board),
    )
    return current.model_copy(update={"revision": current.revision + 1, "position": restored})
