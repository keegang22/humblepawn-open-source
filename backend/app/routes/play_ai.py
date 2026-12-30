"""Coach chat, proactive comments and coach voice. Every paid call uses the player's own key."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from backend.app.auth import check_rate_limit, get_current_user_optional
from backend.app.coach import context_budget as budget
from backend.app.coach.byok_chat import converse, find_triggers
from backend.app.coach.byok_client import ByokContext, CoachUnavailable, resolve_byok
from backend.app.coach.personality import PersonalityTranslator
from backend.app.coach.verifier import verify_coaching_explanation
from backend.app.db import get_connection, get_critical_moment, get_game, save_match_settings
from backend.app.dependencies import _active_user_id, _get_ephemeral_entry, _resolve_byok_headers
from backend.app.engines.stockfish_pool import InvalidMoveError
from backend.app.persistence.chats import open_chat, update_chat
from backend.app.schemas import (
    CoachChatReply,
    CoachChatRequest,
    CoachChatState,
    CoachingExplanation,
    CoachRegistryEntry,
    CoachVoiceRequest,
    CoachVoiceResponse,
    MatchSettingsUpdate,
    PositionDossier,
    SavedMatch,
)
from backend.app.services.matches import load_saved_match
from backend.app.sparring import active_coach

router = APIRouter()
NO_MATCH = "That match is no longer the saved one. Reopen Play AI."
RATE_LIMIT = 30


def _match(conn: sqlite3.Connection, owner: str | None, session_id: str) -> SavedMatch:
    try:
        saved = load_saved_match(conn, owner)
    except ValueError as exc:
        raise HTTPException(409, "The saved match failed validation.") from exc
    if saved is None or saved.session_id != session_id:
        raise HTTPException(404, NO_MATCH)
    return saved


def _persona(coach_id: str | None) -> CoachRegistryEntry:
    try:
        coach = active_coach(coach_id) if coach_id else None
    except InvalidMoveError as exc:
        raise HTTPException(404, "Unknown coach.") from exc
    if coach is None or not coach.is_ai_persona or not coach.personality_prompt:
        raise HTTPException(409, "This opponent does not talk. Choose an AI coach.")
    return coach


def _speaking_match(
    conn: sqlite3.Connection, owner: str | None, session_id: str,
) -> tuple[SavedMatch, CoachRegistryEntry]:
    """Refuse before any key is read when the player turned personality off."""
    saved = _match(conn, owner, session_id)
    if saved.settings.zero_personality:
        raise HTTPException(409, "Playing without personality. No AI tokens are used.")
    return saved, _persona(saved.settings.coach_id)


def _byok(request: Request, conn: sqlite3.Connection, owner: str | None) -> ByokContext:
    key, provider, model = _resolve_byok_headers(request)
    user = get_current_user_optional(request, conn)
    return resolve_byok(
        conn, header_key=key, provider=provider, requested_model=model,
        user_id=owner if user is None else str(user["user_id"]), key_vault=request.app.state.key_vault,
    )


async def _run(request: Request, work: Callable[[], Any]) -> Any:
    async with request.app.state.llm_limit:
        try:
            return await asyncio.to_thread(work)
        except CoachUnavailable as exc:
            raise HTTPException(409, str(exc)) from exc


def _stored_explanation(moment: dict[str, Any]) -> CoachingExplanation:
    """Replay the stored card against its own board evidence before restyling it."""
    try:
        card = CoachingExplanation.model_validate(json.loads(moment["coaching_json"])["card"])
        dossier = PositionDossier.model_validate_json(moment["dossier_json"])
        passed = verify_coaching_explanation(
            card, dossier.fen_before, dossier.fen_after, dossier.win_pct_drop, dossier=dossier,
        ).passed
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(409, "The stored explanation failed validation.") from exc
    if not passed:
        raise HTTPException(409, "The stored explanation failed validation.")
    return card


@router.get("/api/play-ai/{match_id}/chat", response_model=CoachChatState)
def chat_state(request: Request, match_id: str) -> CoachChatState:
    with closing(get_connection(request.app.state.db_path)) as conn:
        check_rate_limit(conn, request, "play-ai-read", 120)
        owner = _active_user_id(request, conn)
        saved = _match(conn, owner, match_id)
        coach = _persona(saved.settings.coach_id)
        used, chat = open_chat(conn, owner, match_id)
    floor = coach.min_context_tokens or 0
    cap = saved.settings.token_cap
    return CoachChatState(
        messages=chat["messages"], tokens_used_game=used,
        tokens_cap_game=budget.DEFAULT_GAME_TOKEN_CAP if cap is None else cap,
        min_context_tokens=floor,
        context_window_tokens=budget.clamp_context_window(saved.settings.context_window_tokens, floor),
    )


@router.post("/api/play-ai/{match_id}/settings", response_model=SavedMatch)
def chat_settings(request: Request, match_id: str, payload: MatchSettingsUpdate) -> SavedMatch:
    with closing(get_connection(request.app.state.db_path)) as conn:
        check_rate_limit(conn, request, "play-ai", RATE_LIMIT)
    with closing(get_connection(request.app.state.db_path)) as conn, conn:
        owner = _active_user_id(request, conn)
        saved = _match(conn, owner, match_id)
        if payload.session_id != match_id or payload.revision != saved.revision:
            raise HTTPException(409, NO_MATCH)
        window = payload.context_window_tokens
        coach = active_coach(saved.settings.coach_id) if saved.settings.coach_id else None
        # load_saved_match already replaced a retired coach, so this lookup cannot fail.
        if window is not None and coach is not None and coach.min_context_tokens is not None:
            window = budget.clamp_context_window(window, coach.min_context_tokens)
        settings = saved.settings.model_copy(update={
            "zero_personality": payload.zero_personality, "speak_to_me": payload.speak_to_me,
            "token_cap": payload.token_cap, "context_window_tokens": window,
        })
        updated = saved.model_copy(update={"settings": settings})
        if not save_match_settings(conn, owner, updated):
            raise HTTPException(409, NO_MATCH)
    return updated


@router.post("/api/play-ai/{match_id}/chat", response_model=CoachChatReply)
async def chat(request: Request, match_id: str, payload: CoachChatRequest) -> CoachChatReply:
    state = request.app.state

    def work() -> CoachChatReply:
        with closing(get_connection(state.db_path)) as conn:
            check_rate_limit(conn, request, "play-ai", RATE_LIMIT)
            owner = _active_user_id(request, conn)
            saved, coach = _speaking_match(conn, owner, match_id)
            ctx = _byok(request, conn, owner)
            user = get_current_user_optional(request, conn)
            reply = converse(
                conn, owner=owner, match=saved, coach=coach, ctx=ctx, message=payload.message,
                player_name=str(user["username"]) if user else None,
                gemini=state.genai_client, openai=state.openai_client,
            )
        return CoachChatReply(**asdict(reply))

    return await _run(request, work)


@router.post("/api/play-ai/{match_id}/proactive", response_model=CoachChatReply)
async def proactive(request: Request, match_id: str) -> CoachChatReply:
    state = request.app.state

    def work() -> CoachChatReply:
        with closing(get_connection(state.db_path)) as conn:
            check_rate_limit(conn, request, "play-ai", RATE_LIMIT)
            owner = _active_user_id(request, conn)
            saved, coach = _speaking_match(conn, owner, match_id)
            used, history = open_chat(conn, owner, match_id)
            cap = saved.settings.token_cap
            cap = budget.DEFAULT_GAME_TOKEN_CAP if cap is None else cap
            quiet = CoachChatReply(
                status="no_trigger", reply_text="", tokens_used_turn=0, tokens_used_game=used,
                tokens_cap_game=cap, ai_generated=False,
            )
            if not saved.settings.speak_to_me or used >= cap:
                return quiet
            ctx = _byok(request, conn, owner)
            triggers, swing = find_triggers(saved, coach, history["fired"], state.stockfish_pool)
            update_chat(conn, owner, match_id, swing=swing)
            if not triggers:
                return quiet
            chosen = triggers[0]
            if not update_chat(conn, owner, match_id, claim=chosen.key):
                return quiet
            try:
                reply = converse(
                    conn, owner=owner, match=saved, coach=coach, ctx=ctx, trigger=chosen,
                    gemini=state.genai_client, openai=state.openai_client,
                )
            except CoachUnavailable:
                update_chat(conn, owner, match_id, release=chosen.key)
                raise
        return CoachChatReply(**asdict(reply))

    return await _run(request, work)


@router.post("/api/games/{game_id}/moments/{ply}/voice", response_model=CoachVoiceResponse)
async def coach_voice(request: Request, game_id: str, ply: int, payload: CoachVoiceRequest) -> CoachVoiceResponse:
    """Restyle the stored, verified explanation. The client never supplies the text."""
    state = request.app.state

    def work() -> CoachVoiceResponse:
        coach = _persona(payload.coach_id)
        with closing(get_connection(state.db_path)) as conn:
            check_rate_limit(conn, request, "play-ai", RATE_LIMIT)
            owner = _active_user_id(request, conn)
            entry = _get_ephemeral_entry(request, game_id, owner)
            if entry is not None:
                moment = entry["critical_moments"].get(ply)
            elif get_game(conn, game_id, user_id=owner, enforce_scope=True) is not None:
                moment = get_critical_moment(conn, game_id, ply)
            else:
                moment = None
            if not moment or not moment.get("coaching_json"):
                raise HTTPException(404, "Explain this move first.")
            explanation = _stored_explanation(moment)
            styled = PersonalityTranslator(
                conn, gemini=state.genai_client, openai=state.openai_client,
            ).translate(explanation, coach, _byok(request, conn, owner))
        return CoachVoiceResponse(**asdict(styled), ai_generated=styled.applied)

    return await _run(request, work)
