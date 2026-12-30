"""Coach chat for the one saved match per account or guest, with an atomic token budget."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from backend.app.persistence.adapter import adapt_query

MAX_STORED_MESSAGES = 60


def _empty() -> dict[str, Any]:
    return {"messages": [], "fired": [], "swing": None}


def open_chat(conn: sqlite3.Connection, owner: str | None, session_id: str) -> tuple[int, dict[str, Any]]:
    """A new match starts with an empty chat and a fresh budget."""
    with conn:
        conn.execute(adapt_query("""
            INSERT INTO sparring_chats (owner_id, session_id, tokens_used, chat_json)
            VALUES (?, ?, 0, ?)
            ON CONFLICT (owner_id) DO UPDATE SET
                session_id = excluded.session_id, tokens_used = 0, chat_json = excluded.chat_json
            WHERE sparring_chats.session_id <> excluded.session_id
        """), (owner or "", session_id, json.dumps(_empty())))
        row = conn.execute(adapt_query(
            "SELECT tokens_used, chat_json FROM sparring_chats WHERE owner_id = ?"
        ), (owner or "",)).fetchone()
    return int(row["tokens_used"]), json.loads(row["chat_json"])


def reserve_tokens(conn: sqlite3.Connection, owner: str | None, session_id: str, amount: int, cap: int) -> bool:
    """Admit a request only if it fits the game budget, even when two tabs race."""
    with conn:
        result = conn.execute(adapt_query("""
            UPDATE sparring_chats SET tokens_used = tokens_used + ?
            WHERE owner_id = ? AND session_id = ? AND tokens_used + ? <= ?
        """), (amount, owner or "", session_id, amount, cap))
    return result.rowcount == 1


def adjust_tokens(conn: sqlite3.Connection, owner: str | None, session_id: str, delta: int) -> int:
    """Replace a reservation with reported usage and return the new total."""
    with conn:
        conn.execute(adapt_query("""
            UPDATE sparring_chats SET tokens_used = tokens_used + ?
            WHERE owner_id = ? AND session_id = ?
        """), (delta, owner or "", session_id))
        row = conn.execute(adapt_query(
            "SELECT tokens_used FROM sparring_chats WHERE owner_id = ? AND session_id = ?"
        ), (owner or "", session_id)).fetchone()
    return int(row["tokens_used"]) if row else 0


def update_chat(
    conn: sqlite3.Connection, owner: str | None, session_id: str, *,
    messages: list[dict[str, Any]] | None = None, claim: str | None = None,
    release: str | None = None, swing: float | None = None,
) -> bool:
    """Append messages or claim a trigger under a row lock. False means already claimed."""
    with conn:
        # A no-op write takes the row lock before the read in SQLite and PostgreSQL.
        locked = conn.execute(adapt_query("""
            UPDATE sparring_chats SET tokens_used = tokens_used WHERE owner_id = ? AND session_id = ?
        """), (owner or "", session_id))
        if locked.rowcount != 1:
            return False
        row = conn.execute(adapt_query(
            "SELECT chat_json FROM sparring_chats WHERE owner_id = ?"
        ), (owner or "",)).fetchone()
        chat = json.loads(row["chat_json"])
        if claim is not None:
            if claim in chat["fired"]:
                return False
            chat["fired"].append(claim)
        if release is not None and release in chat["fired"]:
            chat["fired"].remove(release)
        if swing is not None:
            chat["swing"] = swing
        if messages:
            chat["messages"] = [*chat["messages"], *messages][-MAX_STORED_MESSAGES:]
        conn.execute(adapt_query(
            "UPDATE sparring_chats SET chat_json = ? WHERE owner_id = ?"
        ), (json.dumps(chat, ensure_ascii=False), owner or ""))
    return True


def clear_chat(conn: sqlite3.Connection, owner: str | None) -> None:
    conn.execute(adapt_query("DELETE FROM sparring_chats WHERE owner_id = ?"), (owner or "",))
