"""Server-sent event framing, keepalives and thread-safe progress delivery."""

from __future__ import annotations

import asyncio
import json
import logging
from threading import Event
from collections.abc import AsyncIterator, Callable
from typing import Any

from fastapi.responses import StreamingResponse

logger = logging.getLogger(__name__)


def _format_sse(event_name: str, payload: dict[str, Any]) -> str:
    return f"event: {event_name}\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n"


def sse_response(events: AsyncIterator[str]) -> StreamingResponse:
    return StreamingResponse(
        events, media_type="text/event-stream",
        # Disable reverse-proxy buffering so SSE progress chunks flush immediately.
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


async def listen(queue: asyncio.Queue[str | None], timeout: float) -> AsyncIterator[str]:
    while True:
        try:
            chunk = await asyncio.wait_for(queue.get(), timeout=timeout)
        except TimeoutError:
            yield ": keepalive\n\n"
            continue
        if chunk is None:
            break
        yield chunk


EmitEvent = Callable[[str, dict[str, Any]], None]


def worker_stream(
    operation: Callable[[EmitEvent], None], timeout: float,
    limit: asyncio.Semaphore | None = None, *, stop: Event | None = None,
) -> StreamingResponse:
    async def event_stream() -> AsyncIterator[str]:
        queue: asyncio.Queue[str | None] = asyncio.Queue()
        loop = asyncio.get_running_loop()

        def emit(event: str, payload: dict[str, Any]) -> None:
            loop.call_soon_threadsafe(queue.put_nowait, _format_sse(event, payload))

        async def run() -> None:
            try:
                if limit is None:
                    await asyncio.to_thread(operation, emit)
                else:
                    async with limit:
                        await asyncio.to_thread(operation, emit)
            except Exception as exc:
                logger.error("Streaming operation failed (%s)", type(exc).__name__)
                emit("error", {"event": "error", "detail": "Operation failed. Please retry."})
            finally:
                # Sentinel closes listen() after all queued thread-safe emit() callbacks.
                loop.call_soon(queue.put_nowait, None)

        task = asyncio.create_task(run())
        try:
            async for chunk in listen(queue, timeout):
                yield chunk
        finally:
            if stop is not None:
                stop.set()
            # Wait for the worker thread to exit cleanly before closing the stream.
            await task

    return sse_response(event_stream())
