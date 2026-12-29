"""Argon2 password hashing, JWT session cookies, and auth validation helpers."""

from __future__ import annotations

import asyncio
import binascii
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from functools import lru_cache
from typing import Any

import altcha
import jwt
from dotenv import dotenv_values
from fastapi import HTTPException, Request, Response
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

from backend.app.config import AUTH_COOKIE_NAME, AUTH_SESSION_MAX_AGE_SECONDS
from backend.app.crypto import DEFAULT_BACKEND_ENV_PATH, _append_env_var
from backend.app.db import adapt_query

JWT_ENV_VAR = "JWT_SECRET_KEY"
JWT_ALGORITHM = "HS256"
MIN_PASSWORD_LENGTH = 12

_USERNAME_RE = re.compile(r"[A-Za-z0-9_]{3,24}")
_SESSION_RE = re.compile(r"[A-Za-z0-9_-]{43}")
_RECOVERY_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

_PASSWORD_HASHER = PasswordHash((Argon2Hasher(memory_cost=19456, time_cost=2, parallelism=1),))


async def _run_argon2[T](request: Request, operation: Callable[..., T], *args: str) -> T:
    # Shield Argon2 in a bounded thread so disconnects cannot cancel CPU work or leak permits.
    async with request.app.state.argon2_limit:
        running = asyncio.create_task(asyncio.to_thread(operation, *args))
        try:
            return await asyncio.shield(running)
        except asyncio.CancelledError:
            await running
            raise


async def hash_password(password: str, request: Request) -> str:
    """Hash a plaintext password using Argon2 via pwdlib."""
    return await _run_argon2(request, _PASSWORD_HASHER.hash, password)


async def verify_password(password: str, password_hash: str, request: Request) -> bool:
    """Verify a plaintext password against a stored Argon2 hash."""
    try:
        return bool(await _run_argon2(request, _PASSWORD_HASHER.verify, password, password_hash))
    except (ValueError, TypeError):
        return False


def validate_username(raw_username: str) -> str:
    cleaned = raw_username.strip()
    if not _USERNAME_RE.fullmatch(cleaned):
        raise ValueError(
            "Username must be 3–24 characters using letters, numbers, or underscores."
        )
    return cleaned


def validate_password(password: str) -> str:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters long.")
    if hashlib.sha256(password.encode()).hexdigest() in _breached_password_hashes():
        raise ValueError("Choose a password that does not appear in the breached password list.")
    return password


@lru_cache(maxsize=1)
def _breached_password_hashes() -> frozenset[str]:
    # SHA-256 fingerprints of the Xato top 10,000, distributed by SecLists.
    source = Path(__file__).with_name("data") / "common-passwords.sha256"
    return frozenset(source.read_text(encoding="ascii").splitlines())


def recovery_codes() -> list[str]:
    codes: set[str] = set()
    while len(codes) < 10:
        code = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(16))
        codes.add("-".join(code[i:i + 4] for i in range(0, 16, 4)))
    return sorted(codes)


def _challenge_keys(request: Request) -> tuple[bytes, bytes]:
    secret = request.app.state.jwt_secret.encode()
    return (
        hmac.digest(secret, b"altcha-challenge", "sha256"),
        hmac.digest(secret, b"altcha-solution", "sha256"),
    )


def issue_challenge(request: Request) -> dict[str, Any]:
    secret, key_secret = _challenge_keys(request)
    return altcha.create_challenge(
        algorithm="PBKDF2/SHA-256",
        cost=5_000,
        counter=secrets.randbelow(5_000) + 5_000,
        expires_at=int(time.time()) + 300,
        hmac_secret=secret,
        hmac_key_secret=key_secret,
    ).to_dict()


def get_client_ip(request: Request) -> str:
    """Resolve client IP, trusting CF-Connecting-IP only when TRUST_CLOUDFLARE_HEADERS=true and peer is 127.0.0.1."""
    peer = request.client.host if request.client else "unknown"
    if peer == "127.0.0.1" and os.getenv("TRUST_CLOUDFLARE_HEADERS", "").strip().lower() == "true":
        cf_ip = (request.headers.get("CF-Connecting-IP") or "").strip()
        if cf_ip:
            return cf_ip
    return peer


def check_rate_limit(conn: sqlite3.Connection, request: Request, action: str, limit: int) -> None:
    now = int(time.time())
    client_ip = get_client_ip(request)
    scope = hashlib.sha256(f"{action}:{client_ip}".encode()).hexdigest()
    window = now - now % 60
    conn.execute(adapt_query("DELETE FROM auth_rate_limits WHERE window_start < ?"), (window,))
    row = conn.execute(adapt_query("""
        INSERT INTO auth_rate_limits (scope, window_start, attempts) VALUES (?, ?, 1)
        ON CONFLICT (scope, window_start) DO UPDATE SET attempts = auth_rate_limits.attempts + 1
        RETURNING attempts
    """), (scope, window)).fetchone()
    conn.commit()
    if row["attempts"] > limit:
        raise HTTPException(429, "Too many attempts. Try again in a minute.")


def consume_challenge(conn: sqlite3.Connection, request: Request, value: str) -> None:
    secret, key_secret = _challenge_keys(request)
    now = int(time.time())
    try:
        payload = altcha.Payload.from_base64(value)
        challenge = payload.challenge
        expiry = challenge.parameters.expires_at
        signature = challenge.signature
        if not signature or not isinstance(expiry, int) or not now <= expiry <= now + 300:
            raise ValueError("Invalid challenge")
        result = altcha.verify_solution(payload, secret, hmac_key_secret=key_secret)
    except (ValueError, TypeError, KeyError, AttributeError, binascii.Error) as exc:
        raise HTTPException(400, "Invalid or expired challenge.") from exc
    if not result.verified:
        raise HTTPException(400, "Invalid or expired challenge.")
    nonce_hash = hashlib.sha256(signature.encode()).hexdigest()
    conn.execute(adapt_query("DELETE FROM used_altcha_nonces WHERE expires_at < ?"), (now,))
    inserted = conn.execute(adapt_query("""
        INSERT INTO used_altcha_nonces (nonce_hash, expires_at) VALUES (?, ?)
        ON CONFLICT (nonce_hash) DO NOTHING
    """), (nonce_hash, expiry))
    conn.commit()
    if inserted.rowcount != 1:
        raise HTTPException(400, "Challenge already used")


def load_or_create_jwt_secret(*, env_path: Path | str | None = None) -> str:
    """Load JWT_SECRET_KEY (or AUTH_SECRET_KEY) from environment or backend/.env."""
    from_env = (os.getenv(JWT_ENV_VAR) or os.getenv("AUTH_SECRET_KEY") or "").strip()
    if from_env:
        return from_env

    resolved_env = Path(env_path) if env_path is not None else DEFAULT_BACKEND_ENV_PATH
    if resolved_env.exists():
        values = dotenv_values(resolved_env)
        file_val = (values.get(JWT_ENV_VAR) or values.get("AUTH_SECRET_KEY") or "").strip()
        if file_val:
            return file_val

    fresh = secrets.token_hex(32)
    _append_env_var(resolved_env, JWT_ENV_VAR, fresh)
    return fresh


def is_cookie_secure() -> bool:
    """Return environment-controlled Secure flag for auth cookies (False on local HTTP dev)."""
    raw = (os.getenv("COOKIE_SECURE") or "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    env_mode = (os.getenv("ENVIRONMENT") or os.getenv("APP_ENV") or "").strip().lower()
    return env_mode in ("prod", "production")


def create_access_token(
    *,
    user_id: str,
    secret_key: str,
    expires_seconds: int = AUTH_SESSION_MAX_AGE_SECONDS,
) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user_id,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=expires_seconds)).timestamp()),
    }
    return str(jwt.encode(payload, secret_key, algorithm=JWT_ALGORITHM))


def decode_access_token(token: str, *, secret_key: str) -> str | None:
    try:
        payload = jwt.decode(token, secret_key, algorithms=[JWT_ALGORITHM])
    except jwt.PyJWTError:
        return None
    subject = payload.get("sub")
    return str(subject) if isinstance(subject, str) and subject.strip() else None


def set_auth_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=AUTH_COOKIE_NAME,
        value=token,
        max_age=AUTH_SESSION_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=is_cookie_secure(),
        path="/",
    )


def clear_auth_cookie(response: Response) -> None:
    response.delete_cookie(
        key=AUTH_COOKIE_NAME,
        httponly=True,
        samesite="lax",
        secure=is_cookie_secure(),
        path="/",
    )


def issue_session(conn: sqlite3.Connection, user_id: str) -> str:
    # Store only SHA-256 token digests so DB reads cannot forge session cookies.
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    conn.execute(adapt_query("DELETE FROM sessions WHERE expires_at <= ?"), (now,))
    conn.execute(
        adapt_query("INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)"),
        (hashlib.sha256(token.encode()).hexdigest(), user_id, now + AUTH_SESSION_MAX_AGE_SECONDS),
    )
    return token


def revoke_sessions(conn: sqlite3.Connection, user_id: str) -> None:
    conn.execute(adapt_query("DELETE FROM sessions WHERE user_id = ?"), (user_id,))


def revoke_session(conn: sqlite3.Connection, request: Request) -> None:
    token = request.cookies.get(AUTH_COOKIE_NAME, "")
    if _SESSION_RE.fullmatch(token):
        conn.execute(adapt_query("DELETE FROM sessions WHERE token_hash = ?"),
                     (hashlib.sha256(token.encode()).hexdigest(),))


def get_current_user_optional(
    request: Request,
    conn: sqlite3.Connection,
) -> dict[str, Any] | None:
    """Resolve an unexpired, revocable HttpOnly session and extend its lifetime."""
    token = request.cookies.get(AUTH_COOKIE_NAME, "")
    if not _SESSION_RE.fullmatch(token):
        return None
    now = int(time.time())
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    row = conn.execute(adapt_query("""
        SELECT u.user_id, u.username, u.password_hash, u.is_admin, u.avatar_url,
               u.tos_version, u.privacy_version, u.tos_accepted_at, u.terms_version,
               u.terms_accepted_at, u.created_at, s.expires_at
        FROM sessions s JOIN users u ON u.user_id = s.user_id
        WHERE s.token_hash = ? AND s.expires_at > ?
    """), (token_hash, now)).fetchone()
    if row is None:
        return None
    # Slide session expiry at most once per minute to avoid write amplification.
    if row["expires_at"] < now + AUTH_SESSION_MAX_AGE_SECONDS - 60:
        updated = conn.execute(adapt_query("""
            UPDATE sessions SET expires_at = ? WHERE token_hash = ? AND expires_at > ?
        """), (now + AUTH_SESSION_MAX_AGE_SECONDS, token_hash, now))
        conn.commit()
        if updated.rowcount != 1:
            return None
        request.state.refresh_auth_cookie = token
    return dict(row)


def require_current_user(
    request: Request,
    conn: sqlite3.Connection,
) -> dict[str, Any]:
    """Require an authenticated session cookie; raise HTTP 401 otherwise."""
    user = get_current_user_optional(request, conn)
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return user
