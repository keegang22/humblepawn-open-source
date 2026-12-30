"""Platform previews, PGN parsing and import ownership."""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections import OrderedDict
from contextlib import closing
from datetime import timezone
from threading import Lock
from uuid import uuid4
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
import httpx

from backend.app.auth import check_rate_limit
from backend.app.db import get_connection, get_game, get_user_settings
from backend.app.dependencies import (
    _active_user_id,
    _scope_game_id_for_user,
)
from backend.app.importers import (
    LichessUserNotFoundError,
    fetch_chesscom_games,
    fetch_lichess_games,
    is_demo_game,
    parse_pgn,
    save_imported_game,
)
from backend.app.services.matches import load_saved_match
from backend.app.schemas import (
    GameImportRequest,
    GameImportResponse,
    RemoteGamePreview,
    RemoteGamesResponse,
)

router = APIRouter()


class RemotePreviews:
    """Short-lived, owner-bound fingerprints of records returned by platform fetches."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._entries: OrderedDict[tuple[str | None, bytes], float] = OrderedDict()

    @staticmethod
    def _digest(payload: GameImportRequest) -> bytes:
        return hashlib.sha256(payload.model_dump_json().encode()).digest()

    def remember(self, owner: str | None, response: RemoteGamesResponse) -> None:
        for game in response.games:
            record = GameImportRequest(
                source=response.source, username=response.username, game_id=game.game_id,
                user_color=game.user_color, pgn=game.pgn, time_control=game.time_control,
                opening_eco=game.opening_eco, opening_name=game.opening_name, created_at=game.created_at,
            )
            key = owner, self._digest(record)
            with self._lock:
                self._entries[key] = time.monotonic() + 1800
                self._entries.move_to_end(key)
                if len(self._entries) > 4096:
                    self._entries.popitem(last=False)

    def accepts(self, owner: str | None, payload: GameImportRequest) -> bool:
        key = owner, self._digest(payload)
        with self._lock:
            return self._entries.get(key, 0) > time.monotonic()


def _record_previews(request: Request, response: RemoteGamesResponse) -> RemoteGamesResponse:
    with closing(get_connection(request.app.state.db_path)) as conn:
        owner = _active_user_id(request, conn)
    request.app.state.remote_previews.remember(owner, response)
    return response


def _handle_remote_fetch_error(exc: Exception, platform: str, username: str) -> HTTPException:
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, LichessUserNotFoundError):
        return HTTPException(
            status_code=404,
            detail=f"Player '{username}' was not found on Lichess.",
        )
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code == 429:
            return HTTPException(
                status_code=429,
                detail=f"Rate-limited by {platform}. Please wait a moment and try again.",
            )
        if code == 404 and platform == "Chess.com":
            return HTTPException(
                status_code=404,
                detail=f"Player '{username}' was not found on {platform}.",
            )
        return HTTPException(
            status_code=502,
            detail=(
                f"{platform} API returned an upstream error (status {code})."
                if code == 404
                else f"{platform} API returned unexpected status {code}."
            ),
        )
    if isinstance(exc, httpx.RequestError):
        return HTTPException(
            status_code=503,
            detail=f"Could not reach {platform} right now. Check your network connection.",
        )
    return HTTPException(status_code=500, detail=f"Unexpected {platform} import error.")


def _limit_remote_fetches(request: Request) -> None:
    """Each preview makes outbound requests to a chess platform on the caller's behalf."""
    with closing(get_connection(request.app.state.db_path)) as conn:
        check_rate_limit(conn, request, "remote-games", 30)


@router.get("/api/games/remote/chesscom/{username}", response_model=RemoteGamesResponse)
async def fetch_remote_chesscom(
    request: Request,
    username: str,
    limit: int = Query(default=20, ge=1, le=50),
) -> RemoteGamesResponse:
    _limit_remote_fetches(request)
    client: httpx.Client | None = getattr(request.app.state, "http_client", None)
    try:
        imported_games = await asyncio.to_thread(
            fetch_chesscom_games, username, limit=limit, client=client
        )
    except Exception as exc:
        raise _handle_remote_fetch_error(exc, "Chess.com", username) from exc

    previews = [
        RemoteGamePreview(
            game_id=g.game_id,
            source="chesscom",
            pgn=g.pgn,
            white=g.white,
            black=g.black,
            user_color=g.user_color,
            result=g.result,
            time_control=g.time_control,
            opening_eco=g.opening_eco,
            opening_name=g.opening_name,
            total_plies=len(g.moves),
            created_at=g.created_at,
        )
        for g in imported_games
    ]
    return await asyncio.to_thread(
        _record_previews, request, RemoteGamesResponse(source="chesscom", username=username.strip(), games=previews)
    )


@router.get("/api/games/remote/lichess/{username}", response_model=RemoteGamesResponse)
async def fetch_remote_lichess(
    request: Request,
    username: str,
    limit: int = Query(default=20, ge=1, le=50),
) -> RemoteGamesResponse:
    _limit_remote_fetches(request)
    client: httpx.Client | None = getattr(request.app.state, "http_client", None)
    try:
        imported_games = await asyncio.to_thread(
            fetch_lichess_games, username, limit=limit, client=client
        )
    except Exception as exc:
        raise _handle_remote_fetch_error(exc, "Lichess", username) from exc

    previews = [
        RemoteGamePreview(
            game_id=g.game_id,
            source="lichess",
            pgn=g.pgn,
            white=g.white,
            black=g.black,
            user_color=g.user_color,
            result=g.result,
            time_control=g.time_control,
            opening_eco=g.opening_eco,
            opening_name=g.opening_name,
            total_plies=len(g.moves),
            created_at=g.created_at,
        )
        for g in imported_games
    ]
    return await asyncio.to_thread(
        _record_previews, request, RemoteGamesResponse(source="lichess", username=username.strip(), games=previews)
    )


@router.post("/api/games/import", response_model=GameImportResponse)
def import_game(request: Request, payload: GameImportRequest) -> GameImportResponse:
    resolved_db: Path = request.app.state.db_path
    with closing(get_connection(resolved_db)) as conn, conn:
        active_uid = _active_user_id(request, conn)
        if payload.game_id and (
            payload.game_id.startswith(("u_", "guest_", "temp_", "match_"))
            or any(char in payload.game_id for char in "/?#\\")
        ):
            raise HTTPException(400, "Supply an unscoped platform game ID.")
        temporary = payload.is_ephemeral or (payload.source == "pgn" and payload.match is None)
        if payload.match is not None:
            if (payload.source != "pgn" or payload.is_ephemeral or any(value is not None for value in (
                payload.game_id, payload.username, payload.time_control, payload.opening_eco,
                payload.opening_name, payload.created_at,
            ))):
                raise HTTPException(400, "Conflicting saved match import fields.")
            try:
                saved = load_saved_match(conn, active_uid, lock_revision=payload.match)
            except ValueError as exc:
                raise HTTPException(409, "The saved match failed validation.") from exc
            if (saved is None or not saved.position.game_over or saved.position.pgn != payload.pgn
                    or payload.user_color != saved.settings.user_color):
                raise HTTPException(409, "Reopen Play AI and select a completed saved match.")
            payload = GameImportRequest(
                game_id=f"match_{saved.session_id}_{saved.revision}",
                pgn=saved.position.pgn, user_color=saved.settings.user_color,
            )
        elif not temporary and not request.app.state.remote_previews.accepts(active_uid, payload):
            raise HTTPException(409, "Remote game does not match a current preview. Fetch games again.")

        settings = get_user_settings(conn, user_id=active_uid)

        try:
            imported = parse_pgn(
                payload.pgn,
                source=payload.source,
                username=payload.username,
                user_color=payload.user_color,
                game_id=payload.game_id,
                time_control=payload.time_control,
                opening_eco=payload.opening_eco,
                opening_name=payload.opening_name,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if not imported.moves:
            raise HTTPException(status_code=400, detail="PGN contains no legal moves")

        # If source='pgn' and color wasn't matched yet, check saved platform usernames
        resolved_color = imported.user_color
        if payload.source == "pgn" and resolved_color is None and payload.user_color is None:
            for candidate_user in (
                str(settings.get("chesscom_username") or ""),
                str(settings.get("lichess_username") or ""),
            ):
                if not candidate_user:
                    continue
                target = candidate_user.strip().lower()
                if imported.white.strip().lower() == target:
                    resolved_color = "white"
                    break
                if imported.black.strip().lower() == target:
                    resolved_color = "black"
                    break

        if payload.created_at and payload.source in ("chesscom", "lichess"):
            stamp = payload.created_at
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            imported = imported.model_copy(update={"created_at": stamp.astimezone(timezone.utc).isoformat()})

        if not temporary and is_demo_game(imported):
            raise HTTPException(400, "Demo games can only be analyzed temporarily.")
        raw_id = f"temp_{uuid4().hex}" if temporary else imported.game_id
        scoped_game_id = _scope_game_id_for_user(raw_id, active_uid)
        if resolved_color != imported.user_color or scoped_game_id != imported.game_id:
            imported = imported.model_copy(
                update={"user_color": resolved_color, "game_id": scoped_game_id}
            )

        if temporary:
            ephemeral_store: dict[str, dict[str, Any]] = (
                request.app.state.ephemeral_games
            )
            ephemeral_store[imported.game_id] = {
                "owner_user_id": active_uid,
                "game": {**imported.to_db_dict(), "is_ephemeral": True},
                "analysis": None,
                "critical_moments": {},
            }
            return GameImportResponse(
                game_id=imported.game_id,
                already_existed=False,
                white=imported.white,
                black=imported.black,
                user_color=resolved_color,
                result=imported.result,
                opening_eco=imported.opening_eco,
                opening_name=imported.opening_name,
                total_plies=len(imported.moves),
                is_ephemeral=True,
            )

        existing = get_game(
            conn, imported.game_id, user_id=active_uid, enforce_scope=True
        )
        already_existed = existing is not None
        if existing is not None:
            if any(existing[field] != getattr(imported, field) for field in (
                "source", "pgn", "user_color", "white", "black", "result",
            )):
                raise HTTPException(409, "Saved game conflicts with this import.")
        else:
            try:
                save_imported_game(conn, imported, user_id=active_uid)
            except ValueError as exc:
                raise HTTPException(409, "Saved game conflicts with this import.") from exc

    return GameImportResponse(
        game_id=imported.game_id,
        already_existed=already_existed,
        white=imported.white,
        black=imported.black,
        user_color=resolved_color,
        result=imported.result,
        opening_eco=imported.opening_eco,
        opening_name=imported.opening_name,
        total_plies=len(imported.moves),
        is_ephemeral=False,
    )
