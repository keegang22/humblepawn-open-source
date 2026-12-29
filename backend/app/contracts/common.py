"""Shared chess notation, labels and validators."""

from __future__ import annotations

import re
from typing import Literal

DEFAULT_HASH_MB = 64
MAX_FOCUSED_DEPTH = 24
MAX_LINE_PLIES = 8

_SQUARE_RE = re.compile(r"^[a-h][1-8]$")
_UCI_MOVE_RE = re.compile(r"^[a-h][1-8][a-h][1-8][qrbn]?$")

EloBand = Literal["<1000", "1000-1400", "1400-1800", "1800-2200", "2200+"]
DrillStage = Literal["4h", "1d", "3d", "1w", "2w", "1m"]

Side = Literal["white", "black"]
GamePhase = Literal["opening", "middlegame", "endgame"]
ClockBucket = Literal["time_trouble", "low", "normal", "unknown"]

MoveLabel = Literal[
    "brilliant",
    "great",
    "best",
    "good",
    "inaccuracy",
    "mistake",
    "blunder",
]

TacticalMotifName = Literal[
    "fork",
    "pin",
    "skewer",
    "discovered_attack",
    "double_check",
    "hanging_piece",
    "sacrifice",
    "back_rank_mate",
    "smothered_mate",
    "promotion",
    "en_passant",
    "advanced_pawn",
    "missed_mate",
]


def _validate_square_list(values: list[str]) -> list[str]:
    for sq in values:
        if not _SQUARE_RE.match(sq):
            raise ValueError(f"Invalid algebraic square {sq!r}; expected a1-h8")
    return values


def _validate_uci_move(value: str) -> str:
    if not _UCI_MOVE_RE.match(value):
        raise ValueError(f"Invalid UCI move {value!r}")
    return value
