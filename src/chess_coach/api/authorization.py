"""Verify standalone service grants before FastAPI reads any request body."""

from __future__ import annotations

import re
from dataclasses import dataclass
from uuid import uuid4

import jwt
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from starlette._utils import get_route_path
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..contracts.audit import StructuredError
from .responses import ErrorEnvelope


@dataclass(frozen=True, repr=False)
class JobOwner:
    tenant_id: str
    subject: str

    def __post_init__(self) -> None:
        for value in (self.tenant_id, self.subject):
            if not isinstance(value, str) or not re.fullmatch(r"[!-~]{1,128}", value):
                raise ValueError("Invalid engine identity")


def access_key(pem: str | None) -> Ed25519PublicKey | None:
    if not pem:
        return None
    try:
        key = load_pem_public_key(pem.encode("ascii"))
    except (ValueError, UnsupportedAlgorithm):
        return None
    return key if isinstance(key, Ed25519PublicKey) else None


class EngineAuthorization:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = scope.setdefault("state", {}).setdefault("request_id", uuid4().hex)

        async def private_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "private, no-store"
                headers["X-Request-Id"] = request_id
            await send(message)

        async def reject(status: int) -> None:
            headers = {"WWW-Authenticate": "Bearer"} if status == 401 else {}
            payload = ErrorEnvelope(detail=StructuredError(
                code={401: "UNAUTHENTICATED", 403: "FORBIDDEN", 503: "AUTHORIZATION_UNAVAILABLE"}[status],
                detail="Engine access denied", request_id=request_id,
            ))
            response = JSONResponse(payload.model_dump(mode="json"), status, headers)
            await response(scope, receive, private_send)

        values = Headers(scope=scope).getlist("authorization")
        match = re.fullmatch(r"(?i:Bearer) ([A-Za-z0-9_.-]+)", values[0]) if len(values) == 1 else None
        if not match:
            await reject(401)
            return
        path = get_route_path(scope)
        if scope["method"] == "DELETE" and re.fullmatch(r"/v1/player/[^/]+", path):
            # This route independently verifies and consumes a single-use erasure grant.
            await self.app(scope, receive, private_send)
            return
        key = getattr(scope["app"].state, "access_public_key", None)
        if not isinstance(key, Ed25519PublicKey):
            await reject(503)
            return
        try:
            claims = jwt.decode(
                match[1], key, algorithms=["EdDSA"], issuer="humblepawn", audience="chess-coach-engine",
                options={"strict_aud": True, "require": ["tenant_id", "sub", "scope", "iat", "exp"]},
            )
            owner = JobOwner(claims["tenant_id"], claims["sub"])
            issued, expires = claims["iat"], claims["exp"]
            if type(issued) is not int or type(expires) is not int or not 0 < expires - issued <= 300:
                raise ValueError("Invalid grant lifetime")
        except (jwt.PyJWTError, ValueError, TypeError, OverflowError, RecursionError):
            await reject(401)
            return
        required = "engine:benchmark" if path == "/v1/benchmark/run" else "engine:use"
        if claims["scope"] != required:
            await reject(403)
            return
        scope.setdefault("state", {}).update(owner=owner, grant_expires=expires)
        await self.app(scope, receive, private_send)
