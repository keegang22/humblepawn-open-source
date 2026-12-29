"""Application-wide concurrency caps for Stockfish, Maia-3 and paid selectors (Section 2).

Orchestration runs in worker threads and reaches an engine many times per request. Each
engine call takes its own slot, so a long game review shares the engine with other
requests instead of holding it until the review ends.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from typing import Literal

from ..stockfish import SearchCancelled

EngineName = Literal["stockfish", "maia3", "llm"]
STOCKFISH_WORKERS = 1
CAPACITIES: Mapping[EngineName, int] = {"stockfish": STOCKFISH_WORKERS, "maia3": 1, "llm": 4}
# Games beyond this wait as QUEUED without occupying a server thread.
MAX_RUNNING_GAMES = 4
_POLL_SECONDS = 0.05


class EngineShutdown(RuntimeError):
    """The application stopped while this work waited for an engine."""


class _Claim:
    """Settles who owns a slot when it is granted just as the waiter gives up."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._granted = threading.Event()
        self._abandoned = False

    def grant(self) -> bool:
        with self._lock:
            if self._abandoned:
                return False
            self._granted.set()
            return True

    def abandon(self) -> bool:
        """Return whether the slot had already been granted and so must be released."""
        with self._lock:
            self._abandoned = True
            return self._granted.is_set()

    def wait(self, timeout: float) -> bool:
        return self._granted.wait(timeout)


class EngineLimits:
    """asyncio semaphores on the server's loop, usable from its worker threads."""

    def __init__(
        self, loop: asyncio.AbstractEventLoop, capacities: Mapping[EngineName, int] = CAPACITIES,
    ) -> None:
        self._loop = loop
        self._semaphores = {name: asyncio.Semaphore(count) for name, count in capacities.items()}
        self._closed = threading.Event()

    def close(self) -> None:
        self._closed.set()

    async def _acquire(self, name: EngineName, claim: _Claim) -> None:
        semaphore = self._semaphores[name]
        await semaphore.acquire()
        if not claim.grant():
            semaphore.release()

    def _release(self, name: EngineName) -> None:
        try:
            self._loop.call_soon_threadsafe(self._semaphores[name].release)
        except RuntimeError:
            # The loop has closed, and the semaphore ended with it.
            return

    @contextmanager
    def slot(self, name: EngineName, cancel: threading.Event | None = None) -> Iterator[None]:
        """Hold one slot. Raises SearchCancelled as soon as cancel is set while waiting."""
        claim = _Claim()
        waiting = self._acquire(name, claim)
        try:
            if self._closed.is_set():
                raise RuntimeError("closed")
            asyncio.run_coroutine_threadsafe(waiting, self._loop)
        except RuntimeError:
            waiting.close()
            raise EngineShutdown("engine is shutting down") from None
        try:
            while not claim.wait(_POLL_SECONDS):
                if cancel is not None and cancel.is_set():
                    raise SearchCancelled("cancelled while waiting for " + name)
                if self._closed.is_set():
                    raise EngineShutdown("engine is shutting down")
        except BaseException:
            if claim.abandon():
                self._release(name)
            raise
        try:
            yield
        finally:
            self._release(name)


def engine_slot(
    limits: EngineLimits | None, name: EngineName, cancel: threading.Event | None = None,
) -> AbstractContextManager[None]:
    """Take a slot, or nothing where one request already owns the engine."""
    return limits.slot(name, cancel) if limits is not None else nullcontext()
