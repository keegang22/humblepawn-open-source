"""Verified coaching, cache and usage shared by single, streaming and batch requests."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from backend.app.coach.router import explain_critical_moment_with_usage, get_spend_totals
from backend.app.crypto import KeyVault
from backend.app.db import get_connection, get_critical_moment, get_game, get_game_analysis
from backend.app.persistence.games import store_coaching_if_current
from backend.app.pricing import ProviderName
from backend.app.schemas import (
    ClientMaiaCalibrationPayload,
    ExplainResponse,
    UsageCostBreakdown,
)
from backend.app.services.coaching_cache import prepare_coaching


@dataclass(frozen=True, slots=True)
class CoachingContext:
    db_path: Path
    user_id: str | None
    user_elo: int
    leaks: list[str]
    provider: ProviderName
    model: str | None
    key: str | None = field(repr=False)
    vault: KeyVault | None = field(repr=False)
    gemini: Any = field(repr=False)
    openai: Any = field(repr=False)
    engine_sha256: str

    def monthly_spend(self) -> float:
        with closing(get_connection(self.db_path)) as conn:
            return get_spend_totals(conn, user_id=self.user_id)[1]


def explain_one(
    context: CoachingContext, moment: dict[str, Any], *, refresh: bool,
    endpoint: str, ephemeral: dict[str, Any] | None = None,
    maia_calibration: ClientMaiaCalibrationPayload | None = None,
) -> ExplainResponse:
    game_id = str(moment["game_id"])
    ply = int(moment["ply"])
    if ephemeral is None:
        with closing(get_connection(context.db_path)) as conn:
            if get_game(conn, game_id, user_id=context.user_id, enforce_scope=True) is None:
                raise HTTPException(404, "Game unavailable")
            analysis = get_game_analysis(conn, game_id)
            current = get_critical_moment(conn, game_id, ply)
    else:
        if ("owner_user_id" not in ephemeral or ephemeral["owner_user_id"] != context.user_id
                or ephemeral["game"]["game_id"] != game_id or not ephemeral["game"]["is_ephemeral"]):
            raise HTTPException(404, "Game unavailable")
        analysis = ephemeral["analysis"]
        moments = ephemeral["critical_moments"]
        current = moments.get(ply)
    if (current is None or current["game_id"] != game_id or current["ply"] != ply
            or current["dossier_json"] != moment["dossier_json"]):
        raise HTTPException(409, "Analysis changed. Reload the game.")
    try:
        cache = prepare_coaching(
            current, analysis, user_id=context.user_id, user_elo=context.user_elo, leaks=context.leaks,
            provider=context.provider, model=context.model, engine_sha256=context.engine_sha256,
            ephemeral=ephemeral is not None, calibration=maia_calibration,
        )
    except ValueError:
        raise HTTPException(409, "Inconsistent coaching data. Analyze the game again.") from None
    cached = None if refresh else cache.read(current)
    if cached is not None:
        return ExplainResponse(
            game_id=game_id, ply=ply, cached=True, explanation=cached,
            usage=UsageCostBreakdown(
                provider=context.provider, model_id=cached.explanation_model,
                cumulative_spend_usd=context.monthly_spend(),
            ),
        )

    explanation, usage = explain_critical_moment_with_usage(
        cache.dossier, db_path=context.db_path, client=context.gemini,
        openai_client=context.openai, task_type="critical_moment",
        endpoint=endpoint, provider=context.provider, model_override=context.model,
        byok_api_key=context.key, user_id=context.user_id, key_vault=context.vault,
    )
    fields = {
        "coaching_json": cache.encode(explanation),
        "explanation_outcome": explanation.explanation_outcome,
        "explanation_reason": explanation.explanation_reason,
        "explanation_model": explanation.explanation_model,
    }
    if ephemeral is not None:
        # Write only to the captured generation, never to a replacement map.
        if ephemeral["critical_moments"] is not moments or ephemeral["analysis"] is not analysis:
            raise HTTPException(409, "Analysis changed. Reload the game.")
        if cache.provenance:
            moments[ply] = {**current, **fields}
    elif cache.provenance and analysis is not None:
        with closing(get_connection(context.db_path)) as conn, conn:
            if not store_coaching_if_current(conn, current, analysis, context.user_id, fields):
                raise HTTPException(409, "Analysis changed. Reload the game.")
    return ExplainResponse(
        game_id=game_id, ply=ply, cached=False, explanation=explanation,
        usage=UsageCostBreakdown(
            exact_cost_usd=usage.exact_cost_usd, input_tokens=usage.input_tokens,
            cached_tokens=usage.cached_tokens, output_tokens=usage.output_tokens,
            reasoning_or_thought_tokens=usage.reasoning_or_thought_tokens,
            provider=usage.provider, model_id=usage.model_id,
            cumulative_spend_usd=context.monthly_spend(),
        ),
    )
