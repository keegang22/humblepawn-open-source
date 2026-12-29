"""Grounded LLM coaching prompts, deterministic template fallback, verification, and routing."""

from backend.app.coach.prompts import (
    ELO_BANDS,
    TemplateExplanationProvider,
    build_system_prompt,
    format_dossier_prompt,
    get_elo_band,
)
from backend.app.coach.router import (
    DAILY_SPEND_CAP_USD,
    DEFAULT_FAST_MODEL,
    DEFAULT_REASONING_MODEL,
    MODEL_PRICING_USD_PER_1M,
    MONTHLY_SPEND_CAP_USD,
    RouteDecision,
    calculate_cost_usd,
    explain_critical_moment,
    get_spend_totals,
    select_route,
)
from backend.app.coach.verifier import verify_coaching_explanation

__all__ = [
    "DAILY_SPEND_CAP_USD",
    "DEFAULT_FAST_MODEL",
    "DEFAULT_REASONING_MODEL",
    "ELO_BANDS",
    "MODEL_PRICING_USD_PER_1M",
    "MONTHLY_SPEND_CAP_USD",
    "RouteDecision",
    "TemplateExplanationProvider",
    "build_system_prompt",
    "calculate_cost_usd",
    "explain_critical_moment",
    "format_dossier_prompt",
    "get_elo_band",
    "get_spend_totals",
    "select_route",
    "verify_coaching_explanation",
]
