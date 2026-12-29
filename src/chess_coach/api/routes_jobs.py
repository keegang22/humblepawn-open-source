"""Health, job lifecycle, and SSE streaming endpoints."""

from __future__ import annotations

import asyncio
import secrets
import threading
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

import chess
from fastapi import APIRouter, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from ..contracts.audit import CapabilityStatus
from ..contracts.epistemic import RankingVerdict
from .authorization import JobOwner
from .responses import BenchmarkResponse, CoachingPublication, Envelope, JobCancellation, JobProgress
from .runtime import _get_or_init_maia, _get_or_init_stockfish

router = APIRouter()

SSE_KEEPALIVE_SECONDS: float = 15.0


class DecisionEvent(Envelope):
    event: Literal["decision"]
    job_id: str
    ply: int
    decision_id: str
    completed_plies: int
    total_plies: int
    ranking_verdict: RankingVerdict
    coaching: CoachingPublication | None


class CompletedEvent(Envelope):
    event: Literal["completed"]
    job_id: str
    status: Literal["COMPLETED"]
    completed_plies: int
    total_plies: int


class CancelledEvent(Envelope):
    event: Literal["cancelled"]
    job_id: str
    status: Literal["CANCELLED"]


class FailedEvent(Envelope):
    event: Literal["error"]
    job_id: str
    status: Literal["FAILED"]
    code: str
    detail: str


SSE_EVENT = TypeAdapter(Annotated[
    DecisionEvent | CompletedEvent | CancelledEvent | FailedEvent,
    Field(discriminator="event"),
])


def _sse_frame(item: dict[str, Any]) -> str:
    event = SSE_EVENT.validate_python(item)
    return f"event: {event.event}\ndata: {event.model_dump_json()}\n\n"


@dataclass
class AnalysisJob:
    """In-memory state for a single asynchronous game analysis job."""

    job_id: str
    game_id: str
    is_ephemeral: bool
    status: str = "QUEUED"
    total_plies: int = 0
    completed_plies: int = 0
    _progress_events: list[dict[str, Any]] = field(default_factory=list, init=False, repr=False)
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    nodes_spent: int = 0
    # Screening nodes whose decision has not written its own audit row yet.
    unaudited_nodes: int = 0
    _decisions: list[dict[str, Any]] = field(default_factory=list, init=False, repr=False)
    created_at: float = field(default_factory=time.time)
    cancelled: bool = False
    cancel_event: threading.Event = field(default_factory=threading.Event, init=False, repr=False)
    _terminal_event: dict[str, Any] | None = field(default=None, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _subscribers: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any] | None]]] = field(
        default_factory=list, repr=False
    )

    @property
    def events(self) -> list[dict[str, Any]]:
        with self._lock:
            return self._event_snapshot()

    def _event_snapshot(self) -> list[dict[str, Any]]:
        snapshot = list(self._progress_events)
        if self._terminal_event is not None:
            snapshot.append(self._terminal_event)
        return snapshot

    def _enqueue(self, loop: asyncio.AbstractEventLoop, q: asyncio.Queue[dict[str, Any] | None], item: dict[str, Any] | None) -> None:
        try:
            loop.call_soon_threadsafe(q.put_nowait, item)
        except RuntimeError:
            return

    def start(self, total_plies: int) -> bool:
        with self._lock:
            if self.status != "QUEUED":
                return False
            self.total_plies = total_plies
            self.status = "RUNNING"
            return True

    def cancel(self) -> None:
        with self._lock:
            self.cancelled = True
            # Reaches the running search, which stops within a poll interval.
            self.cancel_event.set()
            if self.status in _TERMINAL_STATUSES:
                return
            self.status = "CANCELLED"
            event = {
                "event": "cancelled",
                "job_id": self.job_id,
                "status": self.status,
            }
            self._terminate(event)

    def _terminate(self, event: dict[str, Any]) -> None:
        self._terminal_event = event
        for loop, queue in self._subscribers:
            self._enqueue(loop, queue, event)
            self._enqueue(loop, queue, None)
        self._subscribers.clear()

    def progress(self) -> dict[str, Any]:
        """One consistent snapshot, so a finished job never also lists partial decisions."""
        with self._lock:
            partial = [] if self.result is not None else sorted(self._decisions, key=lambda d: d["ply"])
            return {
                "job_id": self.job_id, "game_id": self.game_id, "is_ephemeral": self.is_ephemeral,
                "status": self.status, "total_plies": self.total_plies, "completed_plies": self.completed_plies,
                "nodes_spent": self.nodes_spent, "partial_decisions": partial,
                "result": self.result, "error": self.error,
            }

    def screened(self, nodes: int) -> None:
        with self._lock:
            self.nodes_spent += nodes
            self.unaudited_nodes += nodes

    def decided(self, *, screening_nodes: int, confirmation_nodes: int) -> None:
        """The decision's own audit row now covers its screening search."""
        with self._lock:
            self.nodes_spent += confirmation_nodes
            self.unaudited_nodes -= screening_nodes

    def publish(self, event: dict[str, Any], decision: dict[str, Any] | None = None) -> None:
        with self._lock:
            if self.status in _TERMINAL_STATUSES:
                return
            if decision is not None:
                self._decisions.append(decision)
            if "completed_plies" in event:
                self.completed_plies = event["completed_plies"]
            self._progress_events.append(event)
            for loop, q in list(self._subscribers):
                self._enqueue(loop, q, event)

    def complete(self, result: dict[str, Any]) -> None:
        with self._lock:
            if self.status in _TERMINAL_STATUSES:
                return
            self.result = result
            self.status = "COMPLETED"
            event = {
                "event": "completed",
                "job_id": self.job_id,
                "status": self.status,
                "completed_plies": self.completed_plies,
                "total_plies": self.total_plies,
            }
            self._terminate(event)

    def fail(self, code: str, detail: str) -> None:
        with self._lock:
            if self.status in _TERMINAL_STATUSES:
                return
            self.error = {"code": code, "detail": detail}
            self.status = "FAILED"
            event = {
                "event": "error",
                "job_id": self.job_id,
                "status": self.status,
                "code": code,
                "detail": detail,
            }
            self._terminate(event)

    def subscribe(self) -> tuple[list[dict[str, Any]], asyncio.Queue[dict[str, Any] | None], bool]:
        loop = asyncio.get_running_loop()
        with self._lock:
            q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
            snapshot = self._event_snapshot()
            done = self._terminal_event is not None
            if not done:
                self._subscribers.append((loop, q))
            return snapshot, q, done

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any] | None]) -> None:
        with self._lock:
            self._subscribers = [(loop, sub_q) for loop, sub_q in self._subscribers if sub_q is not q]


MAX_JOBS: int = 256
JOB_TTL_SECONDS: float = 3600.0
_TERMINAL_STATUSES = ("COMPLETED", "FAILED", "CANCELLED")


class JobCapacityError(RuntimeError):
    """Raised when active analysis jobs reach MAX_JOBS capacity."""


class JobManager:
    """Thread-safe bounded registry for active and completed analysis jobs."""

    def __init__(self, *, max_jobs: int = MAX_JOBS, ttl_seconds: float = JOB_TTL_SECONDS) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[tuple[JobOwner, str], AnalysisJob] = {}
        self._closed = False
        self._max_jobs = max_jobs
        self._ttl_seconds = ttl_seconds

    def close(self) -> None:
        with self._lock:
            self._closed = True
            for job in self._jobs.values():
                if job.status not in _TERMINAL_STATUSES:
                    job.cancel()
            self._jobs.clear()

    def _prune_locked(self, now: float, owner: JobOwner) -> None:
        expired = [
            jid for jid, job in self._jobs.items()
            if job.status in _TERMINAL_STATUSES and (now - job.created_at) >= self._ttl_seconds
        ]
        for jid in expired:
            del self._jobs[jid]
        if len(self._jobs) >= self._max_jobs:
            terminal = sorted(
                ((job.created_at, jid) for jid, job in self._jobs.items()
                 if jid[0] == owner and job.status in _TERMINAL_STATUSES),
                key=lambda item: item[0],
            )
            while len(self._jobs) >= self._max_jobs and terminal:
                _, oldest_id = terminal.pop(0)
                self._jobs.pop(oldest_id, None)

    def create(self, *, owner: JobOwner, game_id: str, total_plies: int, is_ephemeral: bool) -> AnalysisJob:
        if not isinstance(owner, JobOwner):
            raise ValueError("A verified job owner is required")
        with self._lock:
            if self._closed:
                raise JobCapacityError("Job manager closed")
            self._prune_locked(time.time(), owner)
            if len(self._jobs) >= self._max_jobs:
                raise JobCapacityError("Analysis job capacity reached; retry after active jobs finish.")
            job_id = secrets.token_hex(16)
            job = AnalysisJob(
                job_id=job_id,
                game_id=game_id,
                is_ephemeral=is_ephemeral,
                total_plies=total_plies,
            )
            self._jobs[owner, job_id] = job
            return job

    def get(self, job_id: str, *, owner: JobOwner) -> AnalysisJob | None:
        with self._lock:
            job = self._jobs.get((owner, job_id))
            if job is not None and job.status in _TERMINAL_STATUSES and time.time() - job.created_at >= self._ttl_seconds:
                del self._jobs[owner, job_id]
                return None
            return job

    def cancel(self, job_id: str, *, owner: JobOwner) -> AnalysisJob | None:
        job = self.get(job_id, owner=owner)
        if job is not None:
            job.cancel()
        return job


def compute_capability_status(app_state: Any) -> CapabilityStatus:
    """Checksums describe installation. Availability requires a live local runtime."""
    board = chess.Board()
    rules_ok = board.is_valid() and bool(board.legal_moves)
    pool = _get_or_init_stockfish(app_state)
    engine = _get_or_init_maia(app_state)
    tablebase = getattr(app_state, "tablebase", None)
    providers = getattr(app_state, "provider_selection", None)
    return CapabilityStatus(
        rules="AVAILABLE" if rules_ok else "UNAVAILABLE",
        stockfish="AVAILABLE" if pool is not None else "UNAVAILABLE",
        syzygy="AVAILABLE" if tablebase is not None and tablebase.available else "UNAVAILABLE",
        maia3="AVAILABLE" if engine is not None else "UNAVAILABLE",
        openai="AVAILABLE" if providers and providers.available("openai") else "UNAVAILABLE",
        gemini="AVAILABLE" if providers and providers.available("gemini") else "UNAVAILABLE",
        checksums=app_state.verified_assets,
        analysis_available=rules_ok,
    )


@router.get("/v1/health")
def health(request: Request) -> CapabilityStatus:
    """Report verified local prerequisites and runtime capabilities."""
    return compute_capability_status(request.app.state)


@router.get("/v1/jobs/{job_id}", response_model=JobProgress)
def get_job(job_id: str, request: Request) -> dict[str, Any]:
    """Inspect status, budget spent, and partial or completed results of an analysis job."""
    manager: JobManager = request.app.state.job_manager
    job = manager.get(job_id, owner=request.state.owner)
    if job is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "JOB_NOT_FOUND", "detail": "Unknown job"},
        )
    return job.progress()


@router.get(
    "/v1/jobs/{job_id}/stream", response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {
        "schema": {"type": "string"},
        "x-sse-event-schema": SSE_EVENT.json_schema(mode="serialization"),
    }}}},
)
async def stream_job(job_id: str, request: Request) -> StreamingResponse:
    """Stream verified per-decision job progress over SSE with 15s keepalive heartbeats."""
    manager: JobManager = request.app.state.job_manager
    job = manager.get(job_id, owner=request.state.owner)
    if job is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "JOB_NOT_FOUND", "detail": "Unknown job"},
        )

    async def _event_stream() -> AsyncIterator[str]:
        expires = request.state.grant_expires
        snapshot, queue, done = job.subscribe()
        try:
            for item in snapshot:
                if time.time() >= expires:
                    return
                yield _sse_frame(item)
            if done:
                return
            while True:
                if await request.is_disconnected():
                    break
                remaining = expires - time.time()
                if remaining <= 0:
                    break
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=min(remaining, SSE_KEEPALIVE_SECONDS))
                except TimeoutError:
                    if time.time() >= expires:
                        break
                    yield ": keepalive\n\n"
                    continue
                if item is None or time.time() >= expires:
                    break
                yield _sse_frame(item)
        finally:
            job.unsubscribe(queue)

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.delete("/v1/jobs/{job_id}", response_model=JobCancellation)
async def cancel_job(job_id: str, request: Request) -> dict[str, Any]:
    """Cancel an active or queued analysis job cleanly."""
    # Async because it only signals the job, so it answers even when every worker thread is busy.
    manager: JobManager = request.app.state.job_manager
    job = manager.cancel(job_id, owner=request.state.owner)
    if job is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "JOB_NOT_FOUND", "detail": "Unknown job"},
        )
    return {
        "job_id": job.job_id,
        "status": job.status,
        "cancelled": job.cancelled,
    }


class BenchmarkRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_fixtures_per_split: int | None = Field(default=3, ge=1, le=23)
    use_stockfish: bool = True
    use_maia3: bool = True
    sf_node_budget: int = Field(default=8_000, ge=1_000, le=250_000)


_benchmark_lock = threading.Lock()


@router.post("/v1/benchmark/run", response_model=BenchmarkResponse)
def run_benchmark_endpoint(req: BenchmarkRunRequest) -> dict[str, Any]:
    """Execute the disjoint dev/held-out M8 benchmark and calibration harness."""
    if not _benchmark_lock.acquire(blocking=False):
        raise HTTPException(429, "Benchmark already running")
    try:
        from ..eval_bench import run_benchmark_suite

        return jsonable_encoder(run_benchmark_suite(
            max_fixtures_per_split=req.max_fixtures_per_split,
            output_dir=None,
            use_stockfish=req.use_stockfish,
            use_maia3=req.use_maia3,
            sf_node_budget=req.sf_node_budget,
        ))
    finally:
        _benchmark_lock.release()
