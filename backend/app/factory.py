"""Build the API and own the lifetime of local engine workers."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
import httpx

from backend.app.auth import load_or_create_jwt_secret
from backend.app.config import APP_NAME, get_engine_execution_mode
from backend.app.crypto import KeyVault
from backend.app.db import init_db
from backend.app.engines.stockfish_pool import AnalysisProfile, StockfishPool
from backend.app.engines.submitted import NativeEngineUnavailable, NoNativeEngine
from backend.app.services.coaching_cache import OrdinaryCoachingCache
from backend.app.services.player_model import build_player_model_store
from backend.app.services.rebuilt_engine import RebuiltEngine
from backend.app.middleware import configure_middleware
from backend.app.static_host import mount_frontend

from backend.app.routes import (
    auth, wallet, system, settings, imports, batch, games, analysis,
    explanations, what_if, stats, drills, sparring, player_model, play_ai,
    engine_assets, key_check, reference,
)


def create_app(
    *,
    db_path: Path | str | None = None,
    stockfish_pool: StockfishPool | None = None,
    genai_client: Any | None = None,
    openai_client: Any | None = None,
    http_client: httpx.Client | None = None,
    fast_profile: AnalysisProfile | None = None,
    focused_profile: AnalysisProfile | None = None,
    frontend_dist_dir: Path | str | None = None,
    key_vault: KeyVault | None = None,
    jwt_secret: str | None = None,
    env_path: Path | str | None = None,
) -> FastAPI:
    """Create and configure the HumblePawn FastAPI application."""

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        resolved_db = await asyncio.to_thread(init_db, db_path)
        owns_pool = stockfish_pool is None
        mode = get_engine_execution_mode()
        if stockfish_pool is not None:
            pool = stockfish_pool
        else:
            try:
                pool = StockfishPool(db_path=resolved_db)
            except FileNotFoundError:
                if mode != "client_wasm":
                    raise
                pool = NoNativeEngine()
        resolved_vault = key_vault or KeyVault(env_path=env_path)
        resolved_jwt_secret = jwt_secret or load_or_create_jwt_secret(env_path=env_path)
        await asyncio.to_thread(pool.start)
        application.state.db_path = resolved_db
        application.state.stockfish_pool = pool
        application.state.genai_client = genai_client
        application.state.openai_client = openai_client
        application.state.http_client = http_client
        application.state.fast_profile = fast_profile
        application.state.focused_profile = focused_profile
        if os.environ.get("HUMBLEPAWN_ENGINE_MODE") == "stockfish-only":
            # Bound work on the fractional CPU. Both limits enter the evaluation cache key.
            application.state.fast_profile = fast_profile or AnalysisProfile.fast_pass(
                hash_mb=pool.hash_mb, nodes=50_000,
            )
            application.state.focused_profile = focused_profile or AnalysisProfile.focused_pass(
                hash_mb=pool.hash_mb,
            ).model_copy(update={"nodes": 150_000})
        application.state.key_vault = resolved_vault
        application.state.jwt_secret = resolved_jwt_secret
        application.state.argon2_limit = asyncio.Semaphore(2)
        application.state.llm_limit = asyncio.Semaphore(6)
        application.state.sse_keepalive_seconds = 15.0
        application.state.ephemeral_games = {}
        application.state.ordinary_coaching = OrdinaryCoachingCache()
        application.state.remote_previews = imports.RemotePreviews()
        application.state.analysis_jobs = {}
        player_model_store = await asyncio.to_thread(build_player_model_store, resolved_db)
        application.state.player_model_store = player_model_store
        # The verified engine panel needs a server engine, so a browser-engine image leaves it off.
        rebuilt_engine = None if isinstance(pool, NoNativeEngine) else RebuiltEngine.configured(pool)
        application.state.rebuilt_engine = rebuilt_engine
        try:
            yield
        finally:
            if rebuilt_engine is not None:
                await rebuilt_engine.close()
            if player_model_store is not None:
                player_model_store.close()
            pending = [job["task"] for job in application.state.analysis_jobs.values()
                       if "task" in job and not job["task"].done()]
            if pending:
                await asyncio.gather(*pending)
            if owns_pool:
                await asyncio.to_thread(pool.close)

    application = FastAPI(title=f"{APP_NAME} API", version="1.0.0", lifespan=lifespan)
    configure_middleware(application)

    @application.exception_handler(NativeEngineUnavailable)
    async def native_engine_missing(request: Request, exc: NativeEngineUnavailable) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": str(exc)})
    for route_module in (
        auth, wallet, system, settings, imports, batch, games, analysis,
        explanations, what_if, stats, drills, sparring, player_model, play_ai,
        engine_assets, key_check, reference,
    ):
        application.include_router(route_module.router)
    mount_frontend(application, frontend_dist_dir)
    return application
