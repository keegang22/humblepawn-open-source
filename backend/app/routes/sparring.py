"""Bot registry and local sparring endpoints."""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from backend.app.auth import check_rate_limit
from backend.app.config import get_engine_execution_mode
from backend.app.db import advance_match, get_connection, start_match
from backend.app.dependencies import _active_user_id
from backend.app.engines.stockfish_pool import (
    InvalidMoveError,
    InvalidPositionError,
    StockfishPool,
)
from backend.app.engines.submitted import SubmittedEvaluations
from backend.app.schemas import (
    CoachRegistryEntry,
    MatchRevision,
    SavedMatch,
    SparringMoveRequest,
    SparringMoveResponse,
    SparringStartRequest,
    SparringStartResponse,
    SparringTurnRequest,
)
from backend.app.services.matches import load_saved_match, previous_turn
from backend.app.sparring import handle_sparring_move, load_coaches, start_sparring_session

router = APIRouter()
STALE_MATCH = "The saved match has changed. Reopen Play AI to load the latest position."


def _load(conn: sqlite3.Connection, owner: str | None) -> SavedMatch | None:
    try:
        return load_saved_match(conn, owner)
    except ValueError as exc:
        raise HTTPException(409, "The saved match failed validation.") from exc


def _current(conn: sqlite3.Connection, owner: str | None, expected: MatchRevision) -> SavedMatch:
    saved = _load(conn, owner)
    if (saved is None or saved.session_id != expected.session_id
            or saved.revision != expected.revision):
        raise HTTPException(409, STALE_MATCH)
    return saved


@router.get("/api/sparring/current")
def current_match(request: Request) -> SavedMatch | None:
    with closing(get_connection(request.app.state.db_path)) as conn:
        return _load(conn, _active_user_id(request, conn))


@router.post("/api/sparring/undo")
def undo_turn(request: Request, payload: MatchRevision) -> SavedMatch:
    with closing(get_connection(request.app.state.db_path)) as conn, conn:
        owner = _active_user_id(request, conn)
        try:
            restored = previous_turn(_current(conn, owner, payload))
        except (InvalidMoveError, InvalidPositionError) as exc:
            raise HTTPException(400, str(exc)) from exc
        if not advance_match(conn, owner, restored):
            raise HTTPException(409, STALE_MATCH)
        return restored


@router.get("/api/coaches", response_model=list[CoachRegistryEntry])
def coaches_registry() -> list[CoachRegistryEntry]:
    return load_coaches()


@router.post("/api/sparring/start", response_model=SparringStartResponse)
async def sparring_start(
    request: Request,
    payload: SparringStartRequest,
) -> SparringStartResponse:
    resolved_db: Path = request.app.state.db_path
    pool: StockfishPool = request.app.state.stockfish_pool
    with closing(get_connection(resolved_db)) as conn:
        active_uid = _active_user_id(request, conn)
    try:
        result = await asyncio.to_thread(
            start_sparring_session,
            payload,
            db_path=resolved_db,
            stockfish_pool=pool,
            user_id=active_uid,
        )
        if payload.save_match and not result.awaiting_client_reply:
            clean_settings = payload.model_copy(update={
                "defer_bot_move": False,
                "bot_move_uci": None,
                "bot_move_source": None,
            })
            with closing(get_connection(resolved_db)) as conn, conn:
                start_match(conn, active_uid, SavedMatch(
                    session_id=result.session_id, revision=0, position=result, settings=clean_settings,
                ))
        return result
    except (InvalidPositionError, InvalidMoveError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/sparring/move", response_model=SparringMoveResponse)
async def sparring_move(
    request: Request,
    payload: SparringMoveRequest,
) -> SparringMoveResponse:
    return await _play_turn(request, payload, request.app.state.stockfish_pool)


@router.post("/api/play-ai/turn", response_model=SparringMoveResponse)
async def play_ai_turn(request: Request, payload: SparringTurnRequest) -> SparringMoveResponse:
    """A turn whose take-back check uses browser-evaluated lines, with no native engine."""
    if get_engine_execution_mode() != "client_wasm":
        raise HTTPException(409, "This server checks moves with its own engine.")
    if payload.bot_move_uci is None and not payload.defer_bot_move:
        raise HTTPException(422, "The browser engine must supply the reply.")
    with closing(get_connection(request.app.state.db_path)) as conn:
        check_rate_limit(conn, request, "play-turn", 120)
    try:
        submitted = SubmittedEvaluations(payload.evaluations)
    except (InvalidPositionError, InvalidMoveError) as exc:
        raise HTTPException(422, str(exc)) from exc
    move = SparringMoveRequest.model_validate(payload.model_dump(exclude={"evaluations"}))
    return await _play_turn(request, move, submitted)


async def _play_turn(request: Request, payload: SparringMoveRequest, pool: StockfishPool) -> SparringMoveResponse:
    resolved_db: Path = request.app.state.db_path
    client = getattr(request.app.state, "genai_client", None)
    with closing(get_connection(resolved_db)) as conn:
        active_uid = _active_user_id(request, conn)
        saved = _current(conn, active_uid, payload.match) if payload.match else None
        if saved is not None and (
            saved.position.game_over or saved.position.fen != payload.fen
            or saved.position.moves_uci != payload.moves_uci or saved.settings.coach_id != payload.coach_id
            or saved.settings.user_color != payload.user_color or saved.settings.bot_elo != payload.bot_elo
        ):
            raise HTTPException(409, STALE_MATCH)
    try:
        result = await asyncio.to_thread(
            handle_sparring_move,
            payload,
            db_path=resolved_db,
            stockfish_pool=pool,
            genai_client=client,
            user_id=active_uid,
        )
        if saved is not None and not result.take_back_triggered and not result.awaiting_client_reply:
            options = saved.settings.model_copy(update={
                "live_take_back_coach": payload.live_take_back_coach,
                "target_weakest_openings": payload.target_weakest_openings,
                "token_cap": payload.token_cap, "zero_personality": payload.zero_personality,
                "speak_to_me": payload.speak_to_me, "context_window_tokens": payload.context_window_tokens,
                "engine_choice": payload.engine_choice if payload.engine_choice is not None else saved.settings.engine_choice,
            })
            updated = saved.model_copy(update={
                "revision": saved.revision + 1, "position": result, "settings": options,
            })
            with closing(get_connection(resolved_db)) as conn, conn:
                if not advance_match(conn, active_uid, updated):
                    raise HTTPException(409, STALE_MATCH)
        return result
    except (InvalidPositionError, InvalidMoveError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
