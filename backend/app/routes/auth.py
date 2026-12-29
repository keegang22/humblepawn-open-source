"""Session, account and recovery flows."""

from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response

from backend.app.analysis.leaks import compute_leaks_analytics
from backend.app.auth import (
    check_rate_limit,
    clear_auth_cookie,
    consume_challenge,
    get_current_user_optional,
    hash_password,
    issue_challenge,
    issue_session,
    recovery_codes,
    require_current_user,
    revoke_session,
    revoke_sessions,
    set_auth_cookie,
    validate_password,
    validate_username,
    verify_password,
)
from backend.app.config import PRIVACY_VERSION, TOS_VERSION
from backend.app.db import (
    adapt_query,
    create_user,
    delete_guest_scope_data,
    delete_user_account_data,
    export_chess_history,
    get_connection,
    get_user_by_username,
    lock_verified_credentials,
    update_user_password,
    update_user_profile,
)
from backend.app.schemas import (
    AuthSessionResponse,
    AuthStatusResponse,
    AuthUser,
    ChangePasswordRequest,
    ChessHistoryArchive,
    DeleteAccountRequest,
    LoginRequest,
    ProfileUpdateRequest,
    RegisterRequest,
    RegisterResponse,
    ResetPasswordRequest,
)
from backend.app.services.common import _utc_now

router = APIRouter()


def _to_auth_user(row: dict[str, Any]) -> AuthUser:
    return AuthUser(
        user_id=str(row["user_id"]),
        username=str(row["username"]),
        is_admin=bool(row["is_admin"]),
        avatar_url=str(row["avatar_url"]) if row.get("avatar_url") else None,
        tos_version=str(row["tos_version"]),
        privacy_version=str(row["privacy_version"]),
        tos_accepted_at=str(row["tos_accepted_at"]),
        terms_version=str(row["terms_version"]),
        terms_accepted_at=str(row["terms_accepted_at"]),
        created_at=str(row["created_at"]),
    )


@router.get("/api/auth/altcha-challenge")
async def auth_challenge(request: Request, response: Response) -> dict[str, Any]:
    with closing(get_connection(request.app.state.db_path)) as conn:
        check_rate_limit(conn, request, "challenge", 30)
    response.headers["Cache-Control"] = "no-store"
    return issue_challenge(request)


@router.post("/api/auth/register", response_model=RegisterResponse)
async def auth_register(request: Request, response: Response, payload: RegisterRequest) -> RegisterResponse:
    if (
        {"terms_accepted", "accepted_tos"} <= payload.model_fields_set
        and payload.terms_accepted != payload.accepted_tos
    ):
        raise HTTPException(422, "Terms acceptance fields must agree.")
    if not (payload.terms_accepted or payload.accepted_tos):
        raise HTTPException(400, "You must accept the terms and acknowledge the privacy policy.")
    try:
        username = validate_username(payload.username)
        password = validate_password(payload.password)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    with closing(get_connection(request.app.state.db_path)) as conn:
        check_rate_limit(conn, request, "register", 10)
        consume_challenge(conn, request, payload.altcha)
        if get_user_by_username(conn, username) is not None:
            raise HTTPException(409, "That username is already taken.")
        password_hash = await hash_password(password, request)
        codes = recovery_codes()
        hashes = [await hash_password(code, request) for code in codes]
        try:
            admin_username = os.getenv("ADMIN_USERNAME", "").strip().lower()
            if admin_username:
                is_admin = username.lower() == admin_username
            else:
                claim = conn.execute(adapt_query("""
                    INSERT INTO auth_admin_bootstrap (slot) VALUES (1)
                    ON CONFLICT (slot) DO NOTHING
                """))
                is_admin = claim.rowcount == 1
            user = create_user(
                conn, username=username, password_hash=password_hash,
                tos_version=TOS_VERSION, privacy_version=PRIVACY_VERSION, is_admin=is_admin,
            )
            uid = str(user["user_id"])
            conn.executemany(adapt_query("INSERT INTO recovery_codes (user_id, code_hash) VALUES (?, ?)"),
                             [(uid, value) for value in hashes])
            token = issue_session(conn, uid)
            conn.commit()
        except sqlite3.IntegrityError as exc:
            conn.rollback()
            if get_user_by_username(conn, username) is not None:
                raise HTTPException(409, "That username is already taken.") from exc
            raise
    response.headers["Cache-Control"] = "no-store"
    set_auth_cookie(response, token)
    return RegisterResponse(authenticated=True, user=_to_auth_user(user), recovery_codes=codes)


@router.post("/api/auth/login", response_model=AuthSessionResponse)
async def auth_login(request: Request, response: Response, payload: LoginRequest) -> AuthSessionResponse:
    username = payload.username.strip()
    with closing(get_connection(request.app.state.db_path)) as conn:
        check_rate_limit(conn, request, "login", 10)
        consume_challenge(conn, request, payload.altcha)
        user = get_user_by_username(conn, username)
        if user is None or not await verify_password(payload.password, str(user["password_hash"]), request):
            raise HTTPException(401, "Invalid username or password.")
        if not lock_verified_credentials(conn, str(user["user_id"]), str(user["password_hash"])):
            raise HTTPException(401, "Invalid username or password.")
        revoke_session(conn, request)
        token = issue_session(conn, str(user["user_id"]))
        conn.commit()
    set_auth_cookie(response, token)
    return AuthSessionResponse(authenticated=True, user=_to_auth_user(user))


@router.post("/api/auth/logout", response_model=AuthStatusResponse)
def auth_logout(request: Request, response: Response) -> AuthStatusResponse:
    with closing(get_connection(request.app.state.db_path)) as conn:
        scope = getattr(request.state, "guest_scope", None)
        if get_current_user_optional(request, conn) is None:
            if scope is not None:
                delete_guest_scope_data(conn, scope)
            request.state.clear_guest_cookie = scope is not None
            temporary = request.app.state.ephemeral_games
            for game_id, entry in list(temporary.items()):
                if entry.get("owner_user_id") == scope:
                    temporary.pop(game_id, None)
        revoke_session(conn, request)
        conn.commit()
    clear_auth_cookie(response)
    return AuthStatusResponse(status="logged_out")


@router.get("/api/auth/me", response_model=AuthSessionResponse)
def auth_me(request: Request) -> AuthSessionResponse:
    resolved_db: Path = request.app.state.db_path
    with closing(get_connection(resolved_db)) as conn:
        user_row = get_current_user_optional(request, conn)
    if user_row is None:
        return AuthSessionResponse(authenticated=False, user=None)
    return AuthSessionResponse(authenticated=True, user=_to_auth_user(user_row))


@router.patch("/api/auth/profile", response_model=AuthSessionResponse)
def auth_update_profile(
    request: Request,
    payload: ProfileUpdateRequest,
) -> AuthSessionResponse:
    resolved_db: Path = request.app.state.db_path
    with closing(get_connection(resolved_db)) as conn:
        user_row = require_current_user(request, conn)
        uid = str(user_row["user_id"])

        next_username: str | None = None
        if "username" in payload.model_fields_set and payload.username is not None:
            try:
                next_username = validate_username(payload.username)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            existing_u = get_user_by_username(conn, next_username)
            if existing_u is not None and str(existing_u["user_id"]) != uid:
                raise HTTPException(
                    status_code=409,
                    detail="That username is already taken.",
                )

        avatar_provided = "avatar_url" in payload.model_fields_set
        next_avatar: str | None = None
        if avatar_provided and payload.avatar_url is not None:
            cleaned_av = payload.avatar_url.strip()
            if cleaned_av and not (
                cleaned_av.startswith("https://")
                or cleaned_av.startswith("http://")
                or cleaned_av.startswith("data:image/")
            ):
                raise HTTPException(
                    status_code=400,
                    detail="Avatar URL must start with https://, http://, or data:image/.",
                )
            next_avatar = cleaned_av or None

        updated = update_user_profile(
            conn,
            uid,
            username=next_username,
            avatar_url=next_avatar,
            avatar_provided=avatar_provided,
        )
        conn.commit()
        assert updated is not None
        return AuthSessionResponse(authenticated=True, user=_to_auth_user(updated))


@router.post("/api/auth/change-password", response_model=AuthStatusResponse)
async def auth_change_password(
    request: Request, response: Response, payload: ChangePasswordRequest,
) -> AuthStatusResponse:
    with closing(get_connection(request.app.state.db_path)) as conn:
        check_rate_limit(conn, request, "change-password", 8)
        user = require_current_user(request, conn)
        consume_challenge(conn, request, payload.altcha)
        if not await verify_password(payload.current_password, str(user["password_hash"]), request):
            raise HTTPException(400, "Current password is incorrect.")
        try:
            password = validate_password(payload.new_password)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        uid = str(user["user_id"])
        password_hash = await hash_password(password, request)
        if not lock_verified_credentials(conn, uid, str(user["password_hash"])):
            raise HTTPException(409, "Your password changed. Sign in again.")
        update_user_password(conn, uid, password_hash)
        revoke_sessions(conn, uid)
        token = issue_session(conn, uid)
        conn.commit()
    set_auth_cookie(response, token)
    return AuthStatusResponse(status="password_changed")


@router.post("/api/auth/reset-password", response_model=AuthStatusResponse)
async def auth_reset_password(
    request: Request, response: Response, payload: ResetPasswordRequest,
) -> AuthStatusResponse:
    try:
        password = validate_password(payload.new_password)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    with closing(get_connection(request.app.state.db_path)) as conn:
        check_rate_limit(conn, request, "reset-password", 6)
        consume_challenge(conn, request, payload.altcha)
        user = get_user_by_username(conn, payload.username)
        if user is None:
            raise HTTPException(400, "Invalid or used recovery code.")
        uid = str(user["user_id"])
        rows = conn.execute(adapt_query(
            "SELECT code_hash FROM recovery_codes WHERE user_id = ? AND used_at IS NULL"
        ), (uid,)).fetchall()
        submitted = payload.recovery_code.strip().upper()
        for row in rows:
            if await verify_password(submitted, str(row["code_hash"]), request):
                matched = str(row["code_hash"])
                break
        else:
            raise HTTPException(400, "Invalid or used recovery code.")
        password_hash = await hash_password(password, request)
        consumed = conn.execute(adapt_query("""
            UPDATE recovery_codes SET used_at = ? WHERE user_id = ? AND code_hash = ? AND used_at IS NULL
        """), (int(time.time()), uid, matched))
        if consumed.rowcount != 1:
            raise HTTPException(400, "Invalid or used recovery code.")
        update_user_password(conn, uid, password_hash)
        revoke_sessions(conn, uid)
        conn.commit()
    clear_auth_cookie(response)
    return AuthStatusResponse(status="password_reset")


@router.delete("/api/auth/account", response_model=AuthStatusResponse)
async def auth_delete_account(
    request: Request,
    response: Response,
    payload: DeleteAccountRequest,
) -> AuthStatusResponse:
    resolved_db: Path = request.app.state.db_path
    with closing(get_connection(resolved_db)) as conn:
        user_row = require_current_user(request, conn)
        check_rate_limit(conn, request, "delete-account", 6)
        consume_challenge(conn, request, payload.altcha)
        if not await verify_password(payload.password, str(user_row["password_hash"]), request):
            raise HTTPException(
                status_code=400,
                detail="Incorrect password. Account deletion cancelled.",
            )
        uid = str(user_row["user_id"])
        if not lock_verified_credentials(conn, uid, str(user_row["password_hash"])):
            raise HTTPException(409, "Your password changed. Sign in again.")
        delete_user_account_data(conn, uid)
        conn.commit()

    request.app.state.ordinary_coaching.purge_owner(uid)

    # Scrub any in-memory ephemeral Paste PGN games owned by this deleted user
    ephemeral_store: dict[str, dict[str, Any]] = request.app.state.ephemeral_games
    for gid in [
        k for k, v in ephemeral_store.items() if v.get("owner_user_id") == uid
    ]:
        ephemeral_store.pop(gid, None)

    clear_auth_cookie(response)
    return AuthStatusResponse(status="account_deleted")


@router.get("/api/backup/guest", response_model=ChessHistoryArchive)
def guest_chess_history(request: Request, response: Response) -> ChessHistoryArchive:
    """A guest can explicitly export their own games, including on a single-user local server."""
    with closing(get_connection(request.app.state.db_path)) as conn:
        if get_current_user_optional(request, conn) is not None:
            raise HTTPException(409, "The signed-in account changed. Refresh before exporting.")
        scope = getattr(request.state, "guest_scope", None)
        archive = export_chess_history(conn, scope)
        for rows in archive.values():
            for row in rows:
                row.pop("user_id", None)
        stats = compute_leaks_analytics(conn, user_id=scope)
    response.headers["Cache-Control"] = "no-store"
    return ChessHistoryArchive(
        user_id="guest", username="Guest", archived_at=_utc_now().isoformat(), stats=stats, **archive,
    )


@router.get("/api/auth/chess-history", response_model=ChessHistoryArchive)
def auth_chess_history(request: Request, response: Response) -> ChessHistoryArchive:
    with closing(get_connection(request.app.state.db_path)) as conn:
        user = require_current_user(request, conn)
        uid = str(user["user_id"])
        archive = export_chess_history(conn, uid)
        stats = compute_leaks_analytics(conn, user_id=uid)
    response.headers["Cache-Control"] = "no-store"
    return ChessHistoryArchive(
        user_id=uid, username=str(user["username"]), archived_at=_utc_now().isoformat(),
        stats=stats, **archive,
    )
