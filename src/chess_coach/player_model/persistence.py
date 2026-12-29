"""Account database seam for the standalone longitudinal engine.

Connections are acquired per transaction, allowing the application database adapter
to supply its own connection factory at integration time. SQL is parameterized.
"""
from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal

from chess_coach.config import LOCAL, ROOT

Dialect = Literal["sqlite", "postgresql"]

PLAYER_TABLES = (
    "longitudinal_opportunities", "longitudinal_reviews", "longitudinal_exercises",
)
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS longitudinal_consent (
        player_id TEXT PRIMARY KEY, consent INTEGER NOT NULL CHECK (consent IN (0, 1))
    )""",
    """CREATE TABLE IF NOT EXISTS longitudinal_opportunities (
        player_id TEXT NOT NULL REFERENCES longitudinal_consent(player_id) ON DELETE CASCADE,
        concept_id TEXT NOT NULL, game_id TEXT NOT NULL, decision_id TEXT NOT NULL,
        had_error INTEGER NOT NULL CHECK (had_error IN (0, 1)),
        severity DOUBLE PRECISION NOT NULL, recorded_at DOUBLE PRECISION NOT NULL,
        PRIMARY KEY (player_id, concept_id, game_id, decision_id)
    )""",
    """CREATE TABLE IF NOT EXISTS longitudinal_exercises (
        player_id TEXT NOT NULL REFERENCES longitudinal_consent(player_id) ON DELETE CASCADE,
        exercise_id TEXT NOT NULL, concept_id TEXT NOT NULL, game_id TEXT NOT NULL,
        record_json TEXT NOT NULL, PRIMARY KEY (player_id, exercise_id)
    )""",
    """CREATE TABLE IF NOT EXISTS longitudinal_reviews (
        player_id TEXT NOT NULL REFERENCES longitudinal_consent(player_id) ON DELETE CASCADE,
        exercise_id TEXT NOT NULL, concept_id TEXT NOT NULL, card_json TEXT NOT NULL,
        reviewed_at DOUBLE PRECISION NOT NULL, due_at DOUBLE PRECISION NOT NULL,
        PRIMARY KEY (player_id, exercise_id),
        FOREIGN KEY (player_id, exercise_id) REFERENCES longitudinal_exercises(player_id, exercise_id) ON DELETE CASCADE
    )""",
    """CREATE TABLE IF NOT EXISTS consumed_grants (
        digest TEXT PRIMARY KEY, expires BIGINT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS longitudinal_schema (
        version INTEGER PRIMARY KEY CHECK (version = 1)
    )""",
    """CREATE INDEX IF NOT EXISTS longitudinal_due ON longitudinal_reviews(player_id, due_at, exercise_id)""",
)


class RelationalAdapter:
    """A transaction factory supporting SQLite and PostgreSQL DB-API connections.

    A supplied PostgreSQL factory must accept native %s parameter markers; the backend
    wrapper already accepts these and can be injected in the integration phase.
    No legacy application package is imported here.
    """

    def __init__(self, dialect: Dialect, connect: Callable[[], Any]) -> None:
        if dialect not in ("sqlite", "postgresql"):
            raise ValueError("Unsupported account database dialect")
        self.dialect = dialect
        self._connect = connect

    @classmethod
    def sqlite(cls, path: Path) -> RelationalAdapter:
        path = path.resolve()
        if path.is_relative_to(LOCAL.resolve()):
            raise ValueError("Account database must be outside the checksum-locked artifact directory")
        def connect():
            path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(path, timeout=5)
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            return conn
        return cls("sqlite", connect)

    @classmethod
    def configured(cls, db_path: Path | None = None) -> RelationalAdapter:
        url = os.environ.get("DATABASE_URL", "").strip()
        if url.lower().startswith(("postgresql://", "postgres://")):
            def connect():
                try:
                    import psycopg
                except ImportError as exc:
                    raise RuntimeError("PostgreSQL account adapter requires psycopg") from exc
                return psycopg.connect(url, connect_timeout=15, prepare_threshold=None)
            return cls("postgresql", connect)
        if (url or os.environ.get("DIRECT_URL") or os.environ.get("DATABASE_URL_UNPOOLED")
                or os.environ.get("RENDER_SERVICE_ID")
                or (os.environ.get("PUBLIC_BASE_URL", "").startswith("https://"))
                or os.environ.get("RENDER", "").lower() == "true"
                or any(os.environ.get(name, "").lower() in {"prod", "production"}
                       for name in ("APP_ENV", "ENVIRONMENT"))):
            raise RuntimeError("Persistent PostgreSQL account database required; no SQLite fallback")
        path = db_path or Path(os.environ.get("ENGINE_PLAYER_DB_PATH", str(ROOT / "artifacts" / "player_model.sqlite3")))
        return cls.sqlite(path)

    def sql(self, statement: str) -> str:
        return statement.replace("?", "%s") if self.dialect == "postgresql" else statement

    def execute(self, connection: Any, statement: str, params: tuple = ()) -> Any:
        return connection.execute(self.sql(statement), params)

    @contextmanager
    def transaction(self, *, write: bool = False) -> Iterator[Any]:
        conn = self._connect()
        try:
            if write and self.dialect == "sqlite":
                conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def initialize(self) -> None:
        with self.transaction(write=True) as conn:
            for statement in SCHEMA:
                self.execute(conn, statement)
            # Legacy rows have no authenticated account scope or demo provenance.
            # Never silently attach them to a new consented account.
            if self.dialect == "sqlite":
                exists = self.execute(conn, "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                                      ("concept_opportunities",)).fetchone()
            else:
                exists = self.execute(conn, "SELECT 1 FROM information_schema.tables WHERE table_schema=current_schema() AND table_name=?",
                                      ("concept_opportunities",)).fetchone()
            if exists:
                if self.execute(conn, "SELECT 1 FROM concept_opportunities LIMIT 1").fetchone():
                    raise RuntimeError("Legacy longitudinal data lacks authenticated source provenance; migration requires explicit account reconciliation")
                self.execute(conn, "DROP TABLE concept_opportunities")
            self.execute(conn, "INSERT INTO longitudinal_schema(version) VALUES (1) ON CONFLICT(version) DO NOTHING")

    def lock_consent(self, conn: Any, player_id: str) -> int | None:
        tail = " FOR UPDATE" if self.dialect == "postgresql" else ""
        row = self.execute(conn, "SELECT consent FROM longitudinal_consent WHERE player_id=?" + tail,
                           (player_id,)).fetchone()
        if row is None:
            return None
        return int(row["consent"] if isinstance(row, dict) else row[0])
