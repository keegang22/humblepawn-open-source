"""Relay engine downloads for the local launcher.

The asset host's CORS rule does not list the launcher's loopback address. Only requests
from this computer, to a loopback hostname, are served. The browser still checks every
file against the manifest's SHA-256 before using it.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from backend.app.config import get_engine_cdn_base_url

router = APIRouter()
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
ASSET_PATH = re.compile(r"engines/(?:[A-Za-z0-9_][A-Za-z0-9._-]*/)*[A-Za-z0-9_][A-Za-z0-9._-]*\.(?:json|js|wasm|md|txt)")


@router.get("/engine-assets/{path:path}", include_in_schema=False)
def engine_asset(request: Request, path: str) -> StreamingResponse:
    peer = request.client.host if request.client else ""
    if peer not in LOOPBACK_HOSTS or request.url.hostname not in LOOPBACK_HOSTS or not ASSET_PATH.fullmatch(path):
        raise HTTPException(404, "Not found")
    client = getattr(request.app.state, "http_client", None)
    owned = client is None
    client = client or httpx.Client(timeout=60.0)

    def release() -> None:
        if owned:
            client.close()

    try:
        upstream = client.send(
            client.build_request("GET", f"{get_engine_cdn_base_url()}/{path}"), stream=True,
        )
    except httpx.HTTPError as exc:
        release()
        raise HTTPException(502, "The engine download host did not answer.") from exc
    if upstream.status_code != 200:
        status = upstream.status_code
        upstream.close()
        release()
        raise HTTPException(404 if status == 404 else 502, "The engine file could not be downloaded.")

    def body() -> Iterator[bytes]:
        try:
            yield from upstream.iter_bytes(65536)
        finally:
            upstream.close()
            release()

    return StreamingResponse(
        body(), media_type=upstream.headers.get("content-type", "application/octet-stream"),
        headers={"Cache-Control": "no-cache"},
    )
