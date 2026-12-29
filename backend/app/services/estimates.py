"""Pre-call token estimates kept separate from the ledger of actual responses."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from backend.app.coach.prompts import build_representative_explain_prompt
from backend.app.coach.routing import (
    DEFAULT_OPENAI_FAST_MODEL, DEFAULT_OPENAI_REASONING_MODEL, get_configured_models,
)
from backend.app.db import get_connection, get_model_token_stats, observed_moments
from backend.app.pricing import (
    DEFAULT_GEMINI_MODEL, DEFAULT_OPENAI_MODEL, ProviderName,
    estimate_moment_cost_range, estimate_prompt_tokens, resolve_pricing_entry,
)
from backend.app.schemas import StatsEstimateRequest, StatsEstimateResponse


@dataclass(frozen=True)
class Projection:
    model: str
    prompt: int
    tokenizer: str
    output: float
    samples: int
    low_tokens: int
    high_tokens: int
    low_cost: float
    high_cost: float


def _models(provider: ProviderName, model: str | None) -> tuple[str, ...]:
    if model in ("smart_hybrid", "smart-hybrid", "hybrid"):
        if provider == "openai":
            return DEFAULT_OPENAI_FAST_MODEL, DEFAULT_OPENAI_REASONING_MODEL
        return get_configured_models()
    return (model or (DEFAULT_OPENAI_MODEL if provider == "openai" else DEFAULT_GEMINI_MODEL),)


def estimate(
    payload: StatsEstimateRequest, *, db_path: Path, user_id: str | None, elo: int,
    matching_games: int, total_available: int,
) -> StatsEstimateResponse:
    with closing(get_connection(db_path)) as conn:
        games, moments = observed_moments(conn, user_id)
    # Keep the documented initial scenario explicit until there is measured history.
    expected = round(moments / games, 3) if moments and games else 5
    source = (f"Based on {moments} decisions across {games} analyzed games."
              if moments else "Planning assumption of 5 decisions per game until there is history.")
    if payload.analysis_mode == "local":
        return StatsEstimateResponse(
            matching_games=matching_games, total_available_games=total_available,
            analysis_mode="local", expected_moments_per_game=expected,
            input_tokens_per_moment=0, ema_output_tokens=0,
            min_output_tokens_per_moment=0, max_output_tokens_per_moment=0,
            min_cost_usd=0, max_cost_usd=0, display_text="$0.00 total",
            tooltip="Local Stockfish analysis and motif detection use no provider tokens.",
        )

    provider = payload.provider or "gemini"
    choices = _models(provider, (payload.model_id or "").strip())
    prompt = build_representative_explain_prompt(user_elo=elo)
    projections: list[Projection] = []
    for model in choices:
        resolve_pricing_entry(model, fallback_provider=provider)
        count, tokenizer = estimate_prompt_tokens(prompt, provider, model)
        with closing(get_connection(db_path)) as conn:
            stats = get_model_token_stats(conn, model, "explain_moment")
        output = float(stats["ema_output_tokens"])
        bounds = estimate_moment_cost_range(
            model_id=model, provider=provider, input_tokens_per_moment=count,
            ema_output_tokens=output, total_moments=round(matching_games * expected),
        )
        projections.append(Projection(model, count, tokenizer, output, stats["sample_count"], *bounds))

    low, high = min(p.low_cost for p in projections), max(p.high_cost for p in projections)
    upper = max(projections, key=lambda p: p.high_cost)
    details = " ".join(
        f"{p.model} uses {p.prompt} input tokens ({p.tokenizer}) and "
        f"{p.low_tokens}–{p.high_tokens} output tokens per decision "
        f"({p.samples} responses in moving average)." if p.samples else
        f"{p.model} uses {p.prompt} input tokens ({p.tokenizer}) and "
        f"{p.low_tokens}–{p.high_tokens} output tokens per decision (initial estimate)."
        for p in projections
    )
    return StatsEstimateResponse(
        matching_games=matching_games, total_available_games=total_available,
        analysis_mode="ai", provider=provider,
        model_id="smart_hybrid" if len(choices) > 1 else upper.model,
        expected_moments_per_game=expected,
        input_tokens_per_moment=max(p.prompt for p in projections),
        ema_output_tokens=upper.output,
        min_output_tokens_per_moment=min(p.low_tokens for p in projections),
        max_output_tokens_per_moment=max(p.high_tokens for p in projections),
        min_cost_usd=low, max_cost_usd=high,
        display_text=f"${low:.4f} – ${high:.4f} est.",
        tooltip=f"{source} {details} Prompt size, cache hits, hidden reasoning and retries can change charges.",
    )
