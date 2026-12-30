"""Private, single-position ASGI service for the memory-limited website."""

import logging
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager, ExitStack, closing
from types import SimpleNamespace

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import FastAPI, HTTPException, Request

from ..audit import AuditStore, IsolatedCacheRegistry
from ..audit.results import ResultCache
from ..config import load_settings
from ..stockfish import StockfishPool, resolve_verified_stockfish_binary
from .authorization import EngineAuthorization
from .responses import PositionResponse
from .routes_analysis import AnalyzePositionRequest, _analyze_position_sync

logger = logging.getLogger(__name__)
_SLOT_UNAVAILABLE = frozenset({"Stockfish process slot busy", "Stockfish startup cooling down"})


def create_position_service(
    public_key: Ed25519PublicKey,
    reserve_slot: Callable[[], AbstractContextManager[None]],
    *,
    hash_mb: int = 64,
) -> FastAPI:
    if isinstance(hash_mb, bool) or not isinstance(hash_mb, int) or hash_mb < 1:
        raise ValueError("hash_mb must be >= 1")
    resolve_verified_stockfish_binary()
    settings = load_settings()
    service = FastAPI(openapi_url=None)
    service.state.access_public_key = public_key
    service.add_middleware(EngineAuthorization)
    busy = threading.Lock()
    # Memory only and small: this host is short on memory and its disk is temporary.
    result_cache = ResultCache(IsolatedCacheRegistry(max_entries_per_namespace=128))

    @service.post("/v1/analyze/position", response_model=PositionResponse)
    def position(req: AnalyzePositionRequest, request: Request):
        if (not req.stockfish_enabled or req.profile_name != "fast"
                or req.selector_provider != "deterministic" or len(req.moves_uci) > 512):
            raise HTTPException(422, "Unsupported website analysis request")
        # Hold the slot inside the worker even if the requesting browser disconnects.
        if not busy.acquire(blocking=False):
            raise HTTPException(503, "Position analysis busy")
        try:
            with ExitStack() as stack:
                try:
                    stack.enter_context(reserve_slot())
                except RuntimeError as exc:
                    if str(exc) in _SLOT_UNAVAILABLE:
                        raise HTTPException(503, str(exc)) from None
                    logger.warning("Embedded Stockfish slot reservation failed (%s)", type(exc).__name__)
                    raise
                try:
                    with StockfishPool(pool_size=1, hash_mb=hash_mb) as pool, closing(AuditStore()) as audit:
                        state = SimpleNamespace(
                            settings=settings, stockfish_init_lock=threading.Lock(),
                            stockfish_pool=pool, stockfish_hash_limit_mb=hash_mb, audit_store=audit, result_cache=result_cache,
                        )
                        return _analyze_position_sync(
                            req, state, node_cap=900_000, request_id=request.state.request_id,
                        )
                except Exception as exc:
                    logger.warning("Embedded position analysis failed (%s)", type(exc).__name__)
                    raise
        finally:
            busy.release()

    return service
