"""Select a model and reasoning budget from verified board facts."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Literal

from backend.app.pricing import DEFAULT_GEMINI_MODEL, DEFAULT_OPENAI_MODEL, ProviderName
from backend.app.schemas import PositionDossier

DEFAULT_FAST_MODEL = "gemini-3.5-flash-lite"
DEFAULT_REASONING_MODEL = DEFAULT_GEMINI_MODEL
DEFAULT_OPENAI_FAST_MODEL = "gpt-6-luna"
DEFAULT_OPENAI_REASONING_MODEL = DEFAULT_OPENAI_MODEL


_CONCRETE_TACTICAL_MOTIFS = frozenset(
    {
        "hanging_piece",
        "missed_mate",
        "back_rank_mate",
        "smothered_mate",
        "fork",
        "pin",
        "skewer",
        "discovered_attack",
        "double_check",
    }
)

_CONCRETE_TACTICAL_CONCEPTS = frozenset(
    {
        "missed_mate",
        "forced_mate",
        "hanging_piece",
        "immediate_material_loss",
        "fork",
        "pin",
        "skewer",
        "missed_fork",
        "missed_pin",
        "missed_skewer",
        "discovered_attack",
        "double_check",
    }
)

TaskType = Literal["critical_moment", "ordinary_move", "summary", "what_if"]


@dataclass(frozen=True)
class RouteDecision:
    """Resolved provider, model, and thinking configuration for a coaching call."""

    tier: Literal["fast", "reasoning"]
    model_name: str
    thinking_level: str
    reason: str
    provider: ProviderName = "gemini"


def get_configured_models() -> tuple[str, str]:
    """Read fast and reasoning Gemini model IDs from environment with project defaults."""
    fast_model = os.getenv("GEMINI_FAST_MODEL", "").strip() or DEFAULT_FAST_MODEL
    reasoning_model = os.getenv("GEMINI_REASONING_MODEL", "").strip() or DEFAULT_REASONING_MODEL
    return fast_model, reasoning_model


def _supports_minimal_thinking(model_name: str) -> bool:
    lowered = model_name.lower()
    return any(
        prefix in lowered
        for prefix in ("flash-lite", "gemini-3.6-flash", "gemini-3-flash")
    )


def _has_concrete_tactical_blunder(dossier: PositionDossier) -> bool:
    if dossier.win_pct_drop < 10.0:
        return False
    if any(m.name in _CONCRETE_TACTICAL_MOTIFS for m in dossier.tactical_motifs):
        return True
    if any(t.is_hanging for t in dossier.contested_squares):
        return True
    if any(concept in _CONCRETE_TACTICAL_CONCEPTS for concept in dossier.top_concepts):
        return True
    for line in (*dossier.candidate_lines, *dossier.refutation_lines):
        if line.mate_in is not None and 1 <= abs(line.mate_in) <= 3:
            return True
    return False


def select_route(
    dossier: PositionDossier | None = None,
    *,
    task_type: TaskType = "critical_moment",
    provider: ProviderName = "gemini",
    model_override: str | None = None,
) -> RouteDecision:
    """Route concrete tactical blunders to fast model and reasoning tasks to reasoning model."""
    cleaned_override = (model_override or "").strip()
    is_hybrid = not cleaned_override or cleaned_override.lower() in (
        "smart_hybrid",
        "smart-hybrid",
        "hybrid",
    )

    if not is_hybrid:
        is_blunder = (
            task_type == "critical_moment"
            and dossier is not None
            and _has_concrete_tactical_blunder(dossier)
        )
        thinking = (
            ("minimal" if _supports_minimal_thinking(cleaned_override) else "low")
            if is_blunder
            else "medium"
        )
        return RouteDecision(
            tier="fast" if is_blunder else "reasoning",
            model_name=cleaned_override,
            thinking_level=thinking,
            reason=f"explicit_model:{cleaned_override}",
            provider=provider,
        )

    if provider == "openai":
        if task_type in ("summary", "what_if") or dossier is None:
            return RouteDecision(
                tier="reasoning",
                model_name=DEFAULT_OPENAI_REASONING_MODEL,
                thinking_level="medium",
                reason=f"reasoning_task:{task_type}",
                provider="openai",
            )
        if _has_concrete_tactical_blunder(dossier):
            return RouteDecision(
                tier="fast",
                model_name=DEFAULT_OPENAI_FAST_MODEL,
                thinking_level="low",
                reason="concrete_tactical_blunder",
                provider="openai",
            )
        return RouteDecision(
            tier="reasoning",
            model_name=DEFAULT_OPENAI_REASONING_MODEL,
            thinking_level="medium",
            reason="positional_or_nuanced_turn",
            provider="openai",
        )

    fast_model, reasoning_model = get_configured_models()

    if task_type in ("summary", "what_if") or dossier is None:
        return RouteDecision(
            tier="reasoning",
            model_name=reasoning_model,
            thinking_level="medium",
            reason=f"reasoning_task:{task_type}",
            provider="gemini",
        )

    if _has_concrete_tactical_blunder(dossier):
        thinking = "minimal" if _supports_minimal_thinking(fast_model) else "low"
        return RouteDecision(
            tier="fast",
            model_name=fast_model,
            thinking_level=thinking,
            reason="concrete_tactical_blunder",
            provider="gemini",
        )

    return RouteDecision(
        tier="reasoning",
        model_name=reasoning_model,
        thinking_level="medium",
        reason="positional_or_nuanced_turn",
        provider="gemini",
    )
