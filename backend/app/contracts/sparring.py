"""Bot registry, live games and Spot64 hints."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.app.contracts.coaching import UsageCostBreakdown

from backend.app.contracts.common import MoveLabel, Side
from backend.app.contracts.dossier import BoardArrow
from backend.app.contracts.engine import BrowserEvaluation

SparringEngineChoice = Literal["stockfish_local"]
SparringMoveSource = Literal[
    "opening_book_weakness",
    "stockfish_local",
    "stockfish_fallback",
]


class CoachEngineConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    engine_type: Literal["stockfish"]
    default_elo: int = Field(ge=600, le=2400)


class CoachRegistryEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    tagline: str = Field(min_length=1)
    avatar_url: str = Field(min_length=1)
    category: Literal["bot", "ai_coach"]
    is_ai_persona: bool
    engine_config: CoachEngineConfig
    personality_prompt: str | None
    proactive_triggers: list[str]
    status: Literal["active", "coming_soon"]
    min_context_tokens: int | None = Field(default=None, ge=0)


class Spot64FrameSelection(BaseModel):
    """Strict zero-prose JSON contract returned by GEMINI_FAST_MODEL for Spot64 hints."""

    model_config = ConfigDict(extra="forbid")

    frame_ids: list[int] = Field(min_length=1, max_length=2)


class Spot64Frame(BaseModel):
    """Pre-verified Layer 3 factual sentence eligible for zero-prose Spot64 selection."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    frame_id: int = Field(ge=0, le=11)
    category: str = Field(min_length=1)
    text: str = Field(min_length=1)
    board_state: Literal["before", "after"] = "after"


class Spot64Hint(BaseModel):
    """Zero-prose live take-back coach payload built strictly from verified Layer 3 facts."""

    model_config = ConfigDict(frozen=True)

    selected_frame_ids: list[int] = Field(default_factory=list)
    selected_frames: list[Spot64Frame] = Field(default_factory=list)
    candidate_frames_count: int = Field(ge=0, le=12)
    selection_source: Literal["gemini", "deterministic_fallback"]
    fallback_reason: str | None = None
    model_name: str
    played_san: str = Field(min_length=1)
    best_move_uci: str
    best_move_san: str = Field(min_length=1)
    win_pct_before: float = Field(ge=0.0, le=100.0)
    win_pct_after: float = Field(ge=0.0, le=100.0)
    win_pct_drop: float = Field(ge=0.0, le=100.0)
    refutation_san: str | None = None
    arrows: list[BoardArrow] = Field(default_factory=list)


class SparringStartRequest(BaseModel):
    """Request to start a new live sparring session."""

    model_config = ConfigDict(extra="forbid")

    save_match: bool = False
    user_color: Side = "white"
    bot_elo: int = Field(default=1500, ge=400, le=3000)
    target_weakest_openings: bool = False
    live_take_back_coach: bool = True
    coach_id: str | None = None
    zero_personality: bool = False
    token_cap: int | None = Field(default=None, ge=0, le=1_000_000)
    speak_to_me: bool = False
    context_window_tokens: int | None = Field(default=None, ge=0, le=32_000)
    engine_choice: SparringEngineChoice | None = None
    defer_bot_move: bool = False
    bot_move_uci: str | None = None
    bot_move_source: SparringEngineChoice | None = None


class SparringStartResponse(BaseModel):
    """Initial board state and optional bot opening move for a live sparring session."""

    model_config = ConfigDict(frozen=True)

    session_id: str
    user_color: Side
    bot_elo: int
    target_weakest_openings: bool
    live_take_back_coach: bool
    fen: str
    turn: Side
    moves_uci: list[str] = Field(default_factory=list)
    moves_san: list[str] = Field(default_factory=list)
    pgn: str
    awaiting_client_reply: bool = False
    bot_move_uci: str | None = None
    bot_move_san: str | None = None
    bot_move_source: SparringMoveSource | None = None
    targeted_opening_name: str | None = None
    targeted_opening_eco: str | None = None
    opening_name: str | None = None
    opening_eco: str | None = None
    is_book_position: bool = True
    game_over: bool = False
    result: str = "*"
    termination: str | None = None


class MatchRevision(BaseModel):
    """Identify the last accepted turn. A stale tab cannot replace a newer position."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    session_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    revision: int = Field(ge=0)


class SparringMoveRequest(BaseModel):
    """User move submitted during live sparring with optional take-back override."""

    model_config = ConfigDict(extra="forbid")

    match: MatchRevision | None = None
    fen: str = Field(min_length=1)
    move_uci: str = Field(min_length=1)
    user_color: Side = "white"
    bot_elo: int = Field(default=1500, ge=400, le=3000)
    target_weakest_openings: bool = False
    live_take_back_coach: bool = True
    coach_id: str | None = None
    zero_personality: bool = False
    token_cap: int | None = Field(default=None, ge=0, le=1_000_000)
    speak_to_me: bool = False
    context_window_tokens: int | None = Field(default=None, ge=0, le=32_000)
    allow_blunder: bool = False
    moves_uci: list[str] = Field(default_factory=list)
    engine_choice: SparringEngineChoice | None = None
    defer_bot_move: bool = False
    bot_move_uci: str | None = None
    bot_move_source: SparringEngineChoice | None = None


class SparringTurnRequest(SparringMoveRequest):
    """A turn scored by the browser engine (ENGINE_EXECUTION_MODE=client_wasm)."""

    evaluations: list[BrowserEvaluation] = Field(default_factory=list, max_length=2)


class SparringMoveResponse(BaseModel):
    """Outcome of a user sparring move: either a take-back pause or the bot's reply."""

    model_config = ConfigDict(frozen=True)

    fen_before: str
    fen_after_user: str
    fen: str
    turn: Side
    user_move_uci: str
    user_move_san: str
    take_back_triggered: bool = False
    take_back_hint: Spot64Hint | None = None
    awaiting_client_reply: bool = False
    user_win_pct_drop: float | None = None
    user_move_label: MoveLabel | None = None
    bot_move_uci: str | None = None
    bot_move_san: str | None = None
    bot_move_source: SparringMoveSource | None = None
    targeted_opening_name: str | None = None
    targeted_opening_eco: str | None = None
    moves_uci: list[str] = Field(default_factory=list)
    moves_san: list[str] = Field(default_factory=list)
    pgn: str
    opening_name: str | None = None
    opening_eco: str | None = None
    is_book_position: bool = False
    game_over: bool = False
    result: str = "*"
    termination: str | None = None


class SavedMatch(MatchRevision):
    """A private Play AI position, separate from the analyzed game library."""

    settings: SparringStartRequest
    position: SparringStartResponse | SparringMoveResponse

    @property
    def can_undo(self) -> bool:
        return len(self.position.moves_uci) > int(self.settings.user_color == "black")


class MatchSettingsUpdate(MatchRevision):
    """Coach options that can change during a match."""

    zero_personality: bool
    speak_to_me: bool
    token_cap: int = Field(ge=0, le=1_000_000)
    context_window_tokens: int | None = Field(default=None, ge=0, le=32_000)


class CoachChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    role: Literal["coach", "player"]
    text: str
    kind: str
    ply: int = Field(ge=0)


class CoachChatState(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    messages: list[CoachChatMessage]
    tokens_used_game: int = Field(ge=0)
    tokens_cap_game: int = Field(ge=0)
    min_context_tokens: int = Field(ge=0)
    context_window_tokens: int = Field(ge=0)


class CoachChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=600)


class CoachChatReply(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["ok", "cap_reached", "withheld", "empty", "no_trigger"]
    reply_text: str
    tokens_used_turn: int = Field(ge=0)
    tokens_used_game: int = Field(ge=0)
    tokens_cap_game: int = Field(ge=0)
    ai_generated: bool
    trigger: str | None = None
    usage: UsageCostBreakdown | None = None


class CoachVoiceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    coach_id: str = Field(min_length=1)


class CoachVoiceResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    styled_text: str
    applied: bool
    reason: str
    tokens_used: int = Field(ge=0)
    cost_usd: float = Field(ge=0.0)
    ai_generated: bool
    usage: UsageCostBreakdown | None = None
