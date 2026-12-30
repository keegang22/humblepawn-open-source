"""Direct, queued and resumable game analysis."""

from __future__ import annotations

import asyncio
from contextlib import closing
from dataclasses import replace
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from backend.app.auth import check_rate_limit
from backend.app.config import get_engine_execution_mode
from backend.app.engines.stockfish_pool import InvalidMoveError, InvalidPositionError
from backend.app.engines.submitted import SubmittedEvaluations
from backend.app.db import get_connection, get_game, get_user_settings
from backend.app.dependencies import _active_user_id, _get_ephemeral_entry
from backend.app.importers import parse_pgn
from backend.app.schemas import (
    AnalyzeCompleteEvent,
    BuildDossiersRequest,
    AnalyzeGameRequest,
    AnalyzeJobStartResponse,
    AnalyzeJobStatusResponse,
    ImportedGame,
)
from backend.app.services.analysis import AnalysisContext, run_analysis
from backend.app.services.analysis_jobs import progress_event, replay, start_job
from backend.app.services.events import EmitEvent, sse_response, worker_stream
from backend.app.services.rebuilt_engine import EngineUnavailable, RebuiltEngine, WebsiteEngineAnalysis

router = APIRouter()


class EngineMoveRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    game_id: str = Field(min_length=1, max_length=512)
    ply: int = Field(ge=1)


def analysis_context(request: Request, user_id: str | None, user_elo: int) -> AnalysisContext:
    state = request.app.state
    return AnalysisContext(
        state.db_path, state.stockfish_pool,
        state.fast_profile, state.focused_profile, user_id, user_elo,
        player_model_store=getattr(state, "player_model_store", None),
    )


def _owned_game(request: Request, conn: Any, game_id: str, owner: str | None) -> tuple[dict, dict | None]:
    entry = _get_ephemeral_entry(request, game_id, owner)
    if entry is not None:
        return entry["game"], entry
    game = get_game(conn, game_id, user_id=owner, enforce_scope=True)
    if game is None:
        raise HTTPException(status_code=404, detail=f"Game '{game_id}' not found")
    return game, None


def _load_game(
    request: Request, game_id: str,
) -> tuple[AnalysisContext, ImportedGame, dict[str, Any] | None]:
    resolved_db = request.app.state.db_path
    with closing(get_connection(resolved_db)) as conn:
        check_rate_limit(conn, request, "analyze", 20)
        active_uid = _active_user_id(request, conn)
        game, ephemeral_entry = _owned_game(request, conn, game_id, active_uid)
        settings = get_user_settings(conn, user_id=active_uid)

    parsed_game = parse_pgn(
        game["pgn"],
        source=game["source"],
        user_color=game["user_color"],
        game_id=game_id,
        opening_eco=game["opening_eco"],
        opening_name=game["opening_name"],
    )
    return analysis_context(request, active_uid, int(settings["user_elo"])), parsed_game, ephemeral_entry


@router.get("/api/engine-analysis/status")
def engine_analysis_status(request: Request) -> dict[str, bool]:
    return {"enabled": request.app.state.rebuilt_engine is not None}


def _engine_game_pgn(request: Request, game_id: str) -> str:
    with closing(get_connection(request.app.state.db_path)) as conn:
        check_rate_limit(conn, request, "engine-analysis", 20)
        owner = _active_user_id(request, conn)
        try:
            game, _ = _owned_game(request, conn, game_id, owner)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            raise HTTPException(status_code=404, detail="Game not found.") from None
    return game["pgn"]


@router.post("/api/engine-analysis", response_model=WebsiteEngineAnalysis)
async def analyze_engine_move(request: Request, payload: EngineMoveRequest) -> WebsiteEngineAnalysis:
    engine: RebuiltEngine | None = request.app.state.rebuilt_engine
    if engine is None:
        raise HTTPException(status_code=503, detail="Verified engine analysis is unavailable.")
    try:
        pgn = await asyncio.to_thread(_engine_game_pgn, request, payload.game_id)
        return await engine.analyze(pgn, payload.game_id, payload.ply)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except EngineUnavailable:
        raise HTTPException(status_code=503, detail="Verified engine analysis is temporarily unavailable.") from None


@router.post("/api/games/{game_id}/build-dossiers", response_model=AnalyzeCompleteEvent)
async def build_dossiers(request: Request, game_id: str, payload: BuildDossiersRequest) -> AnalyzeCompleteEvent:
    """Run the normal two-pass dossier pipeline on browser-evaluated lines."""
    if get_engine_execution_mode() != "client_wasm":
        raise HTTPException(409, "This server analyzes with its own engine.")
    context, game, entry = _load_game(request, game_id)

    def build() -> AnalyzeCompleteEvent:
        submitted = SubmittedEvaluations(payload.evaluations)
        return run_analysis(replace(context, pool=submitted, fast_profile=None, focused_profile=None), game, entry)

    try:
        return await asyncio.to_thread(build)
    except (InvalidPositionError, InvalidMoveError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/api/games/{game_id}/analyze")
async def analyze_game_sse(request: Request, game_id: str) -> StreamingResponse:
    context, game, entry = _load_game(request, game_id)

    def analyze(emit: EmitEvent) -> None:
        def progress(event: str, completed: int, total: int) -> None:
            emit(event, progress_event(game_id, event, completed, total).model_dump())

        result = run_analysis(context, game, entry, progress)
        emit("complete", result.model_dump())

    return worker_stream(analyze, request.app.state.sse_keepalive_seconds)


@router.post("/api/analyze/game", response_model=AnalyzeJobStartResponse, status_code=202)
async def start_analyze_game_job(
    request: Request,
    payload: AnalyzeGameRequest,
) -> AnalyzeJobStartResponse:
    context, game, entry = _load_game(request, payload.game_id)
    return start_job(request.app.state.analysis_jobs, context, game, entry)


def _owned_job(request: Request, job_id: str) -> dict[str, Any]:
    with closing(get_connection(request.app.state.db_path)) as conn:
        active_uid = _active_user_id(request, conn)
    job = request.app.state.analysis_jobs.get(job_id)
    if job is None or job.get("owner_user_id") != active_uid:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    return job


@router.get("/api/jobs/{job_id}/stream")
async def stream_analysis_job(request: Request, job_id: str) -> StreamingResponse:
    job = _owned_job(request, job_id)
    return sse_response(replay(job, request.app.state.sse_keepalive_seconds))


@router.get("/api/jobs/{job_id}/status", response_model=AnalyzeJobStatusResponse)
def get_analysis_job_status(request: Request, job_id: str) -> AnalyzeJobStatusResponse:
    job = _owned_job(request, job_id)
    return AnalyzeJobStatusResponse(
        job_id=job["job_id"],
        game_id=job["game_id"],
        status=job["status"],
        event=job["event"],
        completed=job["completed"],
        total=job["total"],
        percent=job["percent"],
        result=job["result"],
        detail=job["detail"],
    )
