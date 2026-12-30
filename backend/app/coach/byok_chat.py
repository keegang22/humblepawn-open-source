"""Coach chat and "Speak to Me" for a live Play AI match.

Three prompt zones: a pinned prefix (rules and the full character bio), a compressed
match summary, and a verbatim window of recent turns sized by the player. No FEN, PGN
comment, piece list or player name is ever sent to a provider.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from typing import Any

import chess

from backend.app.analysis.tactics import detect_position_motifs
from backend.app.analysis.win_accuracy import classify_move
from backend.app.coach import context_budget as budget
from backend.app.coach.byok_client import ByokContext, call_model, output_limit
from backend.app.coach.personality import piece_moves
from backend.app.engines.stockfish_pool import AnalysisProfile, StockfishPool
from backend.app.engines.submitted import NativeEngineUnavailable
from backend.app.persistence.chats import adjust_tokens, open_chat, reserve_tokens, update_chat
from backend.app.schemas import CoachRegistryEntry, SavedMatch

BLUNDER_DROP = 8.0
MOTIF_SEVERITY = 7
VERBATIM_MESSAGES = 10
SUMMARY_BYTES = budget.SUMMARY_RESERVE_TOKENS * 3
CAP_NOTICE = "That is this game's coach token budget used up. Raise the cap in match settings to keep talking."
WITHHELD = "I named a move that is not part of this game, so that reply was withheld."
EMPTY = "The provider returned no text for that turn. Try again, or pick a different model."

_FEN = re.compile(r"(?:[pnbrqkPNBRQK1-8]+/){7}[pnbrqkPNBRQK1-8]+(?:\s+[wb](?:\s+[-A-Za-z0-9]+){0,4})?")
_PGN_TAG = re.compile(r"\[[A-Za-z]+\s+\"[^\"]*\"\]")
_PGN_COMMENT = re.compile(r"\{[^}]*\}?")


def scrub(text: str, player_name: str | None) -> str:
    """Strip positions, PGN tags and comments, and the player's name before anything leaves."""
    cleaned = _PGN_COMMENT.sub(" ", _PGN_TAG.sub(" ", _FEN.sub("[position removed]", text)))
    if player_name:
        cleaned = re.sub(re.escape(player_name), "the player", cleaned, flags=re.IGNORECASE)
    return " ".join(cleaned.split())


@dataclass(frozen=True, slots=True)
class Trigger:
    key: str
    kind: str
    fact: str


def _replay(moves_uci: list[str]) -> chess.Board:
    board = chess.Board()
    for uci in moves_uci:
        board.push_uci(uci)
    return board


def _last_user_drop(match: SavedMatch, pool: StockfishPool) -> tuple[int, float] | None:
    """Score the player's latest move with local Stockfish. No provider is involved."""
    moves = match.position.moves_uci
    parity = 0 if match.settings.user_color == "white" else 1
    index = next((i for i in range(len(moves) - 1, -1, -1) if i % 2 == parity), None)
    if index is None:
        return None
    scored = getattr(match.position, "user_win_pct_drop", None)
    if scored is not None:
        return index + 1, scored
    before = _replay(moves[:index])
    move = chess.Move.from_uci(moves[index])
    after = before.copy(stack=True)
    after.push(move)
    if after.is_game_over():
        return None
    profile = AnalysisProfile.fast_pass(depth=12, hash_mb=pool.hash_mb)
    try:
        result = classify_move(
            before, move, pool.analyze_position(before.fen(), profile), pool.analyze_position(after.fen(), profile),
        )
    except NativeEngineUnavailable:
        return None
    return index + 1, result.win_pct_loss


def find_triggers(
    match: SavedMatch, coach: CoachRegistryEntry, fired: list[str], pool: StockfishPool,
) -> tuple[list[Trigger], float | None]:
    """Triggers that apply now and have not fired, most urgent first."""
    position = match.position
    moves = position.moves_uci
    enabled = set(coach.proactive_triggers)
    found: list[Trigger] = []
    swing: float | None = None
    if "blunder" in enabled and moves:
        scored = _last_user_drop(match, pool)
        if scored is not None:
            ply, swing = scored
            if swing >= BLUNDER_DROP:
                found.append(Trigger(f"blunder:{ply}", "blunder", (
                    f"The player's move {position.moves_san[ply - 1]} lowered their winning chance "
                    f"by {swing:.0f} points."
                )))
    if "tactical_motif" in enabled and moves and not position.game_over:
        for motif in detect_position_motifs(_replay(moves)):
            if motif.severity >= MOTIF_SEVERITY and motif.name != "advanced_pawn":
                key = f"motif:{motif.name}:{''.join(sorted(motif.squares))}"
                found.append(Trigger(key, "tactical_motif", f"A verified board fact: {motif.description_fact}"))
                break
    if "out_of_book" in enabled and moves and not position.is_book_position:
        found.append(Trigger("out_of_book", "out_of_book", "The game has just left known opening theory."))
    if "game_start" in enabled and len(moves) <= 2:
        found.append(Trigger("game_start", "game_start", "The game is just starting. Greet the player."))
    full_moves = len(moves) // 2
    if "every_5_full_moves" in enabled and full_moves and full_moves % 5 == 0:
        found.append(Trigger(f"move:{full_moves}", "every_5_full_moves", f"{full_moves} full moves have been played."))
    return [item for item in found if item.key not in fired], swing


def _match_summary(match: SavedMatch, chat: dict[str, Any], older: list[dict[str, Any]]) -> str:
    position = match.position
    recent = position.moves_san[-4:]
    lines = [
        f"Player colour: {match.settings.user_color}. Moves played: {len(position.moves_san)}.",
        f"Opening: {position.opening_name or 'not identified'}.",
        f"Last moves: {' '.join(recent) if recent else 'none yet'}.",
    ]
    if chat.get("swing") is not None:
        lines.append(f"The player's latest move changed their winning chance by -{chat['swing']:.0f} points.")
    if position.game_over:
        lines.append(f"The game is over: {position.result} {position.termination or ''}.")
    remarks = [item["text"].split(". ")[0] for item in older if item["role"] == "coach"]
    if remarks:
        lines.append("Earlier you said: " + " / ".join(remarks[-6:]))
    summary = "\n".join(lines)
    return summary.encode("utf-8")[:SUMMARY_BYTES].decode("utf-8", "ignore")


def assemble_prompt(
    match: SavedMatch, coach: CoachRegistryEntry, chat: dict[str, Any], *,
    request: str, context_window: int,
) -> tuple[str, str]:
    """Return (pinned prefix, variable input). The prefix is never trimmed."""
    assert coach.personality_prompt
    system = budget.system_instruction(coach.personality_prompt)
    history = [item for item in chat["messages"] if item.get("kind") != "notice"]
    reserved_summary = budget.SUMMARY_RESERVE_TOKENS
    room = (context_window - budget.estimate_tokens(system) - reserved_summary
            - budget.MAX_REPLY_TOKENS - budget.estimate_tokens(request))
    kept: list[str] = []
    for item in reversed(history[-VERBATIM_MESSAGES:]):
        line = f"{'You' if item['role'] == 'coach' else 'Player'}: {item['text']}"
        room -= budget.estimate_tokens(line) + 1
        if room < 0:
            break
        kept.append(line)
    older = history[:len(history) - len(kept)]
    parts = ["Match facts:\n" + _match_summary(match, chat, older)]
    if kept:
        parts.append("Recent conversation:\n" + "\n".join(reversed(kept)))
    parts.append(request)
    return system, "\n\n".join(parts)


@dataclass(frozen=True, slots=True)
class Reply:
    status: str
    reply_text: str
    tokens_used_turn: int
    tokens_used_game: int
    tokens_cap_game: int
    ai_generated: bool
    trigger: str | None = None
    usage: dict[str, Any] | None = None


def converse(
    conn: sqlite3.Connection, *, owner: str | None, match: SavedMatch, coach: CoachRegistryEntry,
    ctx: ByokContext, message: str | None = None, trigger: Trigger | None = None,
    player_name: str | None = None, gemini: Any | None = None, openai: Any | None = None,
) -> Reply:
    """Send one turn. The caller must already have checked that personality is on."""
    session = match.session_id
    cap = match.settings.token_cap if match.settings.token_cap is not None else budget.DEFAULT_GAME_TOKEN_CAP
    used, chat = open_chat(conn, owner, session)
    floor = coach.min_context_tokens or 0
    window = budget.clamp_context_window(match.settings.context_window_tokens, floor)
    if message is not None:
        said = scrub(message, player_name)
        request = f"Player: {said}\nAnswer the player."
    else:
        assert trigger is not None
        said = ""
        request = f"Comment unprompted on this, without repeating yourself: {trigger.fact}"
    system, prompt = assemble_prompt(match, coach, chat, request=request, context_window=window)
    kind = trigger.kind if trigger else None
    estimate = (budget.estimate_tokens(system) + budget.estimate_tokens(prompt)
                + output_limit(ctx, budget.MAX_REPLY_TOKENS))
    if not reserve_tokens(conn, owner, session, estimate, cap):
        return Reply("cap_reached", CAP_NOTICE, 0, used, cap, False, kind)
    try:
        text, usage = call_model(
            conn, ctx, system=system, prompt=prompt, reply_tokens=budget.MAX_REPLY_TOKENS,
            endpoint="play_ai.proactive" if trigger else "play_ai.chat", task="play_ai_chat",
            gemini=gemini, openai=openai,
        )
    except BaseException:
        adjust_tokens(conn, owner, session, -estimate)
        raise
    spent = usage.input_tokens + usage.output_tokens
    total = adjust_tokens(conn, owner, session, spent - estimate)

    # Only moves from this game, or ones the player raised, may appear in a reply.
    allowed = {move.rstrip("+#") for move in match.position.moves_san}
    allowed |= piece_moves(" ".join(
        [said, *(item["text"] for item in chat["messages"] if item["role"] == "player")]
    ))
    status, ai = "ok", True
    if not text:
        status, text, ai = "empty", EMPTY, False
    elif not piece_moves(text) <= allowed:
        status, text, ai = "withheld", WITHHELD, False
    ply = len(match.position.moves_uci)
    stored: list[dict[str, Any]] = []
    if said:
        stored.append({"role": "player", "text": said, "kind": "chat", "ply": ply})
    stored.append({"role": "coach", "text": text, "kind": "notice" if not ai else (kind or "chat"), "ply": ply})
    update_chat(conn, owner, session, messages=stored)
    return Reply(status, text, spent, total, cap, ai, kind, usage.to_dict())
