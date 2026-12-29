"""Authenticated opt-in longitudinal player model endpoints (M7)."""

from __future__ import annotations

from contextlib import closing
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from backend.app.auth import check_rate_limit, require_current_user
from backend.app.db import get_connection
from backend.app.services.player_model import (
    LongitudinalConsentRequest,
    PlayerModelEraseResponse,
    PlayerModelResponse,
    player_model_snapshot,
)

router = APIRouter()


def _require_store(request: Request) -> Any:
    store = getattr(request.app.state, "player_model_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="Longitudinal player model is unavailable.")
    return store


@router.get("/api/player-model", response_model=PlayerModelResponse)
def get_player_model(request: Request) -> PlayerModelResponse:
    store = _require_store(request)
    with closing(get_connection(request.app.state.db_path)) as conn:
        user = require_current_user(request, conn)
        uid = str(user["user_id"])
    return player_model_snapshot(store, uid)


@router.put("/api/player-model/consent", response_model=PlayerModelResponse)
def update_player_model_consent(
    request: Request,
    payload: LongitudinalConsentRequest,
) -> PlayerModelResponse:
    store = _require_store(request)
    with closing(get_connection(request.app.state.db_path)) as conn:
        check_rate_limit(conn, request, "player-model", 30)
        user = require_current_user(request, conn)
        uid = str(user["user_id"])
    store.for_account(uid).set_consent(uid, payload.longitudinal_consent)
    return player_model_snapshot(store, uid)


@router.delete("/api/player-model", response_model=PlayerModelEraseResponse)
def erase_player_model(request: Request) -> PlayerModelEraseResponse:
    store = _require_store(request)
    with closing(get_connection(request.app.state.db_path)) as conn:
        check_rate_limit(conn, request, "player-model", 30)
        user = require_current_user(request, conn)
        uid = str(user["user_id"])
    deleted = int(store.for_account(uid).delete_player(uid))
    return PlayerModelEraseResponse(deleted_records=deleted, erased=True)
