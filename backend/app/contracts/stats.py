"""Stats filters, batch jobs, cost estimates and analytics."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.app.contracts.common import GamePhase, Side

PlatformScope = Literal["chesscom", "lichess", "combined"]
TimeControlCategory = Literal["rapid", "blitz", "bullet", "classical"]
RangeMode = Literal["all", "last_n", "first_n", "custom"]
RangeAnchor = Literal["most_recent", "first_played"]
AnalysisMode = Literal["local", "ai"]


class RangeSpec(BaseModel):
    """Modular 1-based inclusive game range specification."""

    model_config = ConfigDict(extra="forbid")

    mode: RangeMode = "last_n"
    anchor: RangeAnchor = "most_recent"
    start: int = Field(default=1, ge=1)
    end: int = Field(default=20, ge=1)
    from_date: date | None = None
    to_date: date | None = None

    def includes(self, created_at: str) -> bool:
        """Active UTC day bounds are inclusive. Unknown dates cannot match a date filter."""
        if self.from_date is None and self.to_date is None:
            return True
        try:
            day = date.fromisoformat(created_at[:10])
        except ValueError:
            return False
        return ((self.from_date is None or day >= self.from_date)
                and (self.to_date is None or day <= self.to_date))

    @model_validator(mode="after")
    def _validate_bounds(self) -> RangeSpec:
        if self.from_date and self.to_date and self.to_date < self.from_date:
            raise ValueError("End date must be on or after start date")
        if self.end < self.start:
            raise ValueError("Range end must be >= start")
        return self


class BatchImportRequest(BaseModel):
    """Request payload for batch archive import, filtering, and local/AI analysis."""

    model_config = ConfigDict(extra="forbid")

    source: Literal["chesscom", "lichess"] | None = None
    username: str | None = None
    limit: int = Field(default=20, ge=1, le=500)
    platform_scope: PlatformScope | None = None
    chesscom_username: str | None = None
    lichess_username: str | None = None
    time_controls: list[TimeControlCategory] = Field(
        default_factory=lambda: ["rapid", "blitz", "bullet", "classical"]
    )
    range_spec: RangeSpec | None = None
    analysis_mode: AnalysisMode = "local"
    provider: Literal["gemini", "openai"] | None = None
    model_id: str | None = None
    saved_only: bool = Field(default=False, description="Read saved games instead of the public archives")


class ArchiveSelection(BaseModel):
    """The count is shared across the selected accounts.

    "both" fetches and analyzes together. It remains so earlier paused jobs can resume.
    """

    model_config = ConfigDict(extra="forbid")
    task: Literal["both", "import", "analyze"] = "both"
    platform_scope: PlatformScope = "combined"
    chesscom_username: str | None = Field(None, pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    lichess_username: str | None = Field(None, pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    count: int | None = Field(..., strict=True, ge=1, le=9007199254740991)
    time_controls: list[TimeControlCategory] = Field(min_length=1)
    from_date: date | None = None
    to_date: date | None = None

    @model_validator(mode="after")
    def validate_selection(self):
        if self.task != "analyze" and not (self.chesscom_username or self.lichess_username):
            raise ValueError("Select a public account")
        if self.task == "import" and self.count is not None:
            raise ValueError("Imports always cover the whole archive")
        if self.from_date and self.to_date and self.from_date > self.to_date:
            raise ValueError("Invalid date range")
        return self

    @property
    def bulk(self) -> bool:
        return self.count is None or self.count > 200


class SavedGameCounts(BaseModel):
    """Saved public games matching the current filters."""

    model_config = ConfigDict(frozen=True)

    matching: int = Field(ge=0)
    unanalyzed: int = Field(ge=0)


class LichessClock(BaseModel):
    model_config = ConfigDict(frozen=True)

    initial: int = Field(ge=0)
    increment: int = Field(ge=0)


class LichessOpening(BaseModel):
    model_config = ConfigDict(frozen=True)

    eco: str | None = Field(None, max_length=8)
    name: str | None = Field(None, max_length=200)


class LichessGame(BaseModel):
    """The fields used from one row of the public Lichess export. Others are ignored."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(pattern=r"^[a-zA-Z0-9]{8}$")
    variant: str = Field(max_length=32)
    speed: str = Field(max_length=32)
    createdAt: int = Field(ge=1262304000000, le=253402300799000)
    pgn: str = Field(min_length=1, max_length=256 * 1024)
    clock: LichessClock | None = None
    daysPerTurn: int | None = Field(None, ge=1, le=365)
    opening: LichessOpening | None = None


class LichessImportRequest(BaseModel):
    """One batch the visitor's browser downloaded from Lichess."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    username: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    games: list[LichessGame] = Field(min_length=1, max_length=50)


class ImportCounts(BaseModel):
    model_config = ConfigDict(frozen=True)

    imported: int = Field(ge=0)
    skipped: int = Field(ge=0)
    failed: int = Field(ge=0)
    game_ids: dict[str, str] = Field(description="Saved game ID for each Lichess ID now in the library")


class StatsEstimateRequest(BaseModel):
    """Request payload for empirical pre-call cost range estimation."""

    model_config = ConfigDict(extra="forbid")

    platform_scope: PlatformScope = "chesscom"
    chesscom_username: str | None = None
    lichess_username: str | None = None
    time_controls: list[TimeControlCategory] = Field(
        default_factory=lambda: ["rapid", "blitz", "bullet", "classical"]
    )
    range_spec: RangeSpec = Field(default_factory=RangeSpec)
    analysis_mode: AnalysisMode = "local"
    provider: Literal["gemini", "openai"] | None = None
    model_id: str | None = None
    refresh_remote: bool = True
    known_game_count: int | None = Field(default=None, ge=0)


class StatsEstimateResponse(BaseModel):
    """Empirical pre-call cost range estimate for the current Stats selection."""

    model_config = ConfigDict(frozen=True)

    matching_games: int = Field(ge=0)
    total_available_games: int = Field(ge=0)
    analysis_mode: AnalysisMode
    provider: Literal["gemini", "openai"] | None = None
    model_id: str | None = None
    expected_moments_per_game: float = Field(ge=0)
    input_tokens_per_moment: int = Field(ge=0)
    ema_output_tokens: float = Field(ge=0.0)
    min_output_tokens_per_moment: int = Field(ge=0)
    max_output_tokens_per_moment: int = Field(ge=0)
    min_cost_usd: float = Field(ge=0.0)
    max_cost_usd: float = Field(ge=0.0)
    display_text: str
    tooltip: str


class BatchImportProgressEvent(BaseModel):
    """SSE progress event emitted during batch archive import and local analysis."""

    model_config = ConfigDict(frozen=True)

    event: Literal["batch_progress"] = "batch_progress"
    stage: Literal["fetching", "analyzing", "skipped"]
    completed: int = Field(ge=0)
    total: int = Field(ge=0)
    percent: float = Field(ge=0.0, le=100.0)
    current_game_id: str | None = None
    current_game_label: str | None = None
    imported_count: int = Field(default=0, ge=0)
    analyzed_count: int = Field(default=0, ge=0)
    skipped_count: int = Field(default=0, ge=0)


class BatchImportCompleteEvent(BaseModel):
    """Final SSE event emitted once batch archive import and local tagging finish."""

    model_config = ConfigDict(frozen=True)

    event: Literal["complete"] = "complete"
    source: Literal["chesscom", "lichess", "combined"]
    username: str
    fetched_count: int = Field(ge=0)
    imported_count: int = Field(ge=0)
    analyzed_count: int = Field(ge=0)
    skipped_count: int = Field(ge=0)
    drills_enqueued: int = Field(ge=0)


class LeakBucketStat(BaseModel):
    """Aggregated Win% loss bucket for analytics breakdowns."""

    model_config = ConfigDict(frozen=True)

    key: str
    total_win_pct_lost: float = Field(ge=0.0)
    occurrences: int = Field(ge=0)
    avg_win_pct_lost: float = Field(ge=0.0)


class OpeningLeakStat(BaseModel):
    """Aggregated Win% loss for a specific opening line and side."""

    model_config = ConfigDict(frozen=True)

    eco: str | None = None
    opening_name: str
    side: Side
    total_win_pct_lost: float = Field(ge=0.0)
    occurrences: int = Field(ge=0)
    avg_win_pct_lost: float = Field(ge=0.0)


class LeakRollingComparison(BaseModel):
    """Rolling comparison of last 20 analyzed games vs earlier games for a top leak."""

    model_config = ConfigDict(frozen=True)

    leak_key: str
    game_phase: GamePhase
    motif: str
    total_win_pct_lost: float = Field(ge=0.0)
    total_occurrences: int = Field(ge=0)
    recent_games_count: int = Field(ge=0)
    recent_win_pct_lost: float = Field(ge=0.0)
    recent_avg_per_game: float = Field(ge=0.0)
    recent_occurrences: int = Field(ge=0)
    earlier_games_count: int = Field(ge=0)
    earlier_win_pct_lost: float = Field(ge=0.0)
    earlier_avg_per_game: float = Field(ge=0.0)
    earlier_occurrences: int = Field(ge=0)
    delta_per_game: float
    trend: Literal["improving", "worsening", "stable", "insufficient_history"]


class LeakPosterior(BaseModel):
    """Probability of a recorded category error per game reaching this phase."""

    model_config = ConfigDict(frozen=True)

    leak_key: str
    game_phase: GamePhase
    motif: str
    error_games: int = Field(ge=0)
    success_games: int = Field(ge=0)
    posterior_error_rate: float = Field(ge=0, le=1)
    lower_bound_95: float = Field(ge=0, le=1)


class AccuracyPoint(BaseModel):
    """One observation and the filtered estimate in chronological order."""

    model_config = ConfigDict(frozen=True)

    game_id: str
    created_at: str
    raw_accuracy: float = Field(ge=0, le=100)
    estimate: float = Field(ge=0, le=100)
    variance: float | None = Field(default=None, ge=0)


class ModelUsage(BaseModel):
    """Recorded requests, including retries. Cached and reasoning counts are subsets."""

    model_config = ConfigDict(frozen=True)

    provider: Literal["gemini", "openai"]
    model_id: str
    funding: Literal["server", "byok"]
    calls: int = Field(gt=0)
    input_tokens: int = Field(ge=0)
    cached_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    reasoning_tokens: int | None = Field(default=None, ge=0)
    cost_usd: float = Field(ge=0)


class LeaksAnalyticsResponse(BaseModel):
    """Cross-game rating leak analytics and rolling trend summary."""

    model_config = ConfigDict(frozen=True)

    total_games_analyzed: int = Field(ge=0)
    overall_avg_accuracy: float | None = None
    model_usage: list[ModelUsage] = Field(default_factory=list)
    accuracy_history: list[AccuracyPoint] = Field(default_factory=list)
    process_variance: float | None = Field(default=None, ge=0)
    measurement_variance: float | None = Field(default=None, ge=0)
    leak_posteriors: list[LeakPosterior] = Field(default_factory=list)
    total_critical_moments: int = Field(ge=0)
    total_win_pct_lost: float = Field(ge=0.0)
    by_game_phase: list[LeakBucketStat] = Field(default_factory=list)
    by_opening: list[LeakBucketStat] = Field(default_factory=list)
    opening_leaks: list[OpeningLeakStat] = Field(default_factory=list)
    by_motif: list[LeakBucketStat] = Field(default_factory=list)
    by_positional_weakness: list[LeakBucketStat] = Field(default_factory=list)
    by_clock_bucket: list[LeakBucketStat] = Field(default_factory=list)
    top_leaks_rolling: list[LeakRollingComparison] = Field(default_factory=list)
