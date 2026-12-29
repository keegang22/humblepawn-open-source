"""User-scoped puzzle queue and attempts."""

from __future__ import annotations

import sqlite3
from typing import Any

from backend.app.persistence.adapter import _user_scope_clause, _utc_now_iso, adapt_query, is_postgres_mode


# Legacy standalone cards may predate game_analysis. Once analyzed, a drill must
# still match the current owner's eligible moment as well as its active version.
_ACTIVE = """
    NOT EXISTS (SELECT 1 FROM drill_versions v WHERE v.drill_id = dq.drill_id AND v.retired_at IS NOT NULL)
    AND (
        (NOT EXISTS (SELECT 1 FROM game_analysis a WHERE a.game_id = dq.game_id)
         AND NOT EXISTS (SELECT 1 FROM drill_versions v WHERE v.drill_id = dq.drill_id))
        OR EXISTS (
            SELECT 1 FROM critical_moments cm
            WHERE cm.game_id = dq.game_id AND cm.ply = dq.ply
              AND COALESCE(cm.user_id, '') = COALESCE(dq.user_id, '')
              AND cm.is_seed = 0 AND cm.is_ephemeral = 0
              AND cm.fen_before = dq.fen AND cm.best_uci = dq.best_uci
              AND cm.label IN ('mistake', 'blunder')
        )
    )
"""


def lock_drill_game(conn: sqlite3.Connection, game_id: str) -> None:
    """Serialize PostgreSQL reviews with reanalysis. SQLite serializes the first write."""
    if is_postgres_mode():
        conn.execute(adapt_query("SELECT game_id FROM games WHERE game_id = ? FOR UPDATE"), (game_id,))


def current_game_drills(conn: sqlite3.Connection, game_id: str, user_id: str | None) -> list[dict[str, Any]]:
    """Include orphaned cards so reanalysis can retire them even after a legacy upgrade."""
    scope, params = _user_scope_clause("dq", user_id)
    rows = conn.execute(adapt_query(f"""
        SELECT dq.*, v.answer_json FROM drill_queue dq
        LEFT JOIN drill_versions v ON v.drill_id = dq.drill_id
        WHERE dq.game_id = ? AND {scope} AND dq.is_seed = 0 AND dq.is_ephemeral = 0
          AND v.retired_at IS NULL
    """), (game_id, *params)).fetchall()
    return [dict(row) for row in rows]


def bind_drill_answer(conn: sqlite3.Connection, drill_id: str, answer: str, motif: str) -> None:
    conn.execute(adapt_query("""
        INSERT INTO drill_versions (drill_id, answer_json) VALUES (?, ?)
        ON CONFLICT (drill_id) DO NOTHING
    """), (drill_id, answer))
    changed = conn.execute(adapt_query("""
        UPDATE drill_queue SET motif = ? WHERE drill_id = ? AND EXISTS (
            SELECT 1 FROM drill_versions v WHERE v.drill_id = drill_queue.drill_id
              AND v.retired_at IS NULL AND v.answer_json = ?
        )
    """), (motif, drill_id, answer))
    if changed.rowcount != 1:
        raise ValueError("Drill answer binding conflict")


def retire_drill(
    conn: sqlite3.Connection, drill_id: str, answer: str | None, retired_at: str, reason: str,
) -> None:
    conn.execute(adapt_query("""
        INSERT INTO drill_versions (drill_id, answer_json, retired_at, retirement_reason)
        VALUES (?, ?, ?, ?)
        ON CONFLICT (drill_id) DO UPDATE SET retired_at = excluded.retired_at,
            retirement_reason = excluded.retirement_reason
        WHERE drill_versions.retired_at IS NULL
    """), (drill_id, answer, retired_at, reason))


def upsert_drill(conn: sqlite3.Connection, drill: dict[str, Any]) -> None:
    """Insert or update a spaced-repetition drill item."""
    params = {
        "drill_id": drill["drill_id"],
        "game_id": drill["game_id"],
        "ply": drill["ply"],
        "fen": drill["fen"],
        "best_uci": drill["best_uci"],
        "motif": drill.get("motif"),
        "stage": drill["stage"],
        "next_due_at": drill["next_due_at"],
        "fsrs_card_json": drill.get("fsrs_card_json"),
        "times_passed": drill.get("times_passed", 0),
        "times_failed": drill.get("times_failed", 0),
        "user_id": drill.get("user_id"),
        "is_ephemeral": int(bool(drill.get("is_ephemeral", 0))),
        "is_seed": int(bool(drill.get("is_seed", 0))),
    }
    conn.execute(
        """
        INSERT INTO drill_queue (
            drill_id, game_id, ply, fen, best_uci, motif,
            stage, next_due_at, fsrs_card_json, times_passed, times_failed,
            user_id, is_ephemeral, is_seed
        ) VALUES (
            :drill_id, :game_id, :ply, :fen, :best_uci, :motif,
            :stage, :next_due_at, :fsrs_card_json, :times_passed, :times_failed,
            :user_id, :is_ephemeral, :is_seed
        )
        ON CONFLICT(drill_id) DO UPDATE SET
            motif = excluded.motif, stage = excluded.stage, next_due_at = excluded.next_due_at,
            fsrs_card_json = COALESCE(excluded.fsrs_card_json, drill_queue.fsrs_card_json),
            times_passed = excluded.times_passed, times_failed = excluded.times_failed,
            user_id = COALESCE(excluded.user_id, drill_queue.user_id),
            is_ephemeral = excluded.is_ephemeral,
            is_seed = excluded.is_seed
        WHERE NOT EXISTS (SELECT 1 FROM drill_versions v WHERE v.drill_id = drill_queue.drill_id)
          AND NOT EXISTS (SELECT 1 FROM drill_attempts r WHERE r.drill_id = drill_queue.drill_id)
        """,
        params,
    )


def get_due_drills(
    conn: sqlite3.Connection,
    as_of_iso: str | None = None,
    limit: int = 50,
    *,
    user_id: str | None = None,
) -> list[dict[str, Any]]:
    """Return drills due on or before as_of_iso, strictly scoped to active user & non-seed."""
    cutoff = as_of_iso or _utc_now_iso()
    scope_dq, params_dq = _user_scope_clause("dq", user_id)
    scope_g, params_g = _user_scope_clause("g", user_id)
    rows = conn.execute(
        adapt_query(
            f"""
            SELECT dq.*
            FROM drill_queue dq
            JOIN games g ON g.game_id = dq.game_id
            WHERE dq.next_due_at <= ?
              AND {_ACTIVE}
              AND {scope_dq}
              AND dq.is_ephemeral = 0
              AND dq.is_seed = 0
              AND {scope_g}
              AND g.is_ephemeral = 0
              AND g.is_seed = 0
            ORDER BY dq.next_due_at ASC
            LIMIT ?
            """
        ),
        [cutoff, *params_dq, *params_g, limit],
    ).fetchall()
    return [dict(r) for r in rows]


def get_drill(
    conn: sqlite3.Connection,
    drill_id: str,
    *,
    user_id: str | None = None,
    enforce_scope: bool = False,
) -> dict[str, Any] | None:
    """Fetch a single drill row by drill_id, optionally enforcing multi-user & non-seed scope."""
    if not enforce_scope:
        row = conn.execute(
            adapt_query(f"""
                SELECT dq.*, v.answer_json FROM drill_queue dq
                LEFT JOIN drill_versions v ON v.drill_id = dq.drill_id
                WHERE dq.drill_id = ? AND {_ACTIVE}
            """), (drill_id,)
        ).fetchone()
        return dict(row) if row is not None else None

    scope_dq, params_dq = _user_scope_clause("dq", user_id)
    scope_g, params_g = _user_scope_clause("g", user_id)
    row = conn.execute(
        adapt_query(
            f"""
            SELECT dq.*, v.answer_json
            FROM drill_queue dq
            JOIN games g ON g.game_id = dq.game_id
            LEFT JOIN drill_versions v ON v.drill_id = dq.drill_id
            WHERE dq.drill_id = ?
              AND {_ACTIVE}
              AND {scope_dq}
              AND dq.is_ephemeral = 0
              AND dq.is_seed = 0
              AND {scope_g}
              AND g.is_ephemeral = 0
              AND g.is_seed = 0
            """
        ),
        [drill_id, *params_dq, *params_g],
    ).fetchone()
    return dict(row) if row is not None else None


def record_review(
    conn: sqlite3.Connection, drill: dict[str, Any], *, stage: str, card_json: str,
    due: str, passed: bool, user_id: str | None,
    submitted_uci: str | None = None, assisted: bool = False, reviewed_at: str | None = None,
) -> bool:
    """Commit a single FSRS transition and its audit row in the caller's transaction."""
    scope, params = _user_scope_clause("dq", user_id)
    lock_drill_game(conn, drill["game_id"])
    changed = conn.execute(adapt_query(f"""
        UPDATE drill_queue AS dq SET stage = ?, fsrs_card_json = ?, next_due_at = ?,
            times_passed = times_passed + ?, times_failed = times_failed + ?
        WHERE drill_id = ? AND times_passed = ? AND times_failed = ?
            AND game_id = ? AND ply = ? AND fen = ? AND best_uci = ? AND next_due_at = ? AND stage = ?
            AND COALESCE(fsrs_card_json, '') = ?
            AND COALESCE((SELECT v.answer_json FROM drill_versions v WHERE v.drill_id = dq.drill_id), '') = ?
            AND {_ACTIVE}
            AND EXISTS (SELECT 1 FROM games g WHERE g.game_id = dq.game_id
                        AND COALESCE(g.user_id, '') = COALESCE(dq.user_id, '')
                        AND g.is_seed = 0 AND g.is_ephemeral = 0)
            AND {scope} AND is_seed = 0 AND is_ephemeral = 0
    """), (stage, card_json, due, int(passed), int(not passed), drill["drill_id"],
           drill["times_passed"], drill["times_failed"], drill["game_id"], drill["ply"],
           drill["fen"], drill["best_uci"], drill["next_due_at"], drill["stage"],
           drill["fsrs_card_json"] or "", drill.get("answer_json") or "", *params))
    if changed.rowcount != 1:
        return False
    conn.execute(adapt_query("""
        INSERT INTO drill_attempts (
            drill_id, review_number, reviewed_at, submitted_uci, passed, assisted,
            previous_stage, new_stage, previous_due_at, next_due_at, previous_card_json, next_card_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """), (
        drill["drill_id"], drill["times_passed"] + drill["times_failed"] + 1,
        reviewed_at or _utc_now_iso(), submitted_uci, int(passed), int(assisted),
        drill["stage"], stage, drill["next_due_at"], due, drill["fsrs_card_json"], card_json,
    ))
    return True


def get_queue_summary(
    conn: sqlite3.Connection, user_id: str | None, now: str,
) -> tuple[int, str | None]:
    """Return the uncapped due count and first future review, scoped just like the queue."""
    scope_dq, dq = _user_scope_clause("dq", user_id)
    scope_g, games = _user_scope_clause("g", user_id)
    row = conn.execute(adapt_query(f"""
        SELECT COUNT(CASE WHEN dq.next_due_at <= ? THEN 1 END) AS due,
               MIN(CASE WHEN dq.next_due_at > ? THEN dq.next_due_at END) AS upcoming
        FROM drill_queue dq JOIN games g ON dq.game_id = g.game_id
        WHERE {scope_dq} AND {scope_g}
          AND {_ACTIVE}
          AND dq.is_seed = 0 AND dq.is_ephemeral = 0 AND g.is_seed = 0 AND g.is_ephemeral = 0
    """), (now, now, *dq, *games)).fetchone()
    return int(row["due"]), row["upcoming"]
