"""Result of probing which Gemini tier a player's own key has."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from backend.app.contracts.coaching import UsageCostBreakdown


class GeminiKeyTier(BaseModel):
    """`unknown` means the provider did not say enough to tell the tiers apart."""

    tier: Literal["paid", "free", "unknown"]
    detail: str
    usage: UsageCostBreakdown | None = None
