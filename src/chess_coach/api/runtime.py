"""Initialize verified local engines once per application, with safe failure codes."""

from __future__ import annotations

import threading
from functools import partial
from typing import Any

from ..audit.results import ResultCache
from ..config import Profile
from ..stockfish import StockfishPool
from ..stockfish.cached import CachedSearchPool
from .limits import STOCKFISH_WORKERS, engine_slot


def _failure(component: str, error: Exception) -> str:
    if isinstance(error, FileNotFoundError):
        return component + "_MISSING"
    if isinstance(error, ImportError):
        return component + "_DEPENDENCY_UNAVAILABLE"
    if isinstance(error, ValueError):
        return component + "_VALIDATION_FAILED"
    return component + "_INITIALIZATION_FAILED"


def _get_or_init_stockfish(app_state: Any) -> StockfishPool | None:
    with app_state.stockfish_init_lock:
        pool: StockfishPool | None = getattr(app_state, "stockfish_pool", None)
        if pool is None:
            try:
                pool = StockfishPool(pool_size=STOCKFISH_WORKERS)
            except (OSError, ImportError, ValueError, RuntimeError) as exc:
                app_state.stockfish_failure = _failure("STOCKFISH", exc)
                return None
            app_state.stockfish_pool = pool
        if not pool.ready:
            app_state.stockfish_failure = "STOCKFISH_NOT_RUNNING"
            return None
        app_state.stockfish_failure = None
        return pool


def request_pool(
    app_state: Any, pool: StockfishPool, *, cache: ResultCache | None = None,
    cancel: threading.Event | None = None, profile: Profile | None = None,
) -> CachedSearchPool:
    """Give one request the shared pool under the application's caps, cache and cancellation.

    A profile sets the hash size. A host short on memory can cap it with `stockfish_hash_limit_mb`.
    """
    limits = getattr(app_state, "engine_limits", None)
    size = None
    if profile is not None:
        size = min(profile.hash_mb, getattr(app_state, "stockfish_hash_limit_mb", None) or profile.hash_mb)
    return CachedSearchPool(
        pool, cache, slot=partial(engine_slot, limits, "stockfish", cancel), cancel=cancel, hash_mb=size,
    )
