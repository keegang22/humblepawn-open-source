"""Drill queue and submitted moves."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.app.contracts.common import Side


class DrillMemory(BaseModel):
    """Retrievability at response time and the FSRS state from the last review."""

    model_config = ConfigDict(frozen=True)

    stability_days: float = Field(gt=0)
    difficulty: float = Field(ge=1, le=10)
    retrievability: float = Field(ge=0, le=1)
    last_review: str
    state: str


class DueDrillItem(BaseModel):
    """A due spaced-repetition drill enriched with position and game context."""

    model_config = ConfigDict(frozen=True)

    drill_id: str
    game_id: str
    ply: int = Field(ge=1)
    fen: str
    best_uci: str
    best_san: str | None = None
    played_san: str | None = None
    mover: Side
    motif: str | None = None
    game_phase: str | None = None
    opening_name: str | None = None
    white: str | None = None
    black: str | None = None
    win_pct_drop: float | None = None
    stage: str
    next_due_at: str
    memory: DrillMemory | None = None
    times_passed: int = Field(ge=0)
    times_failed: int = Field(ge=0)


class DueDrillsResponse(BaseModel):
    """List of spaced-repetition drills currently due for review."""

    model_config = ConfigDict(frozen=True)

    total_due: int = Field(ge=0)
    next_review_at: str | None = None
    drills: list[DueDrillItem] = Field(default_factory=list)


class DrillAttemptRequest(BaseModel):
    """User's submitted UCI move for a spaced-repetition drill."""

    model_config = ConfigDict(extra="forbid")

    move_uci: str = Field(min_length=1)
    expected_due_at: str | None = Field(default=None, min_length=1, max_length=64)
    assisted: bool = False


class DrillAttemptResponse(BaseModel):
    """Validation and spaced-repetition interval transition after a drill attempt."""

    model_config = ConfigDict(frozen=True)

    drill_id: str
    passed: bool
    rating: Literal["good", "again"]
    submitted_uci: str
    submitted_san: str
    best_uci: str
    best_san: str
    previous_stage: str
    new_stage: str
    next_due_at: str
    memory: DrillMemory | None = None
    times_passed: int = Field(ge=0)
    times_failed: int = Field(ge=0)
    win_pct_loss_vs_best: float | None = None
