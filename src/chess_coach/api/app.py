"""Chess Coach Engine FastAPI application."""

from __future__ import annotations

import asyncio
import os
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError, ResponseValidationError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

from ..audit import AuditStore, IsolatedCacheRegistry
from ..audit.results import ResultCache
from ..comm_plan.provider_selection import ProviderSelection
from ..config import load_settings, verify_local
from ..contracts.audit import StructuredError
from ..contracts.epistemic import SCHEMA_VERSION
from ..exact import local_tablebase
from ..player_model import PlayerModelStore
from .authorization import EngineAuthorization, access_key
from .limits import MAX_RUNNING_GAMES, EngineLimits
from .redaction import install_redaction
from .responses import ErrorEnvelope, JobError, NotFoundEnvelope
from .routes_analysis import router as analysis_router
from .routes_education import router as education_router
from .routes_jobs import JobManager, router as jobs_router
from .routes_oracles import router as oracles_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    install_redaction()
    app.state.settings = load_settings()
    app.state.verified_assets = verify_local()
    app.state.access_public_key = access_key(os.environ.get("ENGINE_ACCESS_PUBLIC_KEY"))
    app.state.erasure_public_key = os.environ.get("ENGINE_ERASURE_PUBLIC_KEY")
    app.state.job_manager = JobManager()
    app.state.cache_registry = IsolatedCacheRegistry()
    app.state.audit_store = AuditStore()
    app.state.result_cache = ResultCache(app.state.cache_registry, app.state.audit_store)
    app.state.provider_selection = ProviderSelection.configured(app.state.settings.providers)
    try:
        app.state.player_model_store = PlayerModelStore()
    except (OSError, sqlite3.Error):
        # Account writes must fail closed. Ephemeral analysis does not need an account store.
        app.state.player_model_store = None
    app.state.exercise_sessions = {}
    app.state.exercise_session_creations = {}
    app.state.session_lock = threading.Lock()
    app.state.tablebase = local_tablebase(cache=app.state.cache_registry.syzygy)
    app.state.engine_limits = EngineLimits(asyncio.get_running_loop())
    app.state.game_executor = ThreadPoolExecutor(MAX_RUNNING_GAMES, thread_name_prefix="game-analysis")
    app.state.stockfish_init_lock = threading.Lock()
    app.state.maia_init_lock = threading.Lock()
    app.state.stockfish_pool = None
    app.state.maia3_engine = None
    try:
        yield
    finally:
        app.state.access_public_key = None
        app.state.job_manager.close()
        app.state.engine_limits.close()
        # Cancelled games stop promptly. Let them leave before their engines close,
        # without blocking the loop that hands out engine slots.
        await asyncio.to_thread(app.state.game_executor.shutdown, cancel_futures=True)
        app.state.exercise_sessions.clear()
        app.state.exercise_session_creations.clear()
        app.state.tablebase.close()
        pool = getattr(app.state, "stockfish_pool", None)
        if pool is not None:
            pool.close()
        audit_store = getattr(app.state, "audit_store", None)
        if audit_store is not None:
            audit_store.close()
        player_store = getattr(app.state, "player_model_store", None)
        if player_store is not None:
            player_store.close()


def _error(request, status, code, message, headers=None):
    payload = ErrorEnvelope(detail=StructuredError(code=code, detail=message, request_id=request.state.request_id))
    return JSONResponse(payload.model_dump(mode="json"), status, headers)


async def _validation_error(request: Request, exc: RequestValidationError):
    return _error(request, 422, "INVALID_REQUEST", "Request body or parameters failed validation")


async def _response_error(request: Request, exc: ResponseValidationError):
    return _error(request, 500, "INVALID_RESPONSE", "Engine response failed validation")


async def _http_error(request: Request, exc: HTTPException):
    data = exc.detail if isinstance(exc.detail, dict) else {"detail": exc.detail}
    code = data.get("code", f"HTTP_{exc.status_code}")
    message = data.get("detail") or "Request could not be completed"
    if exc.status_code == 404:
        # Unknown and inaccessible resources have identical response bodies.
        # The middleware still correlates each response through X-Request-Id.
        payload = NotFoundEnvelope(detail=JobError(code=code, detail=message))
        return JSONResponse(payload.model_dump(mode="json"), 404, exc.headers)
    return _error(
        request, exc.status_code, code, message, exc.headers,
    )


def create_app() -> FastAPI:
    service = FastAPI(
        title="Chess Coach Engine", version=SCHEMA_VERSION, lifespan=lifespan,
        responses={
            **{code: {"model": ErrorEnvelope} for code in (400, 401, 403, 422, 429, 500, 503)},
            404: {"model": NotFoundEnvelope},
        },
    )
    service.add_middleware(EngineAuthorization)
    service.add_exception_handler(HTTPException, _http_error)
    service.add_exception_handler(RequestValidationError, _validation_error)
    service.add_exception_handler(ResponseValidationError, _response_error)
    service.include_router(jobs_router)
    service.include_router(analysis_router)
    service.include_router(oracles_router)
    service.include_router(education_router)
    service.openapi()["security"] = [{"HTTPBearer": []}]
    return service


app = create_app()
