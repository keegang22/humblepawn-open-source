"""Provider usage and measured token averages."""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from backend.app.pricing import MODEL_PRICING
from backend.app.persistence.adapter import _user_scope_clause, _utc_now_iso, adapt_query

# Integer units preserve pricing.py precision even on older PostgreSQL REAL columns.
COST_UNITS_PER_USD = 1_000_000_000

DEFAULT_MODEL_EMA_OUTPUT_TOKENS: dict[str, float] = {
    "gemini-3.5-flash-lite": 320.0,
    "gemini-3.8-flash": 600.0,
    "gemini-4-hydrogen": 750.0,
    "gemini-4-neon": 950.0,
    "gpt-6-luna": 320.0,
    "gpt-6.1-terra": 650.0,
    "gpt-6.2-sol": 900.0,
}


def seed_model_token_stats(conn: sqlite3.Connection) -> None:
    """Idempotently seed conservative output-token EMA priors per model tier."""
    now = _utc_now_iso()
    for model_id, default_ema in DEFAULT_MODEL_EMA_OUTPUT_TOKENS.items():
        conn.execute(
            adapt_query(
                """
                INSERT INTO model_token_stats (
                    model_id, task_type, ema_output_tokens, sample_count, updated_at
                ) VALUES (?, 'explain_moment', ?, 0, ?)
                ON CONFLICT (model_id, task_type) DO NOTHING
                """
            ),
            (model_id, default_ema, now),
        )


def get_model_token_stats(
    conn: sqlite3.Connection,
    model_id: str,
    task_type: str = "explain_moment",
) -> dict[str, Any]:
    """Fetch EMA output token stats for a (model_id, task_type) pair, falling back to tier default."""
    row = conn.execute(
        adapt_query(
            """
            SELECT model_id, task_type, ema_output_tokens, sample_count, updated_at
            FROM model_token_stats
            WHERE model_id = ? AND task_type = ?
            """
        ),
        (model_id, task_type),
    ).fetchone()
    if row is not None:
        return dict(row)
    default_ema = DEFAULT_MODEL_EMA_OUTPUT_TOKENS.get(model_id, 650.0)
    return {
        "model_id": model_id,
        "task_type": task_type,
        "ema_output_tokens": default_ema,
        "sample_count": 0,
        "updated_at": _utc_now_iso(),
    }


def update_model_token_stats(
    conn: sqlite3.Connection,
    model_id: str,
    task_type: str,
    observed_output_tokens: int,
    *,
    alpha: float = 0.25,
) -> dict[str, Any]:
    """Update EMA output token estimate with alpha=0.25 after a real API call."""
    observed = max(1, int(observed_output_tokens))
    current = get_model_token_stats(conn, model_id, task_type)
    old_ema = float(current["ema_output_tokens"])
    new_ema = round(((1.0 - alpha) * old_ema) + (alpha * float(observed)), 2)
    new_count = int(current["sample_count"]) + 1
    now = _utc_now_iso()
    conn.execute(
        adapt_query(
            """
            INSERT INTO model_token_stats (
                model_id, task_type, ema_output_tokens, sample_count, updated_at
            ) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (model_id, task_type) DO UPDATE SET
                ema_output_tokens = excluded.ema_output_tokens,
                sample_count = excluded.sample_count,
                updated_at = excluded.updated_at
            """
        ),
        (model_id, task_type, new_ema, new_count, now),
    )
    return {
        "model_id": model_id,
        "task_type": task_type,
        "ema_output_tokens": new_ema,
        "sample_count": new_count,
        "updated_at": now,
    }


def log_api_spend(conn: sqlite3.Connection, entry: dict[str, Any]) -> None:
    """Record an API spend entry."""
    params = {
        "call_id": entry["call_id"],
        "timestamp": entry.get("timestamp") or _utc_now_iso(),
        "model_name": entry["model_name"],
        "input_tokens": entry["input_tokens"],
        "output_tokens": entry["output_tokens"],
        "cached_tokens": entry.get("cached_tokens", 0),
        "cost_usd": entry["cost_usd"],
        "endpoint": entry["endpoint"],
        "user_id": entry.get("user_id"),
        "provider": entry.get("provider") or MODEL_PRICING.get(entry["model_name"], {}).get("provider"),
        "funding": entry.get("funding", "server"),
        "reasoning_tokens": entry.get("reasoning_tokens"),
        "cost_units": round(entry["cost_usd"] * COST_UNITS_PER_USD),
    }
    conn.execute(
        """
        INSERT INTO api_spend_log (
            call_id, timestamp, model_name, input_tokens,
            output_tokens, cached_tokens, cost_usd, endpoint,
            user_id, provider, funding, reasoning_tokens, cost_units
        ) VALUES (
            :call_id, :timestamp, :model_name, :input_tokens,
            :output_tokens, :cached_tokens, :cost_usd, :endpoint,
            :user_id, :provider, :funding, :reasoning_tokens, :cost_units
        )
        """,
        params,
    )


def byok_spend(conn: sqlite3.Connection, user_id: str, provider: str) -> float:
    """All recorded calls paid by this account for the specified provider."""
    row = conn.execute(adapt_query("""
        SELECT COALESCE(SUM(cost_units), 0) AS units FROM api_spend_log
        WHERE user_id = ? AND provider = ? AND funding = 'byok'
    """), (user_id, provider)).fetchone()
    return int(row["units"]) / COST_UNITS_PER_USD


def usage_by_model(
    conn: sqlite3.Connection, user_id: str | None,
    start: date | None = None, end: date | None = None,
) -> list[dict[str, Any]]:
    """Aggregate recorded calls by UTC response date, independent of game dates."""
    scope, params = _user_scope_clause("", user_id)
    predicates = [scope, "provider IS NOT NULL", "funding IS NOT NULL"]
    if start is not None:
        predicates.append("timestamp >= ?")
        params.append(start.isoformat())
    if end is not None:
        predicates.append("substr(timestamp, 1, 10) <= ?")
        params.append(end.isoformat())
    rows = conn.execute(adapt_query(f"""
        SELECT provider, model_name AS model_id, funding, COUNT(*) AS calls,
               SUM(input_tokens) AS input_tokens, SUM(cached_tokens) AS cached_tokens,
               SUM(output_tokens) AS output_tokens, SUM(reasoning_tokens) AS reasoning_tokens,
               SUM(cost_units) AS units
        FROM api_spend_log WHERE {' AND '.join(predicates)}
        GROUP BY provider, model_name, funding ORDER BY provider, model_name, funding
    """), params).fetchall()
    results = []
    for row in rows:
        values = dict(row)
        values["cost_usd"] = int(values.pop("units")) / COST_UNITS_PER_USD
        results.append(values)
    return results


def observed_moments(conn: sqlite3.Connection, user_id: str | None) -> tuple[int, int]:
    """Count real coaching opportunities per completed analysis in this history."""
    scope, params = _user_scope_clause("g", user_id)
    moments, owner = _user_scope_clause("cm", user_id)
    row = conn.execute(adapt_query(f"""
        SELECT COUNT(DISTINCT g.game_id) AS games, COUNT(cm.ply) AS moments
        FROM games g JOIN game_analysis a ON a.game_id = g.game_id
        LEFT JOIN critical_moments cm ON cm.game_id = g.game_id
            AND {moments} AND cm.is_ephemeral = 0 AND cm.is_seed = 0
        WHERE {scope} AND g.is_ephemeral = 0 AND g.is_seed = 0
    """), [*owner, *params]).fetchone()
    return int(row["games"]), int(row["moments"])
