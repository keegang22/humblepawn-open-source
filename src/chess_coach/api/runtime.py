"""Initialize verified local engines once per application, with safe failure codes."""

from __future__ import annotations

import os
import threading
from functools import partial
from typing import TYPE_CHECKING, Any

from ..audit.results import ResultCache
from ..stockfish import StockfishPool
from ..stockfish.cached import CachedSearchPool
from .limits import STOCKFISH_WORKERS, engine_slot

if TYPE_CHECKING:
    from ..maia import Maia3Engine


def unavailable_maia_result(app_state: Any, history_id: str) -> dict[str, Any]:
    """No HumanPolicy can be attested without a loaded checkpoint."""
    return {
        "status": "UNAVAILABLE",
        "reason": app_state.maia_failure or "MAIA3_UNAVAILABLE",
        "history_id": history_id,
        "checkpoint_sha256": None,
        "raw_legal_probs": {},
        "raw_legal_log_probs": {},
        "calibrated_legal_probs": None,
        "temperature_adjusted_probs": None,
        "sampled_move_uci": None,
        "value_head_wdl": None,
    }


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
    cancel: threading.Event | None = None,
) -> CachedSearchPool:
    """Give one request the shared pool under the application's caps, cache and cancellation."""
    limits = getattr(app_state, "engine_limits", None)
    return CachedSearchPool(pool, cache, slot=partial(engine_slot, limits, "stockfish", cancel), cancel=cancel)


def _get_or_init_maia(app_state: Any) -> Maia3Engine | None:
    with app_state.maia_init_lock:
        engine: Maia3Engine | None = getattr(app_state, "maia3_engine", None)
        if engine is None:
            model = os.environ.get("ENGINE_MAIA_MODEL", "maia3-5m")
            device = os.environ.get("ENGINE_MAIA_DEVICE", "cpu")
            if model not in {"maia3-5m", "maia3-23m", "maia3-79m"} or device not in {"cpu", "cuda"}:
                app_state.maia_failure = "MAIA3_INVALID_CONFIGURATION"
                return None
            try:
                from ..maia import Maia3Engine

                if device == "cuda":
                    import torch
                    if not torch.cuda.is_available():
                        app_state.maia_failure = "MAIA3_DEVICE_UNAVAILABLE"
                        return None
                engine = Maia3Engine(model, device=device)
            except (OSError, ImportError, ValueError, RuntimeError, KeyError) as exc:
                app_state.maia_failure = _failure("MAIA3", exc)
                return None
            app_state.maia3_engine = engine
        if not engine.available:
            app_state.maia_failure = "MAIA3_NOT_LOADED"
            return None
        app_state.maia_failure = None
        return engine
