"""Global secret redaction logging filter, header-stripping exception handler, and CSP middleware."""

from __future__ import annotations

import logging
import re
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from urllib.parse import urlparse

from backend.app.config import get_engine_cdn_base_url

REDACTED = "[REDACTED]"


def _extract_origin(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return "https://assets.humblepawn.org"


def build_csp_policy(engine_cdn_base_url: str | None = None) -> str:
    """Build strict Content-Security-Policy allowing only configured R2 engine origin, Blob workers, and WASM."""
    cdn_origin = _extract_origin(engine_cdn_base_url or get_engine_cdn_base_url())
    return (
        "default-src 'self'; "
        "script-src 'self' 'wasm-unsafe-eval' blob:; "
        "worker-src 'self' blob:; "
        # Stockfish.js fetches its verified, cached WASM from a local Blob URL.
        # Game imports read the public Lichess API from the visitor's own connection.
        f"connect-src 'self' {cdn_origin} https://lichess.org blob:; "
        "frame-ancestors 'none'; "
        "img-src 'self' data:; "
        "style-src 'self' 'unsafe-inline'"
    )


CSP_POLICY = build_csp_policy()

SENSITIVE_HEADER_NAMES = frozenset(
    {
        "x-byok-api-key",
        "authorization",
        "x-goog-api-key",
        "cookie",
        "set-cookie",
        "password",
        "new_password",
        "current_password",
        "api_key",
        "recovery_code",
    }
)

TARGET_LOGGER_NAMES = (
    "",
    "uvicorn",
    "uvicorn.access",
    "uvicorn.error",
    "fastapi",
    "httpx",
)

# Header key-value patterns (JSON, Python dict repr, HTTP raw lines)
_HEADER_JSON_RE = re.compile(
    r"""(?i)(['"]?(?:x-byok-api-key|authorization|x-goog-api-key|cookie|set-cookie|password|current_password|new_password|api_key|recovery_code)['"]?\s*[:=]\s*)(['"])(.*?)\2"""
)
_HEADER_LINE_RE = re.compile(
    r"""(?i)\b(x-byok-api-key|authorization|x-goog-api-key|cookie|set-cookie|password|current_password|new_password|api_key|recovery_code)(\s*[:=]\s*)([^\r\n,;\}\]]+)"""
)

# Provider API key and bearer/JWT token patterns
_GEMINI_AIZA_RE = re.compile(r"\bAIza[0-9A-Za-z_\-]{10,}\b")
_GEMINI_AQ_RE = re.compile(r"\bAQ\.[0-9A-Za-z_\-\.]{8,}")
_OPENAI_SK_RE = re.compile(r"\bsk-(?:proj-|live-|test-)?[0-9A-Za-z_\-]{8,}")
# Player names in our import routes and in Chess.com, Lichess and engine URLs
_PLAYER_PATH_RE = re.compile(
    r"""(?i)(/(?:remote/(?:chesscom|lichess)|player|api/user|games/user)/)[^/?#\s"'<>]+"""
)
_PLAYER_QUERY_RE = re.compile(r"""(?i)([?&](?:\w*username|player_id)=)[^&#\s"'<>]+""")
_JWT_RE = re.compile(r"\beyJ[0-9A-Za-z_\-]{8,}\.eyJ[0-9A-Za-z_\-]{8,}\.[0-9A-Za-z_\-]{8,}\b")


def redact_secrets(text: str) -> str:
    """Scrub sensitive headers, provider API keys and player names from arbitrary log text."""
    if not text:
        return text
    text = re.sub(r"(?i)postgres(?:ql)?://[^\s'\"<>]+", REDACTED, text)
    cleaned = _HEADER_JSON_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}{m.group(2)}", text)
    cleaned = _HEADER_LINE_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", cleaned)
    cleaned = _GEMINI_AIZA_RE.sub(REDACTED, cleaned)
    cleaned = _GEMINI_AQ_RE.sub(REDACTED, cleaned)
    cleaned = _OPENAI_SK_RE.sub(REDACTED, cleaned)
    cleaned = _JWT_RE.sub(REDACTED, cleaned)
    cleaned = _PLAYER_PATH_RE.sub(lambda m: f"{m.group(1)}{REDACTED}", cleaned)
    cleaned = _PLAYER_QUERY_RE.sub(lambda m: f"{m.group(1)}{REDACTED}", cleaned)
    return cleaned


def _sanitize_arg(value: Any) -> Any:
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, bytes):
        try:
            return redact_secrets(value.decode("utf-8", errors="replace"))
        except Exception:
            return REDACTED
    if isinstance(value, dict):
        sanitized: dict[Any, Any] = {}
        for k, v in value.items():
            if isinstance(k, str) and k.strip().lower() in SENSITIVE_HEADER_NAMES:
                sanitized[k] = REDACTED
            else:
                sanitized[k] = _sanitize_arg(v)
        return sanitized
    if isinstance(value, tuple):
        return tuple(_sanitize_arg(item) for item in value)
    if isinstance(value, list):
        return [_sanitize_arg(item) for item in value]
    return value


class SecretRedactionFilter(logging.Filter):
    """Logging filter that redacts secrets from message, args, and formatted exceptions."""

    def filter(self, record: logging.LogRecord) -> bool:
        # Uvicorn's colour formatter uses a separate template with the same args.
        # Redact both before the normal formatter consumes those args.
        color = getattr(record, "color_message", None)
        if isinstance(color, str):
            try:
                record.color_message = redact_secrets(color % record.args if record.args else color)
            except (ValueError, TypeError, KeyError):
                record.color_message = REDACTED
        if record.name == "uvicorn.access" and isinstance(record.args, tuple) and len(record.args) == 5:
            # AccessFormatter unpacks the original fields, including the numeric status.
            host, method, path, version, status = record.args
            # Drop query strings so tokens passed in URLs never reach access logs.
            record.args = _sanitize_arg((host, method, str(path).split("?", 1)[0], version, status))
        elif record.args:
            try:
                rendered = record.getMessage()
                record.msg = redact_secrets(rendered)
                record.args = None
            except Exception:
                record.msg = redact_secrets(str(record.msg))
                record.args = _sanitize_arg(record.args)
        elif isinstance(record.msg, str):
            record.msg = redact_secrets(record.msg)
        elif record.msg is not None:
            record.msg = _sanitize_arg(record.msg)

        if record.exc_text:
            record.exc_text = redact_secrets(record.exc_text)
        elif record.exc_info:
            # Pre-format and scrub exception traceback so raw secrets inside exception messages never print
            formatter = logging.Formatter()
            try:
                record.exc_text = redact_secrets(formatter.formatException(record.exc_info))
            except Exception:
                record.exc_text = REDACTED
            record.exc_info = None

        return True


def install_secret_redaction_filters() -> SecretRedactionFilter:
    """Attach SecretRedactionFilter idempotently to root, uvicorn, fastapi, and httpx loggers."""
    filt = SecretRedactionFilter()
    for name in TARGET_LOGGER_NAMES:
        target_logger = logging.getLogger(name)
        if not any(isinstance(existing, SecretRedactionFilter) for existing in target_logger.filters):
            target_logger.addFilter(filt)
        for handler in target_logger.handlers:
            if not any(isinstance(existing, SecretRedactionFilter) for existing in handler.filters):
                handler.addFilter(filt)
    return filt


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach strict Content-Security-Policy and baseline security headers to all responses."""

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        response = await call_next(request)
        response.headers.setdefault("Content-Security-Policy", build_csp_policy())
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response


def sanitize_headers_for_logging(headers: dict[str, str] | Any) -> dict[str, str]:
    """Return a copy of request headers with all sensitive auth/key/cookie headers scrubbed."""
    safe: dict[str, str] = {}
    for k, v in dict(headers).items():
        if str(k).strip().lower() in SENSITIVE_HEADER_NAMES:
            safe[str(k)] = REDACTED
        else:
            safe[str(k)] = redact_secrets(str(v))
    return safe


def register_security_plumbing(app: FastAPI) -> None:
    """Install secret redaction filters, CSP middleware, and header-stripping exception handler."""
    install_secret_redaction_filters()
    app.add_middleware(SecurityHeadersMiddleware)

    security_logger = logging.getLogger("chess4.security")

    @app.exception_handler(Exception)
    async def header_stripping_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        safe_path = redact_secrets(str(request.url.path))
        safe_msg = redact_secrets(f"{type(exc).__name__}: {exc}")
        security_logger.error(
            "Unhandled error on %s %s: %s",
            request.method,
            safe_path,
            safe_msg,
        )
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error"},
            headers={
                "Content-Security-Policy": build_csp_policy(),
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
            },
        )
