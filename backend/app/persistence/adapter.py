"""Database dialect, PostgreSQL pool and account scope."""

from __future__ import annotations

import os
import re
import threading
from datetime import datetime, timezone
from typing import Any

from backend.app.config import SITE_ORIGINS

# Negative lookbehind skips PostgreSQL '::type' casts.
_NAMED_PARAM_RE = re.compile(r"(?<!:):([A-Za-z_][A-Za-z0-9_]*)")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_postgres_mode() -> bool:
    """Allow implicit SQLite only for local use, never as a cloud fallback."""
    url = (os.getenv("DATABASE_URL") or "").strip().lower()
    if url.startswith(("postgresql://", "postgres://")):
        return True
    hosted = (
        os.getenv("RENDER", "").strip().lower() == "true"
        or os.getenv("RENDER_SERVICE_ID")
        or os.getenv("PUBLIC_BASE_URL", "").strip().lower().rstrip("/") in SITE_ORIGINS
        or any(os.getenv(name, "").strip().lower() in {"prod", "production"}
               for name in ("APP_ENV", "ENVIRONMENT"))
    )
    if hosted or url or os.getenv("DIRECT_URL") or os.getenv("DATABASE_URL_UNPOOLED"):
        raise RuntimeError(
            "Set DATABASE_URL to the persistent PostgreSQL account database "
            "(postgresql:// or postgres://). Refusing to use local SQLite."
        )
    return False


def adapt_query(sql: str) -> str:
    """Translate SQLite '?' placeholders to PostgreSQL '%s' when DATABASE_URL is PostgreSQL."""
    return sql.replace("?", "%s") if is_postgres_mode() else sql


def _adapt_pg_query(sql: str, params: Any) -> str:
    """Translate SQLite '?' or ':name' placeholders for psycopg."""
    if isinstance(params, dict):
        return _NAMED_PARAM_RE.sub(r"%(\1)s", sql)
    return sql.replace("?", "%s")


_PG_POOL: Any | None = None
_PG_POOL_URL: str | None = None
_PG_POOL_LOCK = threading.Lock()


def _get_pg_pool(database_url: str) -> Any:
    global _PG_POOL, _PG_POOL_URL
    with _PG_POOL_LOCK:
        if _PG_POOL is None or _PG_POOL_URL != database_url:
            if _PG_POOL is not None:
                _PG_POOL.close()
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool

            _PG_POOL = ConnectionPool(
                conninfo=database_url,
                min_size=1,
                max_size=10,
                check=ConnectionPool.check_connection,
                kwargs={
                    # Disable prepared statements for PgBouncer/transaction-pooled Postgres.
                    "prepare_threshold": None,
                    "connect_timeout": 15,
                    "row_factory": dict_row,
                },
                open=True,
            )
            _PG_POOL_URL = database_url
        return _PG_POOL


class PostgresConnection:
    """Thin psycopg wrapper matching sqlite3.Connection methods used by HumblePawn."""

    def __init__(self, database_url: str, *, direct: bool = False) -> None:
        self._pool: Any | None = None
        self._released = False
        if direct:
            import psycopg
            from psycopg.rows import dict_row

            self._conn = psycopg.connect(
                database_url,
                row_factory=dict_row,
                autocommit=False,
                connect_timeout=15,
            )
        else:
            pool = _get_pg_pool(database_url)
            self._pool = pool
            self._conn = pool.getconn()

    def execute(self, sql: str, params: Any = None) -> Any:
        pg_sql = _adapt_pg_query(sql, params)
        if params is None:
            return self._conn.execute(pg_sql)
        return self._conn.execute(pg_sql, params)

    def executemany(self, sql: str, params: list[tuple[Any, ...]]) -> None:
        with self._conn.cursor() as cursor:
            cursor.executemany(adapt_query(sql), params)

    def executescript(self, script: str) -> None:
        for statement in script.split(";"):
            cleaned = statement.strip()
            if cleaned:
                self._conn.execute(cleaned)

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        if self._released:
            return
        self._released = True
        if self._pool is not None:
            self._pool.putconn(self._conn)
        elif not self._conn.closed:
            self._conn.close()

    def __enter__(self) -> PostgresConnection:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._conn.closed:
            return
        if exc_type is None:
            self.commit()
        else:
            self.rollback()


def _user_scope_clause(
    alias: str,
    user_id: str | None,
) -> tuple[str, list[Any]]:
    prefix = f"{alias}." if alias else ""
    if user_id:
        return f"{prefix}user_id = ?", [user_id]
    # Empty/NULL user_id isolates local offline single-user SQLite rows.
    return f"({prefix}user_id IS NULL OR {prefix}user_id = '')", []
