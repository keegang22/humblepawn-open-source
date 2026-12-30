"""UTC spend totals and server-funded coaching guardrails."""

from __future__ import annotations

import math
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any

from backend.app.db import (
    COST_UNITS_PER_USD, _user_scope_clause, adapt_query, byok_spend, is_postgres_mode,
    log_api_spend, update_model_token_stats,
)
from backend.app.pricing import (
    RATES_VERIFIED_DATE, TokenCostBreakdown, calculate_cost_usd, calculate_gemini_cost,
    calculate_openai_cost, resolve_pricing_entry,
)

DAILY_SPEND_CAP_USD = 1.00
MONTHLY_SPEND_CAP_USD = 9.50
MAX_IN_FLIGHT = 6
MAX_OUTPUT_TOKENS = 4096


class SpendBlocked(RuntimeError):
    """A paid call cannot be safely admitted or its result cannot be used."""


def _lock_ledger(conn: sqlite3.Connection) -> None:
    # Serialize admission and settlement across processes, never across network I/O.
    if is_postgres_mode():
        conn.execute("LOCK TABLE provider_calls IN SHARE ROW EXCLUSIVE MODE")
    elif not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")


def _units(usd: float) -> int:
    return round(usd * COST_UNITS_PER_USD)


def _account_limit(conn: sqlite3.Connection, user_id: str | None, provider: str) -> int | None:
    if not user_id:
        return None
    sql = "SELECT budget_cap_usd FROM user_api_keys WHERE user_id = ? AND provider = ?"
    if is_postgres_mode():
        sql += " FOR UPDATE"
    row = conn.execute(adapt_query(sql), (user_id, provider)).fetchone()
    if row is None or row["budget_cap_usd"] is None:
        return None
    cap = row["budget_cap_usd"]
    if not isinstance(cap, (float, int)) or not math.isfinite(cap) or cap < 0:
        # A broken limit must prevent admission without discarding in-flight charges.
        return 0
    return _units(cap)


def _remaining(
    conn: sqlite3.Connection, funding: str, user_id: str | None, provider: str,
    cap: int | None, now: datetime,
) -> int | None:
    if funding == "byok":
        if cap is None or not user_id:
            return None
        return cap - _units(byok_spend(conn, user_id, provider))
    daily, monthly = get_spend_totals(conn, now_utc=now, server_only=True)
    return min(_units(DAILY_SPEND_CAP_USD) - _units(daily),
               _units(MONTHLY_SPEND_CAP_USD) - _units(monthly))


def reserve_call(
    conn: sqlite3.Connection, *, request_id: str, attempt: int, endpoint: str, task: str,
    user_id: str | None, byok: bool, provider: str, model: str, input_bytes: int,
    now_utc: datetime | None = None, max_output_tokens: int = MAX_OUTPUT_TOKENS,
) -> str:
    """Reserve uncached input at a byte per token plus framing and bounded output."""
    if provider not in ("openai", "gemini"):
        raise ValueError("Unsupported provider")
    resolve_pricing_entry(model, fallback_provider=provider)
    if type(input_bytes) is not int or input_bytes <= 0:
        raise ValueError("Invalid prompt length")
    reserved = _units(calculate_cost_usd(model, input_bytes + 1024, max_output_tokens))
    funding = "byok" if byok else "server"
    call_id = uuid.uuid4().hex
    with conn:
        _lock_ledger(conn)
        now = now_utc or datetime.now(timezone.utc)
        cap = _account_limit(conn, user_id, provider) if byok else None
        remaining = _remaining(conn, funding, user_id, provider, cap, now)
        scope = "funding = ?"
        params = [funding]
        if byok:
            scope += " AND provider = ? AND COALESCE(user_id, '') = ?"
            params.extend([provider, user_id or ""])
        # Include unfinished calls from earlier UTC periods. Their response can land today.
        holds = conn.execute(adapt_query(f"""
            SELECT status, reserved_units FROM provider_calls
            WHERE {scope} AND status IN ('pending', 'unknown', 'transport_error')
        """), params).fetchall()
        if any(row["status"] == "unknown" for row in holds):
            raise SpendBlocked("usage_unavailable")
        if sum(row["status"] == "pending" for row in holds) >= MAX_IN_FLIGHT:
            raise SpendBlocked("concurrency_limit")
        if remaining is not None and reserved + sum(row["reserved_units"] for row in holds) > remaining:
            raise SpendBlocked("spend_cap_reached")
        conn.execute(adapt_query("""
            INSERT INTO provider_calls (
                call_id, request_id, attempt, started_at, endpoint, task, user_id, funding,
                provider, model_name, rate_version, reserved_units, cap_units, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')
        """), (call_id, request_id, attempt, now.isoformat(), endpoint, task, user_id, funding,
               provider, model, RATES_VERIFIED_DATE, reserved, cap))
    return call_id


def _finish(conn: sqlite3.Connection, call_id: str, status: str, now: datetime) -> None:
    updated = conn.execute(adapt_query("""
        UPDATE provider_calls SET status = ?, finished_at = ?
        WHERE call_id = ? AND status = 'pending'
    """), (status, now.isoformat(), call_id))
    if updated.rowcount != 1:
        raise SpendBlocked("invalid_reservation")


def transport_failed(conn: sqlite3.Connection, call_id: str) -> None:
    # Release the concurrency slot, retain the hold until billing is reconciled.
    with conn:
        _lock_ledger(conn)
        _finish(conn, call_id, "transport_error", datetime.now(timezone.utc))


def settle_call(conn: sqlite3.Connection, call_id: str, telemetry: Any) -> TokenCostBreakdown:
    """Price against the reserved route. Commit unknown/overrun states before raising."""
    with conn:
        _lock_ledger(conn)
        row = conn.execute(adapt_query(
            "SELECT * FROM provider_calls WHERE call_id = ? AND status = 'pending'"
        ), (call_id,)).fetchone()
        if row is None:
            raise SpendBlocked("invalid_reservation")
        now = datetime.now(timezone.utc)
        model = row["model_name"]
        try:
            if row["provider"] == "gemini":
                usage = calculate_gemini_cost(
                    telemetry, model, response_date=now.date(), require_output=True,
                )
            else:
                usage = calculate_openai_cost(telemetry, model)
        except ValueError:
            _finish(conn, call_id, "unknown", now)
            failure = "usage_unavailable"
        else:
            byok = row["funding"] == "byok"
            user_id, provider = row["user_id"], row["provider"]
            cap = row["cap_units"]
            if byok:
                current = _account_limit(conn, user_id, provider)
                if current is not None:
                    cap = min(cap, current) if cap is not None else current
            remaining = _remaining(conn, row["funding"], user_id, provider, cap, now)
            actual = _units(usage.exact_cost_usd)
            over = actual > row["reserved_units"] or (remaining is not None and actual > remaining)
            _write_usage(conn, usage, call_id=call_id, timestamp=now.isoformat(),
                         endpoint=row["endpoint"], user_id=user_id, byok=byok, task=row["task"])
            _finish(conn, call_id, "overrun" if over else "settled", now)
            failure = "spend_cap_exceeded" if over else None
    if failure:
        raise SpendBlocked(failure)
    return usage


def record_usage(
    conn: sqlite3.Connection, usage: TokenCostBreakdown, *, endpoint: str,
    user_id: str | None, byok: bool, task: str,
) -> None:
    """Commit each response before attempting any verification, parsing or retry."""
    with conn:
        _lock_ledger(conn)
        _write_usage(conn, usage, endpoint=endpoint, user_id=user_id, byok=byok, task=task,
                     call_id=uuid.uuid4().hex, timestamp=datetime.now(timezone.utc).isoformat())


def _write_usage(
    conn: sqlite3.Connection, usage: TokenCostBreakdown, *, endpoint: str,
    user_id: str | None, byok: bool, task: str, call_id: str, timestamp: str,
) -> None:
    log_api_spend(conn, {
        "call_id": call_id,
        "timestamp": timestamp,
        "model_name": usage.model_id,
        "provider": usage.provider,
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cached_tokens": usage.cached_tokens,
        "reasoning_tokens": usage.reasoning_or_thought_tokens,
        "cost_usd": usage.exact_cost_usd,
        "endpoint": endpoint,
        "funding": "byok" if byok else "server",
        "user_id": user_id,
    })
    if usage.output_tokens:
        update_model_token_stats(conn, usage.model_id, task, usage.output_tokens)


def _parse_utc_timestamp(raw_ts: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(raw_ts)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def get_spend_totals(
    conn: sqlite3.Connection,
    *,
    now_utc: datetime | None = None,
    user_id: str | None = None,
    server_only: bool = False,
) -> tuple[float, float]:
    """Return (utc_daily_spend_usd, utc_monthly_spend_usd) from api_spend_log."""
    current = now_utc.astimezone(timezone.utc) if now_utc else datetime.now(timezone.utc)
    today = current.date()
    current_ym = (current.year, current.month)

    scope, params = _user_scope_clause("", user_id)
    if server_only:
        # Pre-migration charges remain in the guardrail without guessing who paid.
        scope, params = "(funding IS NULL OR funding = 'server')", []
    else:
        scope = f"{scope} AND provider IS NOT NULL"
    rows = conn.execute(adapt_query(f"""
        SELECT timestamp, cost_usd, cost_units FROM api_spend_log
        WHERE {scope} AND timestamp >= ?
    """), [*params, current.date().replace(day=1).isoformat()]).fetchall()
    daily_total = 0
    monthly_total = 0
    for row in rows:
        ts = _parse_utc_timestamp(str(row["timestamp"]))
        if ts is None:
            continue
        cost = (int(row["cost_units"]) if row["cost_units"] is not None
                else _units(float(row["cost_usd"])))
        if (ts.year, ts.month) == current_ym:
            monthly_total += cost
            if ts.date() == today:
                daily_total += cost
    return daily_total / COST_UNITS_PER_USD, monthly_total / COST_UNITS_PER_USD


def _is_spend_cap_reached(
    conn: sqlite3.Connection,
    *,
    now_utc: datetime | None = None,
) -> bool:
    daily_spend, monthly_spend = get_spend_totals(conn, now_utc=now_utc, server_only=True)
    return daily_spend >= DAILY_SPEND_CAP_USD or monthly_spend >= MONTHLY_SPEND_CAP_USD
