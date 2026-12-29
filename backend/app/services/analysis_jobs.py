"""In-memory progress and replay for asynchronous analysis."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

from backend.app.schemas import AnalyzeJobStartResponse, AnalyzeProgressEvent, ImportedGame
from backend.app.services.analysis import AnalysisContext, run_analysis
from backend.app.services.events import _format_sse, listen

logger = logging.getLogger(__name__)


def progress_event(game_id: str, event: str, completed: int, total: int) -> AnalyzeProgressEvent:
    return AnalyzeProgressEvent.model_validate({
        "event": event, "game_id": game_id, "completed": completed, "total": total,
        "percent": round(completed / total * 100.0, 1) if total else 100.0,
    })


def start_job(
    jobs: dict[str, dict[str, Any]], context: AnalysisContext, game: ImportedGame,
    ephemeral_entry: dict[str, Any] | None,
) -> AnalyzeJobStartResponse:
    game_id = game.game_id
    job_id = uuid.uuid4().hex
    loop = asyncio.get_running_loop()
    job: dict[str, Any] = {
        "job_id": job_id,
        "game_id": game_id,
        "owner_user_id": context.user_id,
        "status": "queued",
        "event": "queued",
        "completed": 0,
        "total": len(game.moves),
        "percent": 0.0,
        "result": None,
        "detail": None,
        "history": [],
        "subscribers": set(),
        "done": False,
    }
    jobs[job_id] = job

    def _publish_sse(sse_chunk: str | None) -> None:
        if sse_chunk is not None:
            job["history"].append(sse_chunk)
        else:
            job["done"] = True
        for sub_queue in list(job["subscribers"]):
            sub_queue.put_nowait(sse_chunk)

    def progress(event: str, completed: int, total: int) -> None:
        record = progress_event(game_id, event, completed, total)

        def apply_progress() -> None:
            job.update(status="running", **record.model_dump())
            _publish_sse(_format_sse(event, record.model_dump()))

        # Marshal worker-thread progress onto the event loop owning subscriber queues.
        loop.call_soon_threadsafe(apply_progress)

    async def run() -> None:
        try:
            result = await asyncio.to_thread(run_analysis, context, game, ephemeral_entry, progress)
            job.update(status="complete", event="complete", percent=100.0, result=result)
            _publish_sse(_format_sse("complete", result.model_dump()))
        except Exception as exc:
            logger.error("Analysis failed (%s)", type(exc).__name__)
            detail = "Analysis failed. Please retry."
            job.update(status="error", event="error", detail=detail)
            _publish_sse(_format_sse("error", {"event": "error", "detail": detail}))
        finally:
            _publish_sse(None)
            # Allow reconnects after navigation without accumulating every past job.
            loop.call_later(3600, jobs.pop, job_id, None)

    job["task"] = asyncio.create_task(run())
    return AnalyzeJobStartResponse(
        job_id=job_id,
        game_id=game_id,
        status="queued",
        stream_url=f"/api/jobs/{job_id}/stream",
        status_url=f"/api/jobs/{job_id}/status",
    )


async def replay(job: dict[str, Any], timeout: float) -> AsyncIterator[str]:
    queue: asyncio.Queue[str | None] = asyncio.Queue()
    job["subscribers"].add(queue)
    try:
        # Snapshot history and completion before yielding, so live updates cannot be lost.
        done = job["done"]
        for chunk in list(job["history"]):
            yield chunk
        if not done:
            async for chunk in listen(queue, timeout):
                yield chunk
    finally:
        job["subscribers"].discard(queue)
