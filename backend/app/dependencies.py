"""Request ownership, access to temporary imports and BYOK selection."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request

from backend.app.auth import get_current_user_optional
from backend.app.pricing import ProviderName


def _active_user_id(request: Request, conn: Any) -> str | None:
    user = get_current_user_optional(request, conn)
    if user is not None:
        return str(user["user_id"])
    return getattr(request.state, "guest_scope", None)


def _scope_game_id_for_user(raw_game_id: str, user_id: str | None) -> str:
    """Namespace persistent/ephemeral game IDs for signed-in users to prevent cross-account PK collisions."""
    if not user_id:
        return raw_game_id
    if user_id.startswith("guest_"):
        return f"guest_{user_id[6:30]}_{raw_game_id}"
    prefix = f"u_{user_id[:12]}_"
    if raw_game_id.startswith(prefix):
        return raw_game_id
    return f"{prefix}{raw_game_id}"


def _get_ephemeral_entry(
    request: Request,
    game_id: str,
    active_user_id: str | None,
) -> dict[str, Any] | None:
    entry = request.app.state.ephemeral_games.get(game_id)
    temporary_id = game_id.startswith(_scope_game_id_for_user("temp_", active_user_id))
    if entry is None and not temporary_id:
        return None
    if (not temporary_id or not isinstance(entry, dict) or "owner_user_id" not in entry
            or entry["owner_user_id"] != active_user_id or not isinstance(entry.get("game"), dict)
            or entry["game"].get("game_id") != game_id or entry["game"].get("is_ephemeral") is not True):
        raise HTTPException(404, "Temporary game not found.")
    return entry


def _resolve_byok_headers(
    request: Request,
) -> tuple[str | None, ProviderName, str | None]:
    """Extract guest BYOK credentials from HTTP headers without prefix restriction or persistence."""
    raw_key = (request.headers.get("X-BYOK-API-Key") or "").strip()
    api_key = raw_key if raw_key else None
    raw_provider = (request.headers.get("X-BYOK-Provider") or "gemini").strip().lower()
    if raw_provider not in ("gemini", "openai"):
        raise HTTPException(
            status_code=400,
            detail="Invalid X-BYOK-Provider header; expected 'gemini' or 'openai'.",
        )
    provider: ProviderName = "openai" if raw_provider == "openai" else "gemini"
    raw_model = (request.headers.get("X-BYOK-Model") or "").strip()
    model_override = raw_model if raw_model else None
    return api_key, provider, model_override
