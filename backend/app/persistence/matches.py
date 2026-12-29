"""One resumable board per account or isolated guest. Only server replies are saved."""

from __future__ import annotations

import sqlite3

from backend.app.contracts.sparring import MatchRevision, SavedMatch
from backend.app.persistence.adapter import adapt_query


def get_match(
    conn: sqlite3.Connection, owner: str | None, *, lock_revision: MatchRevision | None = None,
) -> SavedMatch | None:
    if lock_revision is not None:
        # Lock the exact revision through the library insert on SQLite and PostgreSQL.
        locked = conn.execute(adapt_query("""
            UPDATE sparring_matches SET revision = revision
            WHERE owner_id = ? AND session_id = ? AND revision = ?
        """), (owner or "", lock_revision.session_id, lock_revision.revision))
        if locked.rowcount != 1:
            return None
    row = conn.execute(adapt_query(
        "SELECT session_id, revision, match_json FROM sparring_matches WHERE owner_id = ?"
    ), (owner or "",)).fetchone()
    if row is None:
        return None
    match = SavedMatch.model_validate_json(row["match_json"], strict=True)
    if (match.session_id, match.revision) != (row["session_id"], row["revision"]):
        raise ValueError("Saved match revision mismatch")
    return match


def start_match(conn: sqlite3.Connection, owner: str | None, match: SavedMatch) -> None:
    conn.execute(adapt_query("""
        INSERT INTO sparring_matches (owner_id, session_id, revision, match_json)
        VALUES (?, ?, ?, ?)
        ON CONFLICT (owner_id) DO UPDATE SET
            session_id = excluded.session_id,
            revision = excluded.revision,
            match_json = excluded.match_json
    """), (owner or "", match.session_id, match.revision, match.model_dump_json()))


def advance_match(conn: sqlite3.Connection, owner: str | None, match: SavedMatch) -> bool:
    # Optimistic CAS on revision - 1 rejects stale or duplicate move submissions.
    result = conn.execute(adapt_query("""
        UPDATE sparring_matches SET revision = ?, match_json = ?
        WHERE owner_id = ? AND session_id = ? AND revision = ?
    """), (match.revision, match.model_dump_json(), owner or "", match.session_id, match.revision - 1))
    return result.rowcount == 1


def clear_match(conn: sqlite3.Connection, owner: str | None) -> None:
    conn.execute(adapt_query("DELETE FROM sparring_matches WHERE owner_id = ?"), (owner or "",))
