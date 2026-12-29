"""Account and local guest preferences."""

from __future__ import annotations

import sqlite3
from typing import Any

from backend.app.persistence.adapter import _utc_now_iso, adapt_query

DEFAULT_USER_SETTINGS: dict[str, Any] = {
    "chesscom_username": "",
    "lichess_username": "",
    "target_elo_band": "1400-1800",
    "user_elo": 1500,
}


def get_user_settings(
    conn: sqlite3.Connection,
    *,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Return persisted user settings for the active user merged with project defaults."""
    scoped_uid = user_id or ""
    settings = dict(DEFAULT_USER_SETTINGS)
    rows = conn.execute(
        adapt_query(
            """
            SELECT key, value
            FROM user_settings
            WHERE user_id = ? AND is_ephemeral = 0 AND is_seed = 0
            """
        ),
        (scoped_uid,),
    ).fetchall()
    for row in rows:
        key = str(row["key"])
        val = str(row["value"])
        if key == "user_elo":
            try:
                settings[key] = int(val)
            except ValueError:
                settings[key] = DEFAULT_USER_SETTINGS["user_elo"]
        elif key in DEFAULT_USER_SETTINGS:
            settings[key] = val
    return settings


def upsert_user_settings(
    conn: sqlite3.Connection,
    updates: dict[str, Any],
    *,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Persist one or more user settings keys for the active user and return updated settings."""
    scoped_uid = user_id or ""
    now = _utc_now_iso()
    for key, val in updates.items():
        if key not in DEFAULT_USER_SETTINGS:
            continue
        stored = str(val if val is not None else "")
        conn.execute(
            adapt_query(
                """
                INSERT INTO user_settings (user_id, key, value, updated_at, is_ephemeral, is_seed)
                VALUES (?, ?, ?, ?, 0, 0)
                ON CONFLICT(user_id, key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """
            ),
            (scoped_uid, key, stored, now),
        )
    return get_user_settings(conn, user_id=user_id)
