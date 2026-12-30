"""Look a position up on Lichess: stored cloud evaluations and the endgame tablebase.

The position is sent to Lichess only when the player asks. Nothing returned here reaches the
local engine, the move grades, accuracy or the AI coach.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import chess
import httpx

from backend.app.importers import (
    _COOLDOWNS, _get_with_retry, LICHESS_429_WAIT_SECONDS, LICHESS_BASE_URL, LICHESS_USER_AGENT,
)
from backend.app.schemas import (
    CloudLine, CloudReference, PositionReference, TablebaseMove, TablebaseOutcome, TablebaseReference,
)

logger = logging.getLogger(__name__)
TABLEBASE_URL = "https://tablebase.lichess.ovh/standard"
TABLEBASE_MAX_PIECES = 7
LINE_COUNT = 3
LINE_PLIES = 8
TABLEBASE_MOVES = 8

_OUTCOMES: dict[str, TablebaseOutcome] = {
    "win": "win", "syzygy-win": "win", "cursed-win": "cursed-win", "draw": "draw",
    "blessed-loss": "blessed-loss", "syzygy-loss": "loss", "loss": "loss",
}
_OPPOSITE: dict[TablebaseOutcome, TablebaseOutcome] = {
    "win": "loss", "cursed-win": "blessed-loss", "draw": "draw",
    "blessed-loss": "cursed-win", "loss": "win", "unclear": "unclear",
}


class _NotStored(Exception):
    pass


def _number(value: Any) -> int | None:
    return value if type(value) is int else None


def _fetch(client: httpx.Client, url: str, params: dict[str, Any]) -> dict[str, Any]:
    host = httpx.URL(url).host
    # A player should not wait out another request's cooldown.
    if _COOLDOWNS.get(host, 0) > time.monotonic():
        raise httpx.RequestError("Platform cooling down")
    try:
        response = _get_with_retry(
            client, url, headers={"User-Agent": LICHESS_USER_AGENT, "Accept": "application/json"},
            params=params, backoff_schedule=(), sleep_fn=time.sleep,
            rate_limit_delay=LICHESS_429_WAIT_SECONDS,
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise _NotStored from exc
        raise
    body = response.json()
    if not isinstance(body, dict):
        raise ValueError("Unexpected response")
    return body


def _line(board: chess.Board, pv: dict[str, Any]) -> CloudLine | None:
    position, sans = board.copy(stack=False), []
    for text in str(pv.get("moves", "")).split()[:LINE_PLIES]:
        try:
            # Lichess writes castling as king takes rook, which parse_uci accepts.
            move = position.parse_uci(text)
        except ValueError:
            break
        sans.append(position.san_and_push(move))
    cp, mate = _number(pv.get("cp")), _number(pv.get("mate"))
    if not sans or (cp is None and mate is None):
        return None
    return CloudLine(moves_san=sans, cp=cp, mate=mate)


def _cloud(client: httpx.Client, board: chess.Board) -> CloudReference:
    try:
        body = _fetch(client, f"{LICHESS_BASE_URL}/api/cloud-eval", {"fen": board.fen(), "multiPv": LINE_COUNT})
        lines = [line for pv in body.get("pvs", [])[:LINE_COUNT] if (line := _line(board, pv))]
    except _NotStored:
        return CloudReference(status="not_found")
    except (httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
        logger.warning("Lichess cloud evaluation failed (%s)", type(exc).__name__)
        return CloudReference(status="unavailable")
    if not lines:
        return CloudReference(status="not_found")
    return CloudReference(status="found", depth=_number(body.get("depth")), lines=lines)


def _tablebase(client: httpx.Client, board: chess.Board) -> TablebaseReference:
    if chess.popcount(board.occupied) > TABLEBASE_MAX_PIECES or board.castling_rights:
        return TablebaseReference(status="not_applicable")
    try:
        body = _fetch(client, TABLEBASE_URL, {"fen": board.fen()})
        moves = []
        for item in body.get("moves", [])[:TABLEBASE_MOVES]:
            move = board.parse_uci(str(item["uci"]))
            # Lichess reports each move from the side that must answer it.
            theirs = _OUTCOMES.get(str(item.get("category")), "unclear")
            moves.append(TablebaseMove(
                san=board.san(move), uci=move.uci(), outcome=_OPPOSITE[theirs], dtz=_number(item.get("dtz")),
            ))
        outcome = _OUTCOMES.get(str(body.get("category")), "unclear")
    except _NotStored:
        return TablebaseReference(status="not_applicable")
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError) as exc:
        logger.warning("Lichess tablebase failed (%s)", type(exc).__name__)
        return TablebaseReference(status="unavailable")
    return TablebaseReference(status="found", outcome=outcome, dtz=_number(body.get("dtz")), moves=moves)


def look_up_position(fen: str, client: httpx.Client | None = None) -> PositionReference:
    """Raise ValueError for a position that is not legal standard chess."""
    board = chess.Board(fen)
    if not board.is_valid():
        raise ValueError("Illegal position")

    def run(http: httpx.Client) -> PositionReference:
        return PositionReference(fen=board.fen(), cloud=_cloud(http, board), tablebase=_tablebase(http, board))

    if client is not None:
        return run(client)
    with httpx.Client(timeout=8.0) as owned:
        return run(owned)
