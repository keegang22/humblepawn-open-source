"""Shared UTC timestamps and legal algebraic notation."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import chess

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _resolve_best_san(fen: str, best_uci: str) -> str:
    try:
        board = chess.Board(fen)
        move = chess.Move.from_uci(best_uci)
        if move in board.legal_moves:
            return board.san(move)
    except ValueError:
        logger.warning("Invalid chess notation in stored position")
    return best_uci
