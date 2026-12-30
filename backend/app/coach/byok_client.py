"""One paid call on the player's own key, admitted and settled through the spend ledger."""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass, field
from typing import Any

from openai import OpenAI

from backend.app.coach.providers import (
    _extract_openai_output_text,
    call_gemini_text,
    call_openai_text,
    create_gemini_client,
    log_transport_failure,
    request_bytes,
    response_usage,
)
from backend.app.coach.routing import DEFAULT_OPENAI_FAST_MODEL, get_configured_models
from backend.app.crypto import KeyVault
from backend.app.db import get_user_api_key_record
from backend.app.pricing import (
    MODEL_PRICING,
    ProviderName,
    TokenCostBreakdown,
    is_reasoning_model,
)
from backend.app.services.spend import SpendBlocked, reserve_call, settle_call, transport_failed

TIMEOUT_SECONDS = 30.0
# Reasoning models bill hidden thinking as output, so a short reply needs room for both.
REASONING_HEADROOM_TOKENS = 1024


class CoachUnavailable(RuntimeError):
    """No reply can be produced. The message is safe to show to the player.

    `status_code` and `provider_detail` describe a refused request for callers that must tell
    refusals apart. The detail is provider text and is never shown or logged.
    """

    def __init__(self, message: str, status_code: int | None = None, provider_detail: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.provider_detail = provider_detail


@dataclass(frozen=True, slots=True)
class ByokContext:
    provider: ProviderName
    model: str
    api_key: str = field(repr=False)
    user_id: str | None


_BLOCKED = {
    "spend_cap_reached": "Your spending cap for this provider is reached.",
    "spend_cap_exceeded": "That reply crossed your spending cap, so it was not shown.",
    "usage_unavailable": "An earlier request has no usage record, so new paid requests are paused.",
    "concurrency_limit": "Too many coach requests are running. Try again shortly.",
}


def chat_model(provider: ProviderName, requested: str | None) -> str:
    """Honor a priced model the player picked. Smart Hybrid chats on the low-cost tier."""
    if requested and MODEL_PRICING.get(requested, {}).get("provider") == provider:
        return requested
    return DEFAULT_OPENAI_FAST_MODEL if provider == "openai" else get_configured_models()[0]


def resolve_byok(
    conn: sqlite3.Connection, *, header_key: str | None, provider: ProviderName,
    requested_model: str | None, user_id: str | None, key_vault: KeyVault,
) -> ByokContext:
    """A header key is a guest's own. A signed-in player uses the encrypted Wallet key."""
    key = (header_key or "").strip()
    if not key and user_id:
        row = get_user_api_key_record(conn, user_id, provider)
        if row and row.get("encrypted_key"):
            try:
                key = key_vault.decrypt(str(row["encrypted_key"])).strip()
            except ValueError as exc:
                raise CoachUnavailable("Your saved API key could not be read. Add it again in the Wallet.") from exc
    if not key:
        label = "OpenAI API" if provider == "openai" else "Gemini API"
        raise CoachUnavailable(f"Add your {label} key in the Wallet to chat with this coach.")
    return ByokContext(provider, chat_model(provider, requested_model), key, user_id)


def output_limit(ctx: ByokContext, reply_tokens: int) -> int:
    return reply_tokens + (REASONING_HEADROOM_TOKENS if is_reasoning_model(ctx.model) else 0)


def call_model(
    conn: sqlite3.Connection, ctx: ByokContext, *, system: str, prompt: str, reply_tokens: int,
    endpoint: str, task: str, gemini: Any | None = None, openai: Any | None = None,
) -> tuple[str, TokenCostBreakdown]:
    """Make exactly one attempt. The charge commits before any reply text is read."""
    limit = output_limit(ctx, reply_tokens)
    if ctx.provider == "openai":
        client = openai
        if client is None:
            client = OpenAI(api_key=ctx.api_key)
            client.max_retries = 0
    else:
        client = gemini or create_gemini_client(ctx.api_key)
    try:
        call_id = reserve_call(
            conn, request_id=uuid.uuid4().hex, attempt=0, endpoint=endpoint, user_id=ctx.user_id,
            task=task, byok=True, provider=ctx.provider, model=ctx.model,
            input_bytes=request_bytes(system, prompt, {}), max_output_tokens=limit,
        )
    except SpendBlocked as exc:
        raise CoachUnavailable(_BLOCKED.get(str(exc), "The request was not admitted.")) from exc
    try:
        if ctx.provider == "openai":
            response = call_openai_text(client, ctx.model, system, prompt, limit, TIMEOUT_SECONDS)
        else:
            response = call_gemini_text(client, ctx.model, system, prompt, limit, TIMEOUT_SECONDS)
    except Exception as exc:
        transport_failed(conn, call_id)
        log_transport_failure(exc)
        status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
        raise CoachUnavailable(
            "The provider did not answer. Check your key and try again.",
            status if isinstance(status, int) else None, str(exc),
        ) from None
    try:
        usage = settle_call(conn, call_id, response_usage(response))
    except SpendBlocked as exc:
        raise CoachUnavailable(_BLOCKED.get(str(exc), "The reply could not be accounted for.")) from exc
    text = (_extract_openai_output_text(response) if ctx.provider == "openai"
            else getattr(response, "output_text", None))
    return (text or "").strip(), usage
