"""Probe which tier a player's Gemini key has, on that key and through the spend ledger."""

from __future__ import annotations

import asyncio
from contextlib import closing
from dataclasses import asdict

from fastapi import APIRouter, HTTPException, Request

from backend.app.auth import check_rate_limit
from backend.app.coach.byok_client import ByokContext, CoachUnavailable, call_model, resolve_byok
from backend.app.coach.routing import get_configured_models
from backend.app.db import get_connection
from backend.app.dependencies import _active_user_id, _resolve_byok_headers
from backend.app.pricing import TokenCostBreakdown
from backend.app.schemas import GeminiKeyTier, UsageCostBreakdown

router = APIRouter()

# Only paid keys can call this model, so whether it answers tells the tiers apart.
PAID_ONLY_MODEL = "gemini-4-neon"
RATE_LIMIT = 5
_SYSTEM = "Reply with the single word OK."

PAID = "Paid tier. This key can use gemini-4-neon."
FREE = "Free tier. Google may use free-tier prompts and replies to improve its products."
UNKNOWN = "The tier could not be determined. The provider is limiting requests. Try again later."


def _not_entitled(error: CoachUnavailable) -> bool:
    """A free key is refused the paid model, either outright or with a zero quota."""
    if error.status_code in (403, 404):
        return True
    return error.status_code == 429 and "limit: 0" in error.provider_detail


def _probe(request: Request) -> tuple[str, str, TokenCostBreakdown | None]:
    key, provider, _ = _resolve_byok_headers(request)
    if provider != "gemini":
        raise HTTPException(400, "Only Gemini keys have a tier to test.")
    with closing(get_connection(request.app.state.db_path)) as conn:
        check_rate_limit(conn, request, "key-test", RATE_LIMIT)
        user_id = _active_user_id(request, conn)
        ctx = resolve_byok(
            conn, header_key=key, provider="gemini", requested_model=PAID_ONLY_MODEL,
            user_id=user_id, key_vault=request.app.state.key_vault,
        )

        def ask(model: str) -> TokenCostBreakdown:
            return call_model(
                conn, ByokContext("gemini", model, ctx.api_key, ctx.user_id),
                system=_SYSTEM, prompt="OK?", reply_tokens=16, endpoint="api.coach.test-key",
                task="key_test", gemini=request.app.state.genai_client,
            )[1]

        try:
            return "paid", PAID, ask(PAID_ONLY_MODEL)
        except CoachUnavailable as exc:
            if exc.status_code == 429 and not _not_entitled(exc):
                return "unknown", UNKNOWN, None
            if not _not_entitled(exc):
                raise
        return "free", FREE, ask(get_configured_models()[0])


@router.post("/api/coach/test-key", response_model=GeminiKeyTier)
async def test_key(request: Request) -> GeminiKeyTier:
    async with request.app.state.llm_limit:
        try:
            tier, detail, usage = await asyncio.to_thread(_probe, request)
        except CoachUnavailable as exc:
            raise HTTPException(409, str(exc)) from exc
    return GeminiKeyTier(
        tier=tier, detail=detail,
        usage=None if usage is None else UsageCostBreakdown(**asdict(usage)),
    )
