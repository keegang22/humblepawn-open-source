"""Import public games, count saved ones and start analysis streams."""

from __future__ import annotations

from collections import Counter
from contextlib import closing
from pathlib import Path
from threading import Event

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from backend.app.analysis.leaks import get_top_leak_descriptions
from backend.app.auth import check_rate_limit
from backend.app.contracts.stats import (
    ArchiveSelection, ImportCounts, LichessImportRequest, SavedGameCounts,
)
from backend.app.db import get_connection, get_user_settings
from backend.app.dependencies import _active_user_id, _resolve_byok_headers
from backend.app.persistence import import_jobs
from backend.app.schemas import BatchImportRequest, PlatformScope, RangeSpec
from backend.app.services.analysis import AnalysisContext
from backend.app.services.archives import eligible, identity
from backend.app.services.batch_import import run_batch
from backend.app.services.events import EmitEvent, worker_stream
from backend.app.services.explanations import CoachingContext
from backend.app.services.import_jobs import run_job
from backend.app.services.saved_games import save_games, saved_ids, select_saved

router = APIRouter()


@router.post("/api/games/batch-import")
async def batch_import_games(
    request: Request,
    payload: BatchImportRequest,
) -> StreamingResponse:
    resolved_db: Path = request.app.state.db_path
    platform_scope: PlatformScope = payload.platform_scope or payload.source or "chesscom"
    chesscom_user = (
        payload.chesscom_username
        or (payload.username if platform_scope == "chesscom" else None)
        or ""
    ).strip()
    lichess_user = (
        payload.lichess_username
        or (payload.username if platform_scope == "lichess" else None)
        or ""
    ).strip()
    if platform_scope == "chesscom" and not chesscom_user and not payload.saved_only:
        raise HTTPException(status_code=400, detail="Chess.com username must not be empty")
    if platform_scope == "lichess" and not lichess_user and not payload.saved_only:
        raise HTTPException(status_code=400, detail="Lichess username must not be empty")
    if platform_scope == "combined" and not (chesscom_user or lichess_user or payload.saved_only):
        raise HTTPException(
            status_code=400,
            detail="Enter at least one Chess.com or Lichess username",
        )

    clean_username = (
        chesscom_user
        if platform_scope == "chesscom"
        else lichess_user
        if platform_scope == "lichess"
        else "+".join(u for u in (chesscom_user, lichess_user) if u)
    )
    range_spec = payload.range_spec or RangeSpec(
        mode="last_n", anchor="most_recent", start=1, end=payload.limit
    )
    if payload.analysis_mode == "ai" and (payload.limit > 200 or range_spec.mode == "all" or range_spec.end > 200):
        raise HTTPException(422, "Bulk imports require local analysis.")
    byok_key, byok_provider, byok_model = _resolve_byok_headers(request)
    if not request.headers.get("X-BYOK-Provider") and payload.provider is not None:
        byok_provider = payload.provider
    if byok_model is None and payload.model_id is not None:
        byok_model = payload.model_id

    state = request.app.state
    with closing(get_connection(resolved_db)) as conn:
        check_rate_limit(conn, request, "analyze", 20)
        uid = _active_user_id(request, conn)
        elo = int(get_user_settings(conn, user_id=uid)["user_elo"])
        coach = None
        if payload.analysis_mode == "ai":
            coach = CoachingContext(
                resolved_db, uid, elo, get_top_leak_descriptions(conn, limit=3, user_id=uid),
                byok_provider, byok_model, byok_key, state.key_vault, state.genai_client, state.openai_client,
                engine_sha256=state.stockfish_pool.engine_sha256,
            )

    context = AnalysisContext(
        resolved_db, state.stockfish_pool, state.maia_client,
        state.fast_profile, state.focused_profile, uid, elo,
        player_model_store=getattr(state, "player_model_store", None),
    )

    def batch(emit: EmitEvent) -> None:
        run_batch(context, payload, platform_scope, chesscom_user, lichess_user,
                  clean_username, range_spec, coach, emit)

    return worker_stream(batch, state.sse_keepalive_seconds, state.llm_limit if coach else None)


@router.post("/api/games/saved-counts", response_model=SavedGameCounts)
def saved_counts(request: Request, selection: ArchiveSelection) -> SavedGameCounts:
    with closing(get_connection(request.app.state.db_path)) as conn:
        rows = select_saved(conn, _active_user_id(request, conn), selection.platform_scope,
                            selection.time_controls, selection.from_date, selection.to_date)
    return SavedGameCounts(matching=len(rows), unanalyzed=sum(not row["analyzed"] for row in rows))


@router.post("/api/games/import-lichess", response_model=ImportCounts)
def import_lichess(request: Request, payload: LichessImportRequest) -> ImportCounts:
    """Save games the visitor's browser downloaded.

    Lichess limits requests by IP address, and the hosting provider's address is shared.
    Each record is parsed and checked, but its origin cannot be proven.
    """
    path = request.app.state.db_path
    with closing(get_connection(path)) as conn:
        check_rate_limit(conn, request, "lichess-import", 120)
        uid = _active_user_id(request, conn)
    selection = ArchiveSelection(task="import", lichess_username=payload.username, count=None,
                                 time_controls=["rapid", "blitz", "bullet", "classical"])
    batch, unsupported = [], 0
    for game in payload.games:
        row = game.model_dump(exclude_none=True)
        stamp = eligible("lichess", row, selection)
        if stamp:
            batch.append((stamp, identity("lichess", row), row))
        else:
            unsupported += 1
    results = save_games(path, uid, "lichess", payload.username, batch)
    outcomes = Counter(results.values())
    saved = saved_ids(path, uid, [key for key, outcome in results.items() if outcome != "failed"])
    return ImportCounts(imported=outcomes["imported"], skipped=outcomes["skipped"] + unsupported,
                        failed=outcomes["failed"],
                        game_ids={key.removeprefix("lichess:"): gid for key, gid in saved.items()})


@router.get("/api/games/archive-job")
def current_job(request: Request):
    path = request.app.state.db_path
    with closing(get_connection(path)) as conn:
        owner = _active_user_id(request, conn) or ""
    return import_jobs.current(path, owner)


@router.post("/api/games/archive-job/{job_id}/pause")
def pause_job(request: Request, job_id: str):
    path = request.app.state.db_path
    with closing(get_connection(path)) as conn:
        owner = _active_user_id(request, conn) or ""
    import_jobs.pause(path, owner, job_id)
    return {"pausing": True}


@router.delete("/api/games/archive-job/{job_id}")
def cancel_job(request: Request, job_id: str):
    path = request.app.state.db_path
    with closing(get_connection(path)) as conn:
        owner = _active_user_id(request, conn) or ""
    import_jobs.cancel(path, owner, job_id)
    return {"cancelled": True}


@router.post("/api/games/archive-job")
async def start_job(request: Request, selection: ArchiveSelection, job_id: str | None = None):
    state = request.app.state
    with closing(get_connection(state.db_path)) as conn:
        check_rate_limit(conn, request, "analyze", 20)
        uid = _active_user_id(request, conn)
        elo = int(get_user_settings(conn, user_id=uid)["user_elo"])
    lease = import_jobs.claim(state.db_path, uid or "", selection, job_id)
    if not lease:
        raise HTTPException(409, "An import already exists or is still pausing. Refresh and resume it.")
    context = AnalysisContext(state.db_path, state.stockfish_pool, state.maia_client,
                              state.fast_profile, state.focused_profile, uid, elo,
                              player_model_store=getattr(state, "player_model_store", None))
    stop = Event()

    def analyze(emit):
        emit("job", {"id": lease[0]})
        run_job(context, uid or "", selection, lease, stop, emit)

    return worker_stream(analyze, state.sse_keepalive_seconds, stop=stop)
