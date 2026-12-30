"""Lichess reference data. It is shown to the player and never used for grading or coaching."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# Outcome for the player who makes the move or is to move.
TablebaseOutcome = Literal["win", "cursed-win", "draw", "blessed-loss", "loss", "unclear"]


class ReferenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fen: str = Field(min_length=1, max_length=100)


class CloudLine(BaseModel):
    """One stored line. `cp` and `mate` are from White's point of view."""

    moves_san: list[str]
    cp: int | None = None
    mate: int | None = None


class CloudReference(BaseModel):
    status: Literal["found", "not_found", "unavailable"]
    depth: int | None = None
    lines: list[CloudLine] = Field(default_factory=list)


class TablebaseMove(BaseModel):
    san: str
    uci: str
    outcome: TablebaseOutcome
    dtz: int | None = None


class TablebaseReference(BaseModel):
    """`not_applicable` means too many pieces for a tablebase."""

    status: Literal["found", "not_applicable", "unavailable"]
    outcome: TablebaseOutcome | None = None
    dtz: int | None = None
    moves: list[TablebaseMove] = Field(default_factory=list)


class PositionReference(BaseModel):
    fen: str
    cloud: CloudReference
    tablebase: TablebaseReference
