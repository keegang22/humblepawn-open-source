"""Platform accounts, rating and spend preferences."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request

from backend.app.coach.router import DAILY_SPEND_CAP_USD, MONTHLY_SPEND_CAP_USD, get_spend_totals
from backend.app.db import get_connection, get_user_settings, upsert_user_settings
from backend.app.dependencies import _active_user_id
from backend.app.schemas import SettingsUpdateRequest, UserSettingsResponse

router = APIRouter()


@router.get("/api/settings", response_model=UserSettingsResponse)
def read_settings(request: Request) -> UserSettingsResponse:
    resolved_db: Path = request.app.state.db_path
    with closing(get_connection(resolved_db)) as conn:
        active_uid = _active_user_id(request, conn)
        settings = get_user_settings(conn, user_id=active_uid)
        daily_spend, monthly_spend = get_spend_totals(conn, user_id=active_uid)
    return UserSettingsResponse(
        chesscom_username=str(settings["chesscom_username"]),
        lichess_username=str(settings["lichess_username"]),
        target_elo_band=settings["target_elo_band"],  # type: ignore[arg-type]
        user_elo=int(settings["user_elo"]),
        daily_spend_usd=daily_spend,
        monthly_spend_usd=monthly_spend,
        daily_spend_cap_usd=DAILY_SPEND_CAP_USD,
        monthly_spend_cap_usd=MONTHLY_SPEND_CAP_USD,
    )


@router.post("/api/settings", response_model=UserSettingsResponse)
def update_settings(request: Request, payload: SettingsUpdateRequest) -> UserSettingsResponse:
    resolved_db: Path = request.app.state.db_path
    updates: dict[str, Any] = {}
    if "chesscom_username" in payload.model_fields_set:
        updates["chesscom_username"] = (payload.chesscom_username or "").strip()
    if "lichess_username" in payload.model_fields_set:
        updates["lichess_username"] = (payload.lichess_username or "").strip()
    if "target_elo_band" in payload.model_fields_set and payload.target_elo_band is not None:
        updates["target_elo_band"] = payload.target_elo_band
    if "user_elo" in payload.model_fields_set and payload.user_elo is not None:
        updates["user_elo"] = payload.user_elo

    with closing(get_connection(resolved_db)) as conn:
        active_uid = _active_user_id(request, conn)
        settings = upsert_user_settings(conn, updates, user_id=active_uid)
        conn.commit()
        daily_spend, monthly_spend = get_spend_totals(conn, user_id=active_uid)

    return UserSettingsResponse(
        chesscom_username=str(settings["chesscom_username"]),
        lichess_username=str(settings["lichess_username"]),
        target_elo_band=settings["target_elo_band"],  # type: ignore[arg-type]
        user_elo=int(settings["user_elo"]),
        daily_spend_usd=daily_spend,
        monthly_spend_usd=monthly_spend,
        daily_spend_cap_usd=DAILY_SPEND_CAP_USD,
        monthly_spend_cap_usd=MONTHLY_SPEND_CAP_USD,
    )
