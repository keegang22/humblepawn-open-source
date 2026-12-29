"""Game imports, replay and analysis progress."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.app.contracts.engine import DecisionMetrics
from backend.app.contracts.common import GamePhase, MoveLabel, Side
from backend.app.contracts.dossier import CoachingExplanation, PositionDossier
from backend.app.contracts.sparring import MatchRevision


class ImportedMove(BaseModel):
    """Single parsed mainline ply from an imported PGN."""

    ply: int = Field(ge=1)
    uci: str
    san: str
    clock_seconds: float | None = None
    eval_cp: int | None = None
    eval_mate: int | None = None


class ImportedGame(BaseModel):
    """Normalized game record ready for database persistence."""

    game_id: str
    source: str
    pgn: str
    white: str
    black: str
    user_color: Literal["white", "black"] | None = None
    result: str
    time_control: str | None = None
    opening_eco: str | None = None
    opening_name: str | None = None
    created_at: str
    moves: list[ImportedMove] = Field(default_factory=list)

    def to_db_dict(self) -> dict[str, Any]:
        """Return fields matching the SQLite games table schema."""
        return self.model_dump(exclude={"moves"})


class GameListItem(BaseModel):
    """Summary row for a locally stored game."""

    model_config = ConfigDict(frozen=True)

    game_id: str
    source: str
    white: str
    black: str
    user_color: Side | None = None
    result: str
    time_control: str | None = None
    opening_eco: str | None = None
    opening_name: str | None = None
    created_at: str
    is_analyzed: bool
    analyzed_at: str | None = None
    white_accuracy: float | None = None
    black_accuracy: float | None = None
    critical_moments_count: int = Field(default=0, ge=0)


class GamesListResponse(BaseModel):
    """List of local games ordered newest first."""

    model_config = ConfigDict(frozen=True)

    games: list[GameListItem]


class RemoteGamePreview(BaseModel):
    """Normalized game fetched from Chess.com or Lichess prior to local import."""

    model_config = ConfigDict(frozen=True)

    game_id: str
    source: Literal["chesscom", "lichess"]
    pgn: str
    white: str
    black: str
    user_color: Side | None = None
    result: str
    time_control: str | None = None
    opening_eco: str | None = None
    opening_name: str | None = None
    total_plies: int = Field(ge=0)
    created_at: str


class RemoteGamesResponse(BaseModel):
    """Remote games fetched from Chess.com or Lichess."""

    model_config = ConfigDict(frozen=True)

    source: Literal["chesscom", "lichess"]
    username: str
    games: list[RemoteGamePreview]


class GameImportRequest(BaseModel):
    """Request to import a PGN or remote game payload with optional user_color override."""

    model_config = ConfigDict(extra="forbid")

    pgn: str = Field(min_length=1)
    match: MatchRevision | None = None
    source: Literal["pgn", "chesscom", "lichess"] = "pgn"
    user_color: Side | None = None
    username: str | None = None
    game_id: str | None = None
    time_control: str | None = None
    opening_eco: str | None = None
    opening_name: str | None = None
    is_ephemeral: bool = False
    created_at: datetime | None = None


class GameImportResponse(BaseModel):
    """Result of importing and deduplicating a game in SQLite (or ephemeral session)."""

    model_config = ConfigDict(frozen=True)

    game_id: str
    already_existed: bool
    white: str
    black: str
    user_color: Side | None = None
    result: str
    opening_eco: str | None = None
    opening_name: str | None = None
    total_plies: int = Field(ge=0)
    is_ephemeral: bool = False


class PlySummary(DecisionMetrics):
    """Per-ply metadata and evaluation summary for board replay and eval graph."""

    model_config = ConfigDict(frozen=True)

    ply: int = Field(ge=1)
    mover: Side
    played_uci: str
    played_san: str
    best_uci: str | None = None
    best_san: str | None = None
    fen_before: str
    fen_after: str
    win_pct_white_before: float | None = None
    win_pct_white_after: float | None = None
    win_pct_before: float | None = None
    win_pct_after: float | None = None
    win_pct_drop: float | None = None
    accuracy_pct: float | None = None
    label: MoveLabel | None = None
    symbol: str = ""
    game_phase: GamePhase | None = None
    is_critical: bool = False
    clock_seconds: float | None = None


class CriticalMomentRecord(BaseModel):
    """Persisted critical moment with optional Layer 3 dossier and verified explanation."""

    model_config = ConfigDict(frozen=True)

    game_id: str
    ply: int = Field(ge=1)
    fen_before: str
    fen_after: str
    played_uci: str
    played_san: str
    best_uci: str
    best_san: str
    win_pct_before: float
    win_pct_after: float
    win_pct_drop: float
    label: MoveLabel
    game_phase: GamePhase
    clock_seconds: float | None = None
    dossier: PositionDossier | None = None
    coaching: CoachingExplanation | None = None
    explanation_outcome: str | None = None
    explanation_reason: str | None = None
    explanation_model: str | None = None


class GameDetailResponse(BaseModel):
    """Complete game record including PGN, Win% series, accuracy, and critical moments."""

    model_config = ConfigDict(frozen=True)

    game_id: str
    source: str
    pgn: str
    white: str
    black: str
    user_color: Side | None = None
    result: str
    time_control: str | None = None
    opening_eco: str | None = None
    opening_name: str | None = None
    created_at: str
    is_analyzed: bool
    analyzed_at: str | None = None
    engine_version: str | None = None
    white_accuracy: float | None = None
    black_accuracy: float | None = None
    win_pct_series: list[float] = Field(default_factory=list)
    plies: list[PlySummary] = Field(default_factory=list)
    critical_moments: list[CriticalMomentRecord] = Field(default_factory=list)
    is_ephemeral: bool = False


class AnalyzeProgressEvent(BaseModel):
    """SSE progress event emitted during fast or focused Stockfish passes."""

    model_config = ConfigDict(frozen=True)

    event: Literal["fast_pass_progress", "focused_pass_progress"]
    game_id: str
    completed: int = Field(ge=0)
    total: int = Field(ge=0)
    percent: float = Field(ge=0.0, le=100.0)


class AnalyzeCompleteEvent(BaseModel):
    """Final SSE event emitted once analysis, dossiers, and drills are persisted."""

    model_config = ConfigDict(frozen=True)

    event: Literal["complete"] = "complete"
    game_id: str
    white_accuracy: float | None = None
    black_accuracy: float | None = None
    critical_moments_count: int = Field(ge=0)
    drills_enqueued: int = Field(ge=0)
    engine_version: str


JobStatusLiteral = Literal["queued", "running", "complete", "error"]


class AnalyzeGameRequest(BaseModel):
    """Request payload for starting an asynchronous game analysis job."""

    model_config = ConfigDict(extra="forbid")

    game_id: str = Field(min_length=1, max_length=128)


class AnalyzeJobStartResponse(BaseModel):
    """Response returned by POST /api/analyze/game with SSE stream and JSON status URLs."""

    model_config = ConfigDict(frozen=True)

    job_id: str
    game_id: str
    status: JobStatusLiteral
    stream_url: str
    status_url: str


class AnalyzeJobStatusResponse(BaseModel):
    """Standard JSON polling payload returned by GET /api/jobs/{job_id}/status."""

    model_config = ConfigDict(frozen=True)

    job_id: str
    game_id: str
    status: JobStatusLiteral
    event: Literal[
        "queued",
        "fast_pass_progress",
        "focused_pass_progress",
        "complete",
        "error",
    ]
    completed: int = Field(ge=0)
    total: int = Field(ge=0)
    percent: float = Field(ge=0.0, le=100.0)
    result: AnalyzeCompleteEvent | None = None
    detail: str | None = None
