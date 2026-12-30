"""Origin validation, session renewal and response policies."""

from __future__ import annotations

import os

from fastapi import FastAPI, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.base import RequestResponseEndpoint
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from backend.app.auth import set_auth_cookie
from backend.app.config import SITE_ORIGINS, is_coop_coep_enabled
from backend.app.guest import finish_guest, prepare_guest
from backend.app.logging_filter import register_security_plumbing
from backend.app.origins import (
    LOCAL_ORIGINS, configured_origins, crosses_default_sites, trusted_request_origin,
)


def configure_middleware(application: FastAPI) -> None:
    # Behind a reverse proxy, take scheme and client address only from proxies named here.
    application.add_middleware(
        ProxyHeadersMiddleware, trusted_hosts=os.getenv("FORWARDED_ALLOW_IPS", "127.0.0.1"),
    )
    extra = configured_origins("CORS_ORIGINS", "RENDER_EXTERNAL_URL", "PUBLIC_BASE_URL")
    cors = LOCAL_ORIGINS.union(SITE_ORIGINS, extra)
    trusted = cors | configured_origins("AUTH_TRUSTED_ORIGINS")
    application.add_middleware(
        CORSMiddleware,
        allow_origins=sorted(cors),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    register_security_plumbing(application)

    @application.exception_handler(RequestValidationError)
    async def protect_auth_validation_input(request: Request, exc: RequestValidationError) -> Response:
        if request.url.path.startswith(("/api/auth/", "/api/wallet/")):
            return JSONResponse(status_code=422, content={"detail": "Invalid request fields."})
        return await request_validation_exception_handler(request, exc)

    @application.middleware("http")
    async def enforce_origin_and_slide_session(request: Request, call_next: RequestResponseEndpoint) -> Response:
        write = request.method in {"POST", "PUT", "PATCH", "DELETE"}
        if ((write or "origin" in request.headers) and crosses_default_sites(request, extra)) or (
            write and not trusted_request_origin(request, trusted)
        ):
            return JSONResponse(status_code=403, content={"detail": "Untrusted request origin."},
                                headers={"Cache-Control": "no-store"})
        prepare_guest(request)
        response = await call_next(request)
        refreshed = getattr(request.state, "refresh_auth_cookie", None)
        if refreshed and "set-cookie" not in response.headers:
            set_auth_cookie(response, refreshed)
        finish_guest(request, response)
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "private, no-store")
        if is_coop_coep_enabled():
            response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
            response.headers.setdefault("Cross-Origin-Embedder-Policy", "require-corp")
        return response
