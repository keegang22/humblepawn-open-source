"""Exact browser origins for the bundled web app, local launcher and configured clients."""

from __future__ import annotations

import os
from collections.abc import Collection
from urllib.parse import urlsplit

from fastapi import Request

from backend.app.config import SITE_ORIGINS

LOCAL_ORIGINS = frozenset(
    f"http://{host}:{port}"
    for host in ("localhost", "127.0.0.1", "[::1]")
    for port in (5173, 8000)
)


def origin(value: str, *, referer: bool = False) -> str | None:
    """Normalize the scheme, host and port. Only a Referer can include a page path."""
    if not value or any(char.isspace() or ord(char) < 32 for char in value):
        return None
    try:
        parsed = urlsplit(value)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not host or parsed.username is not None:
        return None
    if any(c in parsed.netloc for c in ("*", ",", "\\", "%")) or parsed.netloc.endswith(":"):
        return None
    if not referer and (parsed.path not in ("", "/") or "?" in value or "#" in value):
        return None
    if ":" in host:
        host = f"[{host}]"
    default = 443 if parsed.scheme == "https" else 80
    suffix = "" if port is None or port == default else f":{port}"
    return f"{parsed.scheme}://{host}{suffix}"


def configured_origins(*names: str) -> frozenset[str]:
    return frozenset(
        normalized
        for name in names
        for value in os.getenv(name, "").split(",")
        if (normalized := origin(value.strip())) is not None
    )


def request_source(request: Request) -> str | None:
    """An explicit invalid, opaque or duplicate Origin must never fall back to a Referer."""
    origins = request.headers.getlist("origin")
    if origins:
        return origin(origins[0]) if len(origins) == 1 else None
    refs = request.headers.getlist("referer")
    if refs:
        return origin(refs[0], referer=True) if len(refs) == 1 else None
    # Privacy settings can suppress both headers. Only a same-origin browser fetch
    # to a known target qualifies. Never infer trust from Host or X-Forwarded-Host.
    if request.headers.getlist("sec-fetch-site") == ["same-origin"]:
        return origin(str(request.base_url))
    return None


def trusted_request_origin(request: Request, allowed: Collection[str]) -> bool:
    source = request_source(request)
    return source is not None and source in allowed


def crosses_default_sites(request: Request, explicit: Collection[str]) -> bool:
    """Bundling both frontends must not grant the public site access to local data."""
    source = request_source(request)
    if source is None or source in explicit:
        return False
    target = origin(str(request.base_url))
    return ((target in LOCAL_ORIGINS and source in SITE_ORIGINS)
            or (target in SITE_ORIGINS and source in LOCAL_ORIGINS))
