"""Account-scoped game filters and analysis cost estimates."""

from __future__ import annotations

import asyncio
from contextlib import closing
from datetime import date
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
import httpx

from backend.app.analysis.leaks import compute_leaks_analytics
from backend.app.db import get_connection, get_user_settings, usage_by_model
from backend.app.dependencies import _active_user_id
from backend.app.importers import LichessUserNotFoundError, count_games_for_scope
from backend.app.pricing import TokenCountUnavailable
from backend.app.services.estimates import estimate
from backend.app.schemas import (
    LeaksAnalyticsResponse,
    ModelUsage,
    PlatformScope,
    RangeAnchor,
    RangeMode,
    RangeSpec,
    StatsEstimateRequest,
    StatsEstimateResponse,
    TimeControlCategory,
)

router = APIRouter()


@router.get("/api/analytics/leaks", response_model=LeaksAnalyticsResponse)
def get_leaks_analytics(
    request: Request,
    platform_scope: PlatformScope = Query(default="combined"),
    time_controls: str | None = Query(default=None),
    range_mode: RangeMode = Query(default="all"),
    range_anchor: RangeAnchor = Query(default="most_recent"),
    range_start: int = Query(default=1, ge=1),
    range_end: int = Query(default=20, ge=1),
    from_date: date | None = None,
    to_date: date | None = None,
) -> LeaksAnalyticsResponse:
    resolved_db: Path = request.app.state.db_path
    parsed_tcs: list[TimeControlCategory] | None = None
    if time_controls:
        valid_tcs = {"rapid", "blitz", "bullet", "classical"}
        parsed_tcs = [
            tc.strip().lower()  # type: ignore[misc]
            for tc in time_controls.split(",")
            if tc.strip().lower() in valid_tcs
        ]
    if from_date and to_date and to_date < from_date:
        raise HTTPException(422, "End date must be on or after start date")
    range_spec = RangeSpec(
        from_date=from_date,
        to_date=to_date,
        mode=range_mode,
        anchor=range_anchor,
        start=range_start,
        end=max(range_start, range_end),
    )
    with closing(get_connection(resolved_db)) as conn:
        active_uid = _active_user_id(request, conn)
        usage = [ModelUsage.model_validate(row) for row in usage_by_model(
            conn, active_uid, from_date, to_date,
        )]
        stats = compute_leaks_analytics(
            conn,
            user_id=active_uid,
            platform_scope=platform_scope,
            time_controls=parsed_tcs,
            range_spec=range_spec,
        )
        return stats.model_copy(update={"model_usage": usage})


@router.post("/api/stats/estimate", response_model=StatsEstimateResponse)
async def estimate_stats_cost(
    request: Request,
    payload: StatsEstimateRequest,
) -> StatsEstimateResponse:
    resolved_db: Path = request.app.state.db_path
    with closing(get_connection(resolved_db)) as conn:
        active_uid = _active_user_id(request, conn)
        user_elo = int(get_user_settings(conn, user_id=active_uid)["user_elo"])

    chesscom_user = (payload.chesscom_username or "").strip()
    lichess_user = (payload.lichess_username or "").strip()

    has_target = (
        (payload.platform_scope == "chesscom" and bool(chesscom_user))
        or (payload.platform_scope == "lichess" and bool(lichess_user))
        or (payload.platform_scope == "combined" and (bool(chesscom_user) or bool(lichess_user)))
    )

    if payload.known_game_count is not None:
        matching_games = payload.known_game_count
        total_available = payload.known_game_count
    elif payload.refresh_remote and has_target:
        try:
            matching_games, total_available = await asyncio.to_thread(
                count_games_for_scope,
                client=request.app.state.http_client,
                platform_scope=payload.platform_scope,
                chesscom_username=chesscom_user or None,
                lichess_username=lichess_user or None,
                time_controls=payload.time_controls,
                range_spec=payload.range_spec,
            )
        except LichessUserNotFoundError as exc:
            raise HTTPException(
                status_code=404,
                detail=f"Player '{lichess_user}' was not found on Lichess.",
            ) from exc
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 429:
                raise HTTPException(
                    status_code=429,
                    detail="Rate-limited by the chess platform. Please wait a moment and try again.",
                ) from exc
            raise HTTPException(
                status_code=502,
                detail=f"The chess platform API returned status {exc.response.status_code}.",
            ) from exc
        except httpx.RequestError:
            raise HTTPException(
                status_code=503,
                detail="Could not reach the chess platforms right now. Check your network connection.",
            ) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail="Failed to query platform game count.",
            ) from exc
    else:
        matching_games = 0
        total_available = 0

    try:
        return await asyncio.to_thread(
            estimate, payload, db_path=resolved_db, user_id=active_uid, elo=user_elo,
            matching_games=matching_games, total_available=total_available,
        )
    except TokenCountUnavailable as exc:
        raise HTTPException(503, "The local token counter is unavailable.") from exc
    except ValueError as exc:
        raise HTTPException(422, "The selected model has no matching provider rate.") from exc
