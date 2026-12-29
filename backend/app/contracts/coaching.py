"""Pricing, explanations and What-If analysis."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.app.contracts.common import MoveLabel
from backend.app.contracts.dossier import (
    BoardArrow,
    ClientMaiaCalibrationPayload,
    CoachingExplanation,
    PositionDossier,
)


class UsageCostBreakdown(BaseModel):
    """Exact token and USD spend breakdown returned on AI explanation responses."""

    model_config = ConfigDict(frozen=True)

    exact_cost_usd: float = Field(default=0.0, ge=0.0)
    input_tokens: int = Field(default=0, ge=0)
    cached_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    reasoning_or_thought_tokens: int = Field(default=0, ge=0)
    provider: Literal["gemini", "openai"] | None = None
    model_id: str | None = None
    cumulative_spend_usd: float | None = Field(default=None, ge=0.0)


class PricingModelInfo(BaseModel):
    """Public pricing entry for one supported AI model."""

    model_config = ConfigDict(frozen=True)

    model_id: str
    provider: Literal["gemini", "openai"]
    display_name: str
    rates_verified_date: str
    input_per_1m: float
    cached_input_per_1m: float
    output_per_1m: float
    long_context_threshold: int


class PricingCatalogResponse(BaseModel):
    """Centralized verified model pricing catalog."""

    model_config = ConfigDict(frozen=True)

    rates_verified_date: str
    models: list[PricingModelInfo]


class ExplainRequest(BaseModel):
    """Optional request body for POST /api/games/{game_id}/explain/{ply}."""

    model_config = ConfigDict(extra="forbid")

    force_refresh: bool = False
    maia_calibration: ClientMaiaCalibrationPayload | None = None


class ExplainResponse(BaseModel):
    """Verified single-ply coaching and exact usage, with a cache hit indicator."""

    model_config = ConfigDict(frozen=True)

    game_id: str
    ply: int = Field(ge=1)
    cached: bool
    explanation: CoachingExplanation
    usage: UsageCostBreakdown | None = None


class ChatMessage(BaseModel):
    """Single message turn in a What-If coaching sandbox conversation."""

    model_config = ConfigDict(frozen=True)

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1)


class WhatIfRequest(BaseModel):
    """Request to evaluate a hypothetical candidate move on a position."""

    model_config = ConfigDict(extra="forbid")

    fen: str = Field(min_length=1)
    candidate_move_uci: str = Field(min_length=1)
    user_question: str = Field(default="Why does this move work or fail?", min_length=1)
    chat_history: list[ChatMessage] = Field(default_factory=list)
    maia_calibration: ClientMaiaCalibrationPayload | None = None


class WhatIfResponse(BaseModel):
    """Grounded Stockfish refutation + verified Gemini explanation and board arrows."""

    model_config = ConfigDict(frozen=True)

    game_id: str
    fen_before: str
    fen_after: str
    candidate_move_uci: str
    candidate_move_san: str
    best_move_uci: str
    best_move_san: str
    win_pct_before: float
    win_pct_after: float
    win_pct_drop: float
    label: MoveLabel
    expected_points_loss: float | None = Field(default=None, ge=0, le=1)
    answer: str
    arrows: list[BoardArrow]
    dossier: PositionDossier
    explanation: CoachingExplanation
    usage: UsageCostBreakdown | None = None
