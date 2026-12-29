"""Give hosted guests isolated history without issuing an account or exposing an owner ID."""

from __future__ import annotations

import hashlib
import os
import re
import secrets

from fastapi import Request, Response

from backend.app.auth import is_cookie_secure
from backend.app.db import is_postgres_mode

_COOKIE = "chess4_guest"


def hosted_guests() -> bool:
    # Preserve the original offline, single-user SQLite history in a local checkout.
    return (is_postgres_mode() or bool(os.getenv("RENDER_EXTERNAL_URL") or os.getenv("PUBLIC_BASE_URL"))
            or os.getenv("ISOLATE_GUESTS", "").lower() in {"1", "true", "yes"})


def prepare_guest(request: Request) -> None:
    if not hosted_guests() or not request.url.path.startswith("/api/"):
        return
    value = request.cookies.get(_COOKIE, "")
    if not re.fullmatch(r"[0-9a-f]{64}", value):
        value = secrets.token_hex(32)
        request.state.new_guest_cookie = value
    # Only a digest is stored. No account lookups authenticate a guest.
    request.state.guest_scope = "guest_" + hashlib.sha256(value.encode("ascii")).hexdigest()


def finish_guest(request: Request, response: Response) -> None:
    value = getattr(request.state, "new_guest_cookie", None)
    if getattr(request.state, "clear_guest_cookie", False):
        response.delete_cookie(_COOKIE, httponly=True, secure=is_cookie_secure(), samesite="lax")
    elif value:
        response.set_cookie(_COOKIE, value, httponly=True, secure=is_cookie_secure(), samesite="lax")
