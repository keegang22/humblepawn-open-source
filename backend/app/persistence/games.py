"""Saved games, analysis, engine cache and critical moments."""

from __future__ import annotations

import sqlite3
from typing import Any

from backend.app.persistence.adapter import _user_scope_clause, _utc_now_iso, adapt_query


def upsert_game(conn: sqlite3.Connection, game: dict[str, Any], *, import_only: bool = False) -> None:
    """Insert or update a game record in the games table."""
    params = {
        "game_id": game["game_id"],
        "source": game["source"],
        "pgn": game["pgn"],
        "white": game.get("white"),
        "black": game.get("black"),
        "user_color": game.get("user_color"),
        "result": game.get("result"),
        "time_control": game.get("time_control"),
        "opening_eco": game.get("opening_eco"),
        "opening_name": game.get("opening_name"),
        "created_at": game.get("created_at") or _utc_now_iso(),
        "user_id": game.get("user_id"),
        "is_ephemeral": int(bool(game.get("is_ephemeral", 0))),
        "is_seed": int(bool(game.get("is_seed", 0))),
    }
    insert = """
        INSERT INTO games (
            game_id, source, pgn, white, black, user_color,
            result, time_control, opening_eco, opening_name, created_at,
            user_id, is_ephemeral, is_seed
        ) VALUES (
            :game_id, :source, :pgn, :white, :black, :user_color,
            :result, :time_control, :opening_eco, :opening_name, :created_at,
            :user_id, :is_ephemeral, :is_seed
        )
        """
    if import_only:
        # Reserve the ID atomically. A hidden row or concurrent writer must never
        # be overwritten, even when the scoped library lookup returned no row.
        result = conn.execute(insert + " ON CONFLICT(game_id) DO NOTHING", params)
        if result.rowcount != 1:
            raise ValueError("Game ID already reserved")
        return
    conn.execute(
        insert + """
        ON CONFLICT(game_id) DO UPDATE SET
            source = excluded.source, pgn = excluded.pgn, white = excluded.white,
            black = excluded.black, user_color = excluded.user_color, result = excluded.result,
            time_control = excluded.time_control, opening_eco = excluded.opening_eco,
            opening_name = excluded.opening_name,
            user_id = COALESCE(excluded.user_id, games.user_id),
            is_ephemeral = excluded.is_ephemeral,
            is_seed = excluded.is_seed
        """,
        params,
    )


def get_game(
    conn: sqlite3.Connection,
    game_id: str,
    *,
    user_id: str | None = None,
    enforce_scope: bool = False,
) -> dict[str, Any] | None:
    """Fetch a single game row by game_id, optionally enforcing multi-user & non-seed scope."""
    if not enforce_scope:
        row = conn.execute(
            adapt_query("SELECT * FROM games WHERE game_id = ?"), (game_id,)
        ).fetchone()
        return dict(row) if row is not None else None

    scope_sql, scope_params = _user_scope_clause("", user_id)
    row = conn.execute(
        adapt_query(
            f"SELECT * FROM games WHERE game_id = ? AND {scope_sql} AND is_ephemeral = 0 AND is_seed = 0"
        ),
        [game_id, *scope_params],
    ).fetchone()
    return dict(row) if row is not None else None


def list_games(
    conn: sqlite3.Connection,
    limit: int = 50,
    offset: int = 0,
    *,
    user_id: str | None = None,
) -> list[dict[str, Any]]:
    """Return non-seed, non-ephemeral games for the active user ordered newest first."""
    scope_sql, scope_params = _user_scope_clause("", user_id)
    rows = conn.execute(
        adapt_query(
            f"""
            SELECT * FROM games
            WHERE {scope_sql} AND is_ephemeral = 0 AND is_seed = 0
            ORDER BY created_at DESC LIMIT ? OFFSET ?
            """
        ),
        [*scope_params, limit, offset],
    ).fetchall()
    return [dict(r) for r in rows]


def get_engine_cache(
    conn: sqlite3.Connection, fen: str, engine_sha256: str, config_hash: str
) -> dict[str, Any] | None:
    """Look up a cached Stockfish analysis entry by its composite key."""
    row = conn.execute(
        "SELECT * FROM engine_cache WHERE fen = ? AND engine_sha256 = ? AND config_hash = ?",
        (fen, engine_sha256, config_hash),
    ).fetchone()
    return dict(row) if row is not None else None


def set_engine_cache(
    conn: sqlite3.Connection,
    fen: str,
    engine_sha256: str,
    config_hash: str,
    multipv_json: str,
    created_at: str | None = None,
) -> None:
    """Insert or update a cached Stockfish analysis entry."""
    conn.execute(
        """
        INSERT INTO engine_cache (fen, engine_sha256, config_hash, multipv_json, created_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(fen, engine_sha256, config_hash) DO UPDATE SET
            multipv_json = excluded.multipv_json, created_at = excluded.created_at
        """,
        (fen, engine_sha256, config_hash, multipv_json, created_at or _utc_now_iso()),
    )


def upsert_critical_moment(conn: sqlite3.Connection, moment: dict[str, Any]) -> None:
    """Insert or update a critical moment for a (game_id, ply) pair."""
    params = {
        "game_id": moment["game_id"],
        "ply": moment["ply"],
        "fen_before": moment["fen_before"],
        "fen_after": moment["fen_after"],
        "played_uci": moment["played_uci"],
        "played_san": moment["played_san"],
        "best_uci": moment["best_uci"],
        "best_san": moment["best_san"],
        "win_pct_before": moment["win_pct_before"],
        "win_pct_after": moment["win_pct_after"],
        "win_pct_drop": moment["win_pct_drop"],
        "label": moment["label"],
        "game_phase": moment["game_phase"],
        "clock_seconds": moment.get("clock_seconds"),
        "dossier_json": moment.get("dossier_json"),
        "coaching_json": moment.get("coaching_json"),
        "explanation_outcome": moment.get("explanation_outcome"),
        "explanation_reason": moment.get("explanation_reason"),
        "explanation_model": moment.get("explanation_model"),
        "user_id": moment.get("user_id"),
        "is_ephemeral": int(bool(moment.get("is_ephemeral", 0))),
        "is_seed": int(bool(moment.get("is_seed", 0))),
    }
    conn.execute(
        """
        INSERT INTO critical_moments (
            game_id, ply, fen_before, fen_after, played_uci, played_san,
            best_uci, best_san, win_pct_before, win_pct_after, win_pct_drop,
            label, game_phase, clock_seconds, dossier_json, coaching_json,
            explanation_outcome, explanation_reason, explanation_model,
            user_id, is_ephemeral, is_seed
        ) VALUES (
            :game_id, :ply, :fen_before, :fen_after, :played_uci, :played_san,
            :best_uci, :best_san, :win_pct_before, :win_pct_after, :win_pct_drop,
            :label, :game_phase, :clock_seconds, :dossier_json, :coaching_json,
            :explanation_outcome, :explanation_reason, :explanation_model,
            :user_id, :is_ephemeral, :is_seed
        )
        ON CONFLICT(game_id, ply) DO UPDATE SET
            fen_before = excluded.fen_before, fen_after = excluded.fen_after,
            played_uci = excluded.played_uci, played_san = excluded.played_san,
            best_uci = excluded.best_uci, best_san = excluded.best_san,
            win_pct_before = excluded.win_pct_before, win_pct_after = excluded.win_pct_after,
            win_pct_drop = excluded.win_pct_drop, label = excluded.label,
            game_phase = excluded.game_phase, clock_seconds = excluded.clock_seconds,
            dossier_json = excluded.dossier_json, coaching_json = excluded.coaching_json,
            explanation_outcome = excluded.explanation_outcome,
            explanation_reason = excluded.explanation_reason,
            explanation_model = excluded.explanation_model,
            user_id = COALESCE(excluded.user_id, critical_moments.user_id),
            is_ephemeral = excluded.is_ephemeral,
            is_seed = excluded.is_seed
        """,
        params,
    )


def store_coaching_if_current(
    conn: sqlite3.Connection, moment: dict[str, Any], analysis: dict[str, Any],
    user_id: str | None, fields: dict[str, Any],
) -> bool:
    """A late provider response must never upsert or rewrite the underlying analysis."""
    scope, params = _user_scope_clause("critical_moments", user_id)
    owner, owner_params = _user_scope_clause("g", user_id)
    cursor = conn.execute(adapt_query(f"""
        UPDATE critical_moments SET coaching_json = ?, explanation_outcome = ?,
            explanation_reason = ?, explanation_model = ?
        WHERE game_id = ? AND ply = ? AND dossier_json = ? AND {scope}
          AND is_ephemeral = 0 AND is_seed = 0
          AND EXISTS (
              SELECT 1 FROM game_analysis a JOIN games g ON g.game_id = a.game_id
              WHERE a.game_id = critical_moments.game_id AND {owner}
                AND g.is_ephemeral = 0 AND g.is_seed = 0
                AND a.analyzed_at = ? AND a.engine_version = ?
          )
    """), (
        fields["coaching_json"], fields["explanation_outcome"], fields["explanation_reason"],
        fields["explanation_model"], moment["game_id"], moment["ply"], moment["dossier_json"],
        *params, *owner_params, analysis["analyzed_at"], analysis["engine_version"],
    ))
    return cursor.rowcount == 1


def remove_superseded_moments(
    conn: sqlite3.Connection, game_id: str, obsolete: set[int], user_id: str | None,
) -> None:
    """Re-analysis replaces the selected set, without deleting drill review history."""
    scope, params = _user_scope_clause("", user_id)
    for ply in obsolete:
        conn.execute(
            adapt_query(f"DELETE FROM critical_moments WHERE game_id = ? AND ply = ? AND {scope}"),
            (game_id, ply, *params),
        )


def get_critical_moments(conn: sqlite3.Connection, game_id: str) -> list[dict[str, Any]]:
    """Return all critical moments for a game ordered by ply ascending."""
    rows = conn.execute(
        "SELECT * FROM critical_moments WHERE game_id = ? ORDER BY ply ASC", (game_id,)
    ).fetchall()
    return [dict(r) for r in rows]


def get_critical_moment(conn: sqlite3.Connection, game_id: str, ply: int) -> dict[str, Any] | None:
    """Fetch a single critical moment row by (game_id, ply)."""
    row = conn.execute(
        "SELECT * FROM critical_moments WHERE game_id = ? AND ply = ?",
        (game_id, ply),
    ).fetchone()
    return dict(row) if row is not None else None


def upsert_game_analysis(conn: sqlite3.Connection, analysis: dict[str, Any]) -> None:
    """Insert or update persisted analysis results for a game."""
    params = {
        "game_id": analysis["game_id"],
        "white_accuracy": analysis.get("white_accuracy"),
        "black_accuracy": analysis.get("black_accuracy"),
        "win_pcts_json": analysis["win_pcts_json"],
        "ply_summaries_json": analysis["ply_summaries_json"],
        "engine_version": analysis.get("engine_version"),
        "analyzed_at": analysis.get("analyzed_at") or _utc_now_iso(),
    }
    conn.execute(
        """
        INSERT INTO game_analysis (
            game_id, white_accuracy, black_accuracy, win_pcts_json,
            ply_summaries_json, engine_version, analyzed_at
        ) VALUES (
            :game_id, :white_accuracy, :black_accuracy, :win_pcts_json,
            :ply_summaries_json, :engine_version, :analyzed_at
        )
        ON CONFLICT(game_id) DO UPDATE SET
            white_accuracy = excluded.white_accuracy,
            black_accuracy = excluded.black_accuracy,
            win_pcts_json = excluded.win_pcts_json,
            ply_summaries_json = excluded.ply_summaries_json,
            engine_version = excluded.engine_version,
            analyzed_at = excluded.analyzed_at
        """,
        params,
    )


def get_game_analysis(conn: sqlite3.Connection, game_id: str) -> dict[str, Any] | None:
    """Fetch persisted game analysis metadata for a game_id."""
    row = conn.execute("SELECT * FROM game_analysis WHERE game_id = ?", (game_id,)).fetchone()
    return dict(row) if row is not None else None


def list_games_with_analysis(
    conn: sqlite3.Connection,
    *,
    analyzed_only: bool = False,
    limit: int = 50,
    offset: int = 0,
    user_id: str | None = None,
) -> list[dict[str, Any]]:
    """List local non-seed, non-ephemeral games for the active user sorted newest first."""
    scope_sql, scope_params = _user_scope_clause("g", user_id)
    filters = [scope_sql, "g.is_ephemeral = 0", "g.is_seed = 0"]
    if analyzed_only:
        filters.append("ga.game_id IS NOT NULL")
    where_clause = "WHERE " + " AND ".join(filters)
    rows = conn.execute(
        adapt_query(
            f"""
            SELECT
                g.*,
                ga.white_accuracy,
                ga.black_accuracy,
                ga.analyzed_at,
                CASE WHEN ga.game_id IS NOT NULL THEN 1 ELSE 0 END AS is_analyzed,
                COALESCE(cm.cnt, 0) AS critical_moments_count
            FROM games g
            LEFT JOIN game_analysis ga ON ga.game_id = g.game_id
            LEFT JOIN (
                SELECT game_id, COUNT(*) AS cnt
                FROM critical_moments
                WHERE is_ephemeral = 0 AND is_seed = 0
                GROUP BY game_id
            ) cm ON cm.game_id = g.game_id
            {where_clause}
            ORDER BY g.created_at DESC
            LIMIT ? OFFSET ?
            """
        ),
        [*scope_params, limit, offset],
    ).fetchall()
    return [dict(r) for r in rows]
