"""Lichess reference lookups, asked for by the player in Analysis."""

from __future__ import annotations

from contextlib import closing

from fastapi import APIRouter, HTTPException, Request

from backend.app.auth import check_rate_limit
from backend.app.db import get_connection
from backend.app.schemas import PositionReference, ReferenceRequest
from backend.app.services.reference import look_up_position

router = APIRouter()
RATE_LIMIT = 20


@router.post("/api/reference", response_model=PositionReference)
def position_reference(request: Request, payload: ReferenceRequest) -> PositionReference:
    with closing(get_connection(request.app.state.db_path)) as conn:
        check_rate_limit(conn, request, "reference", RATE_LIMIT)
    try:
        return look_up_position(payload.fen, client=request.app.state.http_client)
    except ValueError as exc:
        raise HTTPException(400, "That is not a legal chess position.") from exc
