"""Upgrades for local databases created by earlier versions."""

from __future__ import annotations

import sqlite3

from backend.app.persistence.adapter import _utc_now_iso
from backend.app.persistence.schema import USERS_COLUMNS_SQL


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    return {
        str(row["name"])
        for row in conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    }


def upgrade_spend_log(conn: sqlite3.Connection, *, postgres: bool) -> None:
    """Existing calls cannot be attributed to a user or key retrospectively."""
    columns = {} if postgres else _table_columns(conn, "api_spend_log")
    for name, kind in (
        ("user_id", "TEXT"), ("provider", "TEXT"), ("funding", "TEXT"),
        ("reasoning_tokens", "INTEGER"), ("cost_units", "BIGINT"),
    ):
        if name not in columns:
            guard = "IF NOT EXISTS " if postgres else ""
            conn.execute(f"ALTER TABLE api_spend_log ADD COLUMN {guard}{name} {kind}")


def upgrade_terms_acceptance(conn: sqlite3.Connection, *, postgres: bool) -> None:
    """Copy the historical clickwrap record without assigning new acceptance."""
    columns = set() if postgres else _table_columns(conn, "users")
    for name in ("terms_version", "terms_accepted_at"):
        if name not in columns:
            guard = "IF NOT EXISTS " if postgres else ""
            conn.execute(f"ALTER TABLE users ADD COLUMN {guard}{name} TEXT")
    conn.execute("""
        UPDATE users
        SET terms_version = COALESCE(terms_version, tos_version),
            terms_accepted_at = COALESCE(terms_accepted_at, tos_accepted_at)
        WHERE terms_version IS NULL OR terms_accepted_at IS NULL
    """)


def _ensure_scoping_columns(conn: sqlite3.Connection, table_name: str) -> None:
    cols = _table_columns(conn, table_name)
    if "user_id" not in cols:
        conn.execute(f"ALTER TABLE {table_name} ADD COLUMN user_id TEXT")
    if "is_ephemeral" not in cols:
        conn.execute(
            f"ALTER TABLE {table_name} ADD COLUMN is_ephemeral INTEGER NOT NULL DEFAULT 0"
        )
    if "is_seed" not in cols:
        conn.execute(
            f"ALTER TABLE {table_name} ADD COLUMN is_seed INTEGER NOT NULL DEFAULT 0"
        )


def _migrate_user_settings_table(conn: sqlite3.Connection) -> None:
    """Idempotently migrate V1 user_settings(key PK) to multi-user (user_id, key) PK."""
    cols = _table_columns(conn, "user_settings")
    if "user_id" in cols and "is_ephemeral" in cols and "is_seed" in cols:
        return

    has_updated_at = "updated_at" in cols
    if has_updated_at:
        existing_rows = conn.execute(
            "SELECT key, value, updated_at FROM user_settings"
        ).fetchall()
    else:
        existing_rows = conn.execute(
            "SELECT key, value FROM user_settings"
        ).fetchall()
    conn.execute("ALTER TABLE user_settings RENAME TO user_settings_v1_legacy")
    conn.execute(
        """
        CREATE TABLE user_settings (
            user_id TEXT NOT NULL DEFAULT '',
            key TEXT NOT NULL,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            is_ephemeral INTEGER NOT NULL DEFAULT 0,
            is_seed INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, key)
        )
        """
    )
    fallback_ts = _utc_now_iso()
    for row in existing_rows:
        updated_ts = str(row["updated_at"]) if has_updated_at and row["updated_at"] else fallback_ts
        conn.execute(
            """
            INSERT OR REPLACE INTO user_settings (user_id, key, value, updated_at, is_ephemeral, is_seed)
            VALUES ('', ?, ?, ?, 0, 0)
            """,
            (str(row["key"]), str(row["value"]), updated_ts),
        )
    conn.execute("DROP TABLE user_settings_v1_legacy")


def mark_legacy_v1_seed_games(conn: sqlite3.Connection) -> None:
    """Flag pre-existing V1 demo/seed games (Morphy, OpponentA, OpponentB) as is_seed = 1."""
    conn.execute(
        """
        UPDATE games
        SET is_seed = 1
        WHERE (user_id IS NULL OR user_id = '')
          AND is_seed = 0
          AND (
              LOWER(COALESCE(white, '')) LIKE '%morphy%'
              OR LOWER(COALESCE(black, '')) LIKE '%morphy%'
              OR LOWER(COALESCE(white, '')) = 'opponenta'
              OR LOWER(COALESCE(black, '')) = 'opponenta'
              OR LOWER(COALESCE(white, '')) = 'opponentb'
              OR LOWER(COALESCE(black, '')) = 'opponentb'
          )
        """
    )
    conn.execute(
        """
        UPDATE critical_moments
        SET is_seed = 1
        WHERE game_id IN (SELECT game_id FROM games WHERE is_seed = 1)
          AND is_seed = 0
        """
    )
    conn.execute(
        """
        UPDATE drill_queue
        SET is_seed = 1
        WHERE game_id IN (SELECT game_id FROM games WHERE is_seed = 1)
          AND is_seed = 0
        """
    )


def _migrate_legacy_email(conn: sqlite3.Connection) -> None:
    """Remove legacy email data without changing account IDs or dependent records."""
    columns = _table_columns(conn, "users")
    if not columns.intersection({"email", "email_lower", "email_verified"}):
        if not _table_columns(conn, "email_verification_tokens"):
            return

    # The legacy inline UNIQUE constraint on email_lower requires rebuilding
    # the parent table. Keep the same final table name and check every FK before
    # committing, while preventing cascade deletion during replacement.
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("PRAGMA secure_delete = ON")
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DROP TABLE IF EXISTS email_verification_tokens")
            if _table_columns(conn, "users").intersection({"email", "email_lower", "email_verified"}):
                conn.execute(f"CREATE TABLE users_without_email {USERS_COLUMNS_SQL}")
                conn.execute("""
                    INSERT INTO users_without_email (
                        user_id, username, username_lower, password_hash, is_admin, avatar_url,
                        tos_version, privacy_version, tos_accepted_at, terms_version,
                        terms_accepted_at, created_at, updated_at
                    ) SELECT user_id, username, username_lower, password_hash, is_admin, avatar_url,
                             tos_version, privacy_version, tos_accepted_at, terms_version,
                             terms_accepted_at, created_at, updated_at
                    FROM users
                """)
                conn.execute("DROP TABLE users")
                conn.execute("ALTER TABLE users_without_email RENAME TO users")
            if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise sqlite3.IntegrityError("Account migration would leave a dangling reference.")
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
