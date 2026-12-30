"""Public storage interface, connections and startup migrations."""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from backend.app.paths import HOME

from backend.app.persistence.adapter import (
    PostgresConnection, _user_scope_clause, adapt_query, is_postgres_mode,
)
from backend.app.persistence.schema import (
    POST_MIGRATION_INDEX_SQL,
    SCHEMA_SQL,
    USERS_COLUMNS_SQL,
)
from backend.app.persistence.migrations import mark_legacy_v1_seed_games
from backend.app.persistence.accounts import (
    create_user,
    delete_guest_scope_data,
    delete_user_account_data,
    delete_user_api_key,
    export_chess_history,
    get_user_api_key_record,
    get_user_by_id,
    get_user_by_username,
    list_user_api_keys,
    lock_verified_credentials,
    update_user_api_key_budget,
    update_user_password,
    update_user_profile,
    upsert_user_api_key,
)
from backend.app.persistence.games import (
    get_critical_moment,
    get_critical_moments,
    get_engine_cache,
    get_game,
    get_game_analysis,
    list_games,
    list_games_with_analysis,
    remove_superseded_moments,
    set_engine_cache,
    upsert_critical_moment,
    upsert_game,
    upsert_game_analysis,
)
from backend.app.persistence.matches import (
    advance_match, clear_match, get_match, save_match_settings, start_match,
)
from backend.app.persistence.drills import (
    get_drill, get_due_drills, get_queue_summary, record_review, upsert_drill,
)
from backend.app.persistence.spend import (
    COST_UNITS_PER_USD,
    DEFAULT_MODEL_EMA_OUTPUT_TOKENS,
    get_model_token_stats,
    usage_by_model,
    observed_moments,
    byok_spend,
    log_api_spend,
    seed_model_token_stats,
    update_model_token_stats,
)
from backend.app.persistence.settings import (
    DEFAULT_USER_SETTINGS,
    get_user_settings,
    upsert_user_settings,
)
from backend.app.persistence.migrations import (
    upgrade_spend_log,
    _ensure_scoping_columns, _migrate_legacy_email, _migrate_user_settings_table, _table_columns,
    upgrade_terms_acceptance,
)

DEFAULT_DB_PATH = HOME / "data" / "coach.db"


def resolve_db_path(db_path: Path | str | None = None) -> Path:
    """Resolve the SQLite database path, defaulting to backend/data/coach.db."""
    return Path(db_path) if db_path is not None else DEFAULT_DB_PATH


def get_connection(db_path: Path | str | None = None) -> Any:
    """Open a PostgreSQL connection (when DATABASE_URL is set) or SQLite connection."""
    if is_postgres_mode():
        database_url = (os.getenv("DATABASE_URL") or "").strip()
        return PostgresConnection(database_url)
    path = resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


def sqlite_database_file(conn: sqlite3.Connection) -> str:
    """Return the main SQLite database file, empty for an in-memory connection."""
    return next(row["file"] for row in conn.execute("PRAGMA database_list") if row["name"] == "main")


def init_db(db_path: Path | str | None = None) -> Path:
    """Create database tables and idempotent V2 migrations for PostgreSQL or SQLite."""
    path = resolve_db_path(db_path)
    if is_postgres_mode():
        direct_url = (os.getenv("DIRECT_URL") or os.getenv("DATABASE_URL") or "").strip()
        with closing(PostgresConnection(direct_url, direct=True)) as conn:
            with conn:
                conn.executescript(SCHEMA_SQL)
                upgrade_spend_log(conn, postgres=True)
                upgrade_terms_acceptance(conn, postgres=True)
                conn.execute("ALTER TABLE drill_queue ADD COLUMN IF NOT EXISTS fsrs_card_json TEXT")
                configured_admin = os.getenv("ADMIN_USERNAME", "").strip().lower()
                if configured_admin:
                    conn.execute(
                        adapt_query("UPDATE users SET is_admin = CASE WHEN username_lower = ? THEN 1 ELSE 0 END"),
                        (configured_admin,),
                    )
                existing_admin_slot = conn.execute(adapt_query("""
                    INSERT INTO auth_admin_bootstrap (slot)
                    SELECT 1 WHERE EXISTS (SELECT 1 FROM users)
                    ON CONFLICT (slot) DO NOTHING
                """))
                if not configured_admin and existing_admin_slot.rowcount == 1:
                    conn.execute(adapt_query("""
                        UPDATE users SET is_admin = 1 WHERE user_id =
                            (SELECT user_id FROM users ORDER BY created_at, user_id LIMIT 1)
                    """))
                seed_model_token_stats(conn)
                conn.executescript(POST_MIGRATION_INDEX_SQL)
        return path

    with closing(get_connection(path)) as conn, conn:
        existing_tables = {
            str(r["name"])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        migrating_v1_games = (
            "games" in existing_tables
            and "is_seed" not in _table_columns(conn, "games")
        )
        conn.executescript(SCHEMA_SQL)
        upgrade_spend_log(conn, postgres=False)
        if "fsrs_card_json" not in _table_columns(conn, "drill_queue"):
            conn.execute("ALTER TABLE drill_queue ADD COLUMN fsrs_card_json TEXT")
        if "is_admin" not in _table_columns(conn, "users"):
            conn.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0")
        with conn:
            upgrade_terms_acceptance(conn, postgres=False)
        _migrate_legacy_email(conn)
        configured_admin = os.getenv("ADMIN_USERNAME", "").strip().lower()
        if configured_admin:
            conn.execute(adapt_query("UPDATE users SET is_admin = CASE WHEN username_lower = ? THEN 1 ELSE 0 END"), (configured_admin,))
        existing_admin_slot = conn.execute(adapt_query("""
            INSERT INTO auth_admin_bootstrap (slot)
            SELECT 1 WHERE EXISTS (SELECT 1 FROM users)
            ON CONFLICT (slot) DO NOTHING
        """))
        if not configured_admin and existing_admin_slot.rowcount == 1:
            conn.execute(adapt_query("""
                UPDATE users SET is_admin = 1 WHERE user_id =
                    (SELECT user_id FROM users ORDER BY created_at, user_id LIMIT 1)
            """))
        for tbl in ("games", "critical_moments", "drill_queue"):
            _ensure_scoping_columns(conn, tbl)
        _migrate_user_settings_table(conn)
        if migrating_v1_games:
            mark_legacy_v1_seed_games(conn)
        seed_model_token_stats(conn)
        conn.executescript(POST_MIGRATION_INDEX_SQL)
        conn.commit()
    return path
