"""Single-moment and full-game explanation endpoints."""

from __future__ import annotations

import asyncio
from contextlib import closing
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from backend.app.analysis.leaks import get_top_leak_descriptions
from backend.app.auth import check_rate_limit
from backend.app.db import (
    get_connection,
    get_critical_moment,
    get_critical_moments,
    get_game,
    get_user_settings,
)
from backend.app.dependencies import _active_user_id, _get_ephemeral_entry, _resolve_byok_headers
from backend.app.schemas import ExplainRequest, ExplainResponse
from backend.app.services.events import EmitEvent, worker_stream
from backend.app.services.explanations import CoachingContext, explain_one
from backend.app.services.move_coaching import explain_ordinary_move

router = APIRouter()


def _load_moments(
    request: Request, game_id: str, ply: int | None = None,
) -> tuple[CoachingContext, list[dict[str, Any]], dict[str, Any] | None]:
    state = request.app.state
    key, provider, model = _resolve_byok_headers(request)
    with closing(get_connection(state.db_path)) as conn:
        check_rate_limit(conn, request, "analyze", 20)
        uid = _active_user_id(request, conn)
        entry = _get_ephemeral_entry(request, game_id, uid)
        settings = get_user_settings(conn, user_id=uid)
        if entry is None:
            if get_game(conn, game_id, user_id=uid, enforce_scope=True) is None:
                raise HTTPException(404, f"Game '{game_id}' not found")
            if ply is None:
                rows = get_critical_moments(conn, game_id)
            else:
                moment = get_critical_moment(conn, game_id, ply)
                rows = [moment] if moment else []
            leaks = get_top_leak_descriptions(conn, limit=3, user_id=uid) if rows else []
        else:
            moments = entry["critical_moments"]
            rows = [moments[p] for p in sorted(moments) if ply is None or ply == p]
            leaks = []
    context = CoachingContext(
        state.db_path, uid, int(settings["user_elo"]), leaks, provider, model, key,
        state.key_vault, state.genai_client, state.openai_client,
        engine_sha256=state.stockfish_pool.engine_sha256,
    )
    return context, rows, entry


@router.post("/api/games/{game_id}/explain/{ply}", response_model=ExplainResponse)
async def explain_move(
    request: Request,
    game_id: str,
    ply: int,
    force_refresh: bool = Query(default=False),
    body: ExplainRequest | None = Body(default=None),
) -> ExplainResponse:
    context, rows, entry = _load_moments(request, game_id, ply)
    refresh = force_refresh or (body is not None and body.force_refresh)
    maia_calibration = body.maia_calibration if body is not None else None
    if not rows:
        state = request.app.state
        return await explain_ordinary_move(
            context, game_id, ply, pool=state.stockfish_pool, focused_profile=state.focused_profile,
            saved_cache=state.ordinary_coaching, entries=state.ephemeral_games, ephemeral=entry,
            refresh=refresh, calibration=maia_calibration, limiter=state.llm_limit,
        )
    if not rows[0].get("dossier_json"):
        raise HTTPException(400, f"Critical moment ply {ply} has no dossier. Analyze the game again.")
    async with request.app.state.llm_limit:
        return await asyncio.to_thread(
            explain_one,
            context,
            rows[0],
            refresh=refresh,
            endpoint="api.explain",
            ephemeral=entry,
            maia_calibration=maia_calibration,
        )


@router.post("/api/games/{game_id}/explain-stream")
async def explain_game_stream(
    request: Request,
    game_id: str,
    force_refresh: bool = Query(default=False),
) -> StreamingResponse:
    context, rows, entry = _load_moments(request, game_id)

    def explain_all(emit: EmitEvent) -> None:
        cost = 0.0
        count = 0
        for idx, row in enumerate(rows, start=1):
            if not row.get("dossier_json"):
                raise ValueError("Stored critical moment needs reanalysis")
            result = explain_one(
                context, row, refresh=force_refresh, endpoint="api.explain_stream", ephemeral=entry,
            )
            if not result.cached:
                count += 1
                if result.usage is not None:
                    cost = round(cost + result.usage.exact_cost_usd, 8)
            emit("moment_explained", {
                **result.model_dump(), "event": "moment_explained",
                "completed": idx, "total": len(rows),
            })
        emit("complete", {
            "event": "complete", "game_id": game_id, "explained_count": count,
            "total_request_cost_usd": cost, "cumulative_spend_usd": context.monthly_spend(),
        })

    return worker_stream(explain_all, request.app.state.sse_keepalive_seconds, request.app.state.llm_limit)
