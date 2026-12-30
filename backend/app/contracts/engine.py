"""Engine profiles, evaluations and game scores."""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.app.contracts.common import DEFAULT_HASH_MB, MAX_FOCUSED_DEPTH, MoveLabel


class AnalysisProfile(BaseModel):
    """Deterministic Stockfish 19 evaluation profile."""

    model_config = ConfigDict(frozen=True)

    name: str
    multipv: int = Field(default=1, ge=1)
    depth: int | None = Field(default=18, ge=1)
    nodes: int | None = Field(default=None, ge=1)
    time_seconds: float | None = Field(default=None, gt=0.0)
    hash_mb: int = Field(default=DEFAULT_HASH_MB, ge=1)
    threads: int = 1
    show_wdl: bool = True
    eval_file: str | None = None

    @model_validator(mode="after")
    def _validate_determinism_and_limits(self) -> AnalysisProfile:
        if self.threads != 1:
            raise ValueError("Threads must be 1 for deterministic Stockfish evaluations")
        if not self.show_wdl:
            raise ValueError("UCI_ShowWDL must remain enabled")
        if self.depth is None and self.nodes is None and self.time_seconds is None:
            raise ValueError("Either depth, nodes, or time_seconds must be configured")
        return self

    @classmethod
    def fast_pass(
        cls,
        *,
        depth: int | None = 18,
        nodes: int | None = None,
        hash_mb: int = DEFAULT_HASH_MB,
        eval_file: str | None = None,
    ) -> AnalysisProfile:
        """Pass 1 profile: MultiPV=1, full network, depth 18 (or configurable nodes)."""
        return cls(
            name="fast",
            multipv=1,
            depth=depth,
            nodes=nodes,
            hash_mb=hash_mb,
            threads=1,
            show_wdl=True,
            eval_file=eval_file,
        )

    @classmethod
    def focused_pass(
        cls,
        *,
        depth: int = 20,
        multipv: int = 4,
        hash_mb: int = DEFAULT_HASH_MB,
        eval_file: str | None = None,
    ) -> AnalysisProfile:
        """Pass 2 profile: MultiPV=4, full network, depth 20 (up to 24)."""
        if depth > MAX_FOCUSED_DEPTH:
            raise ValueError(f"Focused pass depth cannot exceed {MAX_FOCUSED_DEPTH}")
        return cls(
            name="focused",
            multipv=multipv,
            depth=depth,
            nodes=None,
            hash_mb=hash_mb,
            threads=1,
            show_wdl=True,
            eval_file=eval_file,
        )

    def to_limit(self) -> Any:
        """Convert profile bounds into a python-chess Limit."""
        import chess.engine

        return chess.engine.Limit(
            depth=self.depth,
            nodes=self.nodes,
            time=self.time_seconds,
        )


class EngineLine(BaseModel):
    """Single Principal Variation line normalized to White's POV for storage."""

    model_config = ConfigDict(frozen=True)

    multipv: int = Field(ge=1)
    pv: list[str]
    cp_white: int | None = None
    mate_white: int | None = None
    mate_winner: Literal["white", "black"] | None = None
    wdl_white: tuple[int, int, int] | None = None
    depth: int = Field(ge=0)
    seldepth: int | None = None
    nodes: int | None = None
    nps: int | None = None
    time_ms: float | None = None

    # bool color matches python-chess convention (True=White, False=Black).
    def cp_for(self, color: bool) -> int | None:
        if self.cp_white is None:
            return None
        return self.cp_white if color else -self.cp_white

    def mate_for(self, color: bool) -> int | None:
        if self.mate_white is None:
            return None
        return self.mate_white if color else -self.mate_white

    def is_mate_win_for(self, color: bool) -> bool:
        side: Literal["white", "black"] = "white" if color else "black"
        return self.mate_winner == side

    def wdl_for(self, color: bool) -> tuple[int, int, int] | None:
        if self.wdl_white is None:
            return None
        w, d, l = self.wdl_white
        return (w, d, l) if color else (l, d, w)

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EngineLine:
        return cls.model_validate(data)


class PositionAnalysis(BaseModel):
    """Cached or freshly computed Stockfish 19 analysis for a single FEN."""

    model_config = ConfigDict(frozen=True)

    fen: str
    profile_name: str
    engine_version: str
    engine_sha256: str
    config_hash: str
    depth_reached: int = Field(ge=0)
    lines: list[EngineLine]
    cached: bool = False

    def to_cache_json(self) -> str:
        payload = {
            "profile_name": self.profile_name,
            "engine_version": self.engine_version,
            "depth_reached": self.depth_reached,
            "lines": [line.model_dump() for line in self.lines],
        }
        return json.dumps(payload, separators=(",", ":"), sort_keys=True)

    @classmethod
    def from_cache_json(
        cls,
        *,
        fen: str,
        engine_sha256: str,
        config_hash: str,
        raw_json: str,
    ) -> PositionAnalysis:
        payload = json.loads(raw_json)
        lines = [EngineLine.model_validate(item) for item in payload.get("lines", [])]
        return cls(
            fen=fen,
            profile_name=str(payload.get("profile_name", "cached")),
            engine_version=str(payload.get("engine_version", "Stockfish 19")),
            engine_sha256=engine_sha256,
            config_hash=config_hash,
            depth_reached=int(payload.get("depth_reached", 0)),
            lines=lines,
            cached=True,
        )


class DecisionMetrics(BaseModel):
    """Nullable for unscored moves, legacy games and single-line searches."""

    model_config = ConfigDict(frozen=True)

    expected_points_loss: float | None = Field(default=None, ge=0, le=1)
    engine_entropy_bits: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class MoveClassification(BaseModel):
    """Transparent classification and accuracy breakdown for a single ply."""

    model_config = ConfigDict(frozen=True)

    label: MoveLabel
    symbol: str
    win_pct_before: float
    win_pct_after: float
    win_pct_loss: float
    accuracy_pct: float
    expected_points_loss: float = Field(default=0.0, ge=0, le=1)
    is_best_move: bool
    is_sacrifice: bool = False
    reason: str = ""


class CriticalMomentCandidate(DecisionMetrics):
    """A selected high-impact turning point from a game."""

    model_config = ConfigDict(frozen=True)

    ply: int = Field(ge=1)
    mover: Literal["white", "black"]
    played_uci: str
    played_san: str
    best_uci: str
    best_san: str
    win_pct_before: float
    win_pct_after: float
    win_pct_drop: float
    win_pct_swing: float
    mate_changed: bool
    impact_score: float
    label: MoveLabel
    reason: str


class PlyEvaluation(DecisionMetrics):
    """Complete Layer-1 scoring record for one ply of a game."""

    model_config = ConfigDict(frozen=True)

    ply: int = Field(ge=1)
    mover: Literal["white", "black"]
    fen_before: str
    fen_after: str
    played_uci: str
    played_san: str
    best_uci: str
    best_san: str
    win_pct_before: float
    win_pct_after: float
    win_pct_drop: float
    win_pct_white_before: float
    win_pct_white_after: float
    accuracy_pct: float
    label: MoveLabel
    symbol: str
    is_critical: bool
    depth_reached: int = Field(ge=0)
    eval_before: PositionAnalysis
    eval_after: PositionAnalysis
    reason: str


class GameAnalysisResult(BaseModel):
    """Full two-pass funnel output for a chess game."""

    model_config = ConfigDict(frozen=True)

    plies: list[PlyEvaluation]
    critical_moments: list[CriticalMomentCandidate]
    white_accuracy: float | None = None
    black_accuracy: float | None = None
    engine_version: str
    fast_cache_hits: int = Field(ge=0)
    fast_cache_misses: int = Field(ge=0)
    focused_cache_hits: int = Field(ge=0)
    focused_cache_misses: int = Field(ge=0)


class BrowserLine(BaseModel):
    """One UCI principal variation as the browser engine reported it, side-to-move scored."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    multipv: int = Field(ge=1, le=5)
    depth: int = Field(ge=1, le=99)
    cp: int | None = Field(default=None, ge=-100_000, le=100_000)
    mate: int | None = Field(default=None, ge=-500, le=500)
    wdl: tuple[int, int, int] | None = None
    pv: list[str] = Field(min_length=1, max_length=40)


class BrowserEvaluation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    fen: str = Field(min_length=1, max_length=120)
    lines: list[BrowserLine] = Field(min_length=1, max_length=5)


class BuildDossiersRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evaluations: list[BrowserEvaluation] = Field(min_length=1, max_length=601)
