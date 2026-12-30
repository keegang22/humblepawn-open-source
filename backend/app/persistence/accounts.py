"""Account lifecycle, consent, export and encrypted keys."""

from __future__ import annotations

import sqlite3
import uuid
from typing import Any

from backend.app.persistence.matches import clear_match
from backend.app.persistence.adapter import _user_scope_clause, _utc_now_iso, adapt_query


def create_user(
    conn: sqlite3.Connection,
    *,
    username: str,
    password_hash: str,
    tos_version: str,
    privacy_version: str,
    is_admin: bool = False,
    avatar_url: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Insert a new user record and return the created row."""
    now = _utc_now_iso()
    uid = user_id or uuid.uuid4().hex
    clean_username = username.strip()

    conn.execute(
        adapt_query(
            """
            INSERT INTO users (
                user_id, username, username_lower, password_hash,
                is_admin, avatar_url,
                tos_version, privacy_version, tos_accepted_at, terms_version, terms_accepted_at,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """
        ),
        (
            uid,
            clean_username,
            clean_username.lower(),
            password_hash,
            int(is_admin),
            avatar_url,
            tos_version,
            privacy_version,
            now,
            tos_version,
            now,
            now,
            now,
        ),
    )
    row = get_user_by_id(conn, uid)
    assert row is not None
    return row


def get_user_by_id(conn: sqlite3.Connection, user_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        adapt_query("SELECT user_id, username, username_lower, password_hash, is_admin, avatar_url, tos_version, privacy_version, tos_accepted_at, terms_version, terms_accepted_at, created_at, updated_at FROM users WHERE user_id = ?"), (user_id,)
    ).fetchone()
    return dict(row) if row is not None else None


def get_user_by_username(conn: sqlite3.Connection, username: str) -> dict[str, Any] | None:
    row = conn.execute(
        adapt_query("SELECT user_id, username, username_lower, password_hash, is_admin, avatar_url, tos_version, privacy_version, tos_accepted_at, terms_version, terms_accepted_at, created_at, updated_at FROM users WHERE username_lower = ?"),
        (username.strip().lower(),),
    ).fetchone()
    return dict(row) if row is not None else None


def update_user_profile(
    conn: sqlite3.Connection,
    user_id: str,
    *,
    username: str | None = None,
    avatar_url: str | None = None,
    avatar_provided: bool = False,
) -> dict[str, Any] | None:
    """Update username or avatar URL for an existing user."""
    existing = get_user_by_id(conn, user_id)
    if existing is None:
        return None

    next_username = username.strip() if username is not None else str(existing["username"])
    next_username_lower = next_username.lower()

    next_avatar = (
        (avatar_url.strip() if avatar_url and avatar_url.strip() else None)
        if avatar_provided
        else existing.get("avatar_url")
    )
    now = _utc_now_iso()

    conn.execute(
        adapt_query(
            """
            UPDATE users
            SET username = ?,
                username_lower = ?,
                avatar_url = ?,
                updated_at = ?
            WHERE user_id = ?
            """
        ),
        (
            next_username,
            next_username_lower,
            next_avatar,
            now,
            user_id,
        ),
    )
    return get_user_by_id(conn, user_id)


def update_user_password(
    conn: sqlite3.Connection,
    user_id: str,
    new_password_hash: str,
) -> None:
    conn.execute(
        adapt_query("UPDATE users SET password_hash = ?, updated_at = ? WHERE user_id = ?"),
        (new_password_hash, _utc_now_iso(), user_id),
    )


def lock_verified_credentials(conn: sqlite3.Connection, user_id: str, verified_hash: str) -> bool:
    """Prevent a concurrent password reset committing between verification and mutation."""
    # No-op UPDATE acquires a row lock in Postgres until commit so concurrent resets serialize.
    changed = conn.execute(adapt_query("""
        UPDATE users SET password_hash = password_hash WHERE user_id = ? AND password_hash = ?
    """), (user_id, verified_hash))
    return changed.rowcount == 1


def _forget_provider_calls(conn: sqlite3.Connection, owner: str) -> None:
    """Drop own-key reservations. Keep server-funded holds against the shared limit, unnamed."""
    conn.execute(adapt_query("DELETE FROM provider_calls WHERE user_id = ? AND funding = 'byok'"), (owner,))
    conn.execute(adapt_query("UPDATE provider_calls SET user_id = NULL WHERE user_id = ?"), (owner,))


def delete_user_account_data(conn: sqlite3.Connection, user_id: str) -> None:
    """Permanently wipe a user and all associated account tables."""
    # De-identify server spending so deleting accounts cannot reset shared limits.
    conn.execute(adapt_query("DELETE FROM api_spend_log WHERE user_id = ? AND funding = 'byok'"), (user_id,))
    conn.execute(adapt_query(
        "UPDATE api_spend_log SET user_id = NULL, provider = NULL WHERE user_id = ?"
    ), (user_id,))
    _forget_provider_calls(conn, user_id)
    conn.execute(adapt_query("DELETE FROM drill_queue WHERE user_id = ?"), (user_id,))
    conn.execute(adapt_query("DELETE FROM critical_moments WHERE user_id = ?"), (user_id,))
    conn.execute(adapt_query("DELETE FROM longitudinal_reviews WHERE player_id = ?"), (user_id,))
    conn.execute(adapt_query("DELETE FROM longitudinal_opportunities WHERE player_id = ?"), (user_id,))
    conn.execute(adapt_query("DELETE FROM longitudinal_exercises WHERE player_id = ?"), (user_id,))
    conn.execute(adapt_query("DELETE FROM longitudinal_consent WHERE player_id = ?"), (user_id,))
    conn.execute(
        adapt_query(
            "DELETE FROM game_analysis WHERE game_id IN (SELECT game_id FROM games WHERE user_id = ?)"
        ),
        (user_id,),
    )
    conn.execute("DELETE FROM public_game_ids WHERE owner = ?", (user_id,))
    conn.execute("DELETE FROM archive_jobs WHERE owner = ?", (user_id,))
    conn.execute(adapt_query("DELETE FROM games WHERE user_id = ?"), (user_id,))
    clear_match(conn, user_id)
    conn.execute(adapt_query("DELETE FROM user_settings WHERE user_id = ?"), (user_id,))
    conn.execute(adapt_query("DELETE FROM user_api_keys WHERE user_id = ?"), (user_id,))
    conn.execute(adapt_query("DELETE FROM users WHERE user_id = ?"), (user_id,))


def delete_guest_scope_data(conn: sqlite3.Connection, guest_scope: str) -> None:
    """Delete all server records scoped to a guest when that guest logs out."""
    if not guest_scope.startswith("guest_"):
        raise ValueError("Guest scope is invalid.")
    conn.execute(adapt_query("DELETE FROM api_spend_log WHERE user_id = ?"), (guest_scope,))
    _forget_provider_calls(conn, guest_scope)
    conn.execute(adapt_query("DELETE FROM drill_queue WHERE user_id = ?"), (guest_scope,))
    conn.execute(adapt_query("DELETE FROM critical_moments WHERE user_id = ?"), (guest_scope,))
    conn.execute(adapt_query("DELETE FROM game_analysis WHERE game_id IN (SELECT game_id FROM games WHERE user_id = ?)"),
                 (guest_scope,))
    conn.execute("DELETE FROM public_game_ids WHERE owner = ?", (guest_scope,))
    conn.execute("DELETE FROM archive_jobs WHERE owner = ?", (guest_scope,))
    conn.execute(adapt_query("DELETE FROM games WHERE user_id = ?"), (guest_scope,))
    clear_match(conn, guest_scope)
    conn.execute(adapt_query("DELETE FROM user_settings WHERE user_id = ?"), (guest_scope,))


def export_chess_history(conn: sqlite3.Connection, user_id: str | None) -> dict[str, list[dict[str, Any]]]:
    """Only chess records from this account or guest, excluding transient and demo games."""
    game_scope, params = _user_scope_clause("g", user_id)
    game_filter = f"{game_scope} AND g.is_ephemeral = 0 AND g.is_seed = 0"
    rows = conn.execute(adapt_query(f"""
        SELECT g.* FROM games g WHERE {game_filter} ORDER BY g.created_at DESC, g.game_id
    """), params).fetchall()
    archive = {"games": [dict(row) for row in rows]}
    for category, table in (
        ("analysis", "game_analysis"), ("moments", "critical_moments"), ("drills", "drill_queue")
    ):
        conditions, arguments = game_filter, params
        if category != "analysis":
            item_scope, item_params = _user_scope_clause("item", user_id)
            conditions += f" AND {item_scope} AND item.is_ephemeral = 0 AND item.is_seed = 0"
            arguments = [*params, *item_params]
        version_fields = ", v.retired_at, v.retirement_reason" if category == "drills" else ""
        version_join = "LEFT JOIN drill_versions v ON v.drill_id = item.drill_id" if category == "drills" else ""
        rows = conn.execute(adapt_query(f"""
            SELECT item.*{version_fields} FROM {table} item JOIN games g ON g.game_id = item.game_id
            {version_join}
            WHERE {conditions}
        """), arguments).fetchall()
        archive[category] = [dict(row) for row in rows]
    return archive


def list_user_api_keys(conn: sqlite3.Connection, user_id: str) -> list[dict[str, Any]]:
    """Return safe key metadata ONLY (never returns encrypted_key or plaintext)."""
    rows = conn.execute(
        adapt_query(
            """
            SELECT provider, key_last4, budget_cap_usd, updated_at
            FROM user_api_keys
            WHERE user_id = ?
            ORDER BY provider ASC
            """
        ),
        (user_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def get_user_api_key_record(
    conn: sqlite3.Connection,
    user_id: str,
    provider: str,
) -> dict[str, Any] | None:
    """Internal lookup returning encrypted_key for in-memory decryption only."""
    row = conn.execute(
        adapt_query(
            "SELECT * FROM user_api_keys WHERE user_id = ? AND provider = ?"
        ),
        (user_id, provider),
    ).fetchone()
    return dict(row) if row is not None else None


def upsert_user_api_key(
    conn: sqlite3.Connection,
    *,
    user_id: str,
    provider: str,
    encrypted_key: str,
    key_last4: str,
    budget_cap_usd: float | None = None,
) -> dict[str, Any]:
    now = _utc_now_iso()
    conn.execute(
        adapt_query(
            """
            INSERT INTO user_api_keys (
                user_id, provider, encrypted_key, key_last4, budget_cap_usd, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, provider) DO UPDATE SET
                encrypted_key = excluded.encrypted_key,
                key_last4 = excluded.key_last4,
                budget_cap_usd = excluded.budget_cap_usd,
                updated_at = excluded.updated_at
            """
        ),
        (user_id, provider, encrypted_key, key_last4, budget_cap_usd, now),
    )
    return {
        "provider": provider,
        "key_last4": key_last4,
        "budget_cap_usd": budget_cap_usd,
        "updated_at": now,
    }


def update_user_api_key_budget(
    conn: sqlite3.Connection,
    *,
    user_id: str,
    provider: str,
    budget_cap_usd: float | None,
) -> dict[str, Any] | None:
    existing = get_user_api_key_record(conn, user_id, provider)
    if existing is None:
        return None
    now = _utc_now_iso()
    conn.execute(
        adapt_query(
            """
            UPDATE user_api_keys
            SET budget_cap_usd = ?, updated_at = ?
            WHERE user_id = ? AND provider = ?
            """
        ),
        (budget_cap_usd, now, user_id, provider),
    )
    return {
        "provider": provider,
        "key_last4": str(existing["key_last4"]),
        "budget_cap_usd": budget_cap_usd,
        "updated_at": now,
    }


def delete_user_api_key(conn: sqlite3.Connection, user_id: str, provider: str) -> bool:
    cur = conn.execute(
        adapt_query("DELETE FROM user_api_keys WHERE user_id = ? AND provider = ?"),
        (user_id, provider),
    )
    return cur.rowcount > 0
