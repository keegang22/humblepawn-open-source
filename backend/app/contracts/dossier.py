"""Board facts, position dossiers and verified coaching outputs."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.app.contracts.common import (
    ClockBucket,
    GamePhase,
    MAX_LINE_PLIES,
    MoveLabel,
    Side,
    TacticalMotifName,
    _SQUARE_RE,
    _validate_square_list,
    _validate_uci_move,
)


class TacticalMotif(BaseModel):
    """Verified clean-room tactical motif extracted deterministically from python-chess."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: TacticalMotifName
    side: Side
    squares: list[str] = Field(default_factory=list)
    target_pieces: list[str] = Field(default_factory=list)
    description_fact: str = Field(min_length=1)
    severity: int = Field(ge=1, le=10)

    @field_validator("squares")
    @classmethod
    def _check_squares(cls, value: list[str]) -> list[str]:
        return _validate_square_list(value)


class PositionalFactor(BaseModel):
    """Directional positional feature shift filtered against Stockfish's Win% swing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    side: Side
    before_val: float = Field(allow_inf_nan=False)
    after_val: float = Field(allow_inf_nan=False)
    delta: float = Field(allow_inf_nan=False)
    favors_mover: bool
    description_fact: str = Field(min_length=1)


class CandidateLine(BaseModel):
    """Single MultiPV engine line formatted in SAN and capped at MAX_LINE_PLIES."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rank: int = Field(ge=1)
    first_move_uci: str
    first_move_san: str = Field(min_length=1)
    pv_san: list[str] = Field(default_factory=list, max_length=MAX_LINE_PLIES)
    win_pct: float = Field(ge=0.0, le=100.0, allow_inf_nan=False)
    mate_in: int | None = None
    material_delta_cp: int
    start_board: Literal["before", "after"] = "before"

    @field_validator("first_move_uci")
    @classmethod
    def _check_first_move_uci(cls, value: str) -> str:
        return _validate_uci_move(value)


class SquareTension(BaseModel):
    """Explicit legal attackers vs legal defenders on a single contested square."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    square: str
    occupant: str = Field(min_length=1)
    owner: Side
    attackers: list[str] = Field(default_factory=list)
    defenders: list[str] = Field(default_factory=list)
    pinned_non_recapturers: list[str] = Field(default_factory=list)
    see_cp: int
    is_hanging: bool

    @field_validator("square")
    @classmethod
    def _check_square(cls, value: str) -> str:
        if not _SQUARE_RE.match(value):
            raise ValueError(f"Invalid algebraic square {value!r}; expected a1-h8")
        return value


class PositionalDeltaReport(BaseModel):
    """Filtered positional delta analysis with Sign-Agreement tracking."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    win_delta: float = Field(allow_inf_nan=False)
    sign_filter_applied: bool
    factors: list[PositionalFactor] = Field(default_factory=list)
    suppressed_factors: list[PositionalFactor] = Field(default_factory=list)
    suppressed_factors_count: int = Field(default=0, ge=0)
    piece_tension: list[SquareTension] = Field(default_factory=list)
    pawn_structure_facts: list[str] = Field(default_factory=list)
    file_control_facts: list[str] = Field(default_factory=list)
    outpost_facts: list[str] = Field(default_factory=list)
    king_safety_facts: list[str] = Field(default_factory=list)


class PositionDossier(BaseModel):
    """Grounded symbolic dossier handed to the coach LLM and Tier 3 deterministic verifier."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fen_before: str = Field(min_length=1)
    fen_after: str = Field(min_length=1)
    mover: Side
    ply: int = Field(ge=1)
    played_uci: str
    played_san: str = Field(min_length=1)
    best_uci: str
    best_san: str = Field(min_length=1)
    win_pct_before: float = Field(ge=0.0, le=100.0, allow_inf_nan=False)
    win_pct_after: float = Field(ge=0.0, le=100.0, allow_inf_nan=False)
    win_pct_drop: float = Field(ge=0.0, le=100.0, allow_inf_nan=False)
    label: MoveLabel
    game_phase: GamePhase
    is_book_position: bool = False
    opening_eco: str | None = None
    opening_name: str | None = None
    clock_seconds: float | None = Field(default=None, ge=0.0, allow_inf_nan=False)
    clock_bucket: ClockBucket = "unknown"
    user_elo: int | None = Field(default=None, ge=100, le=3500)

    # Explicit piece inventories for both board states (e.g. {"white": ["Ke1", ...], "black": [...]})
    board_before_inventory: dict[str, list[str]] = Field(default_factory=dict)
    board_after_inventory: dict[str, list[str]] = Field(default_factory=dict)
    board_before_summary: str = ""
    board_after_summary: str = ""

    # Explicit legal attackers vs defenders on contested/hanging squares
    contested_squares: list[SquareTension] = Field(default_factory=list)

    # Symbolic tactical & positional facts
    tactical_motifs: list[TacticalMotif] = Field(default_factory=list)
    positional_factors: list[PositionalFactor] = Field(default_factory=list)
    suppressed_positional_factors: list[PositionalFactor] = Field(default_factory=list)
    suppressed_factors_count: int = Field(default=0, ge=0)
    top_concepts: list[str] = Field(default_factory=list, max_length=3)
    negative_spatial_facts: list[str] = Field(default_factory=list)

    # SAN MultiPV candidate lines from board_before and refutation lines from board_after
    candidate_lines: list[CandidateLine] = Field(default_factory=list)
    refutation_lines: list[CandidateLine] = Field(default_factory=list)

    # Optional Layer 2 (Maia-3) calibration fields
    maia_best_move_uci: str | None = None
    maia_best_move_san: str | None = None
    practical_trap_score: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    human_best_move_uci: str | None = None
    human_best_move_san: str | None = None
    human_best_move_prob: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    best_move_human_prob: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)

    # Optional Layer 4 longitudinal pattern memory
    recurring_leaks: list[str] = Field(default_factory=list, max_length=3)

    @field_validator("played_uci", "best_uci")
    @classmethod
    def _check_required_uci(cls, value: str) -> str:
        return _validate_uci_move(value)

    @field_validator("maia_best_move_uci", "human_best_move_uci")
    @classmethod
    def _check_optional_uci(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_uci_move(value)


class CitedVariation(BaseModel):
    """Engine-verified SAN variation cited in a coaching explanation."""

    model_config = ConfigDict(frozen=True)

    board_state: Literal["before", "after"]
    moves_san: list[str]
    purpose: Literal["punishment", "better_plan", "other"]


class ReferencedPiece(BaseModel):
    """Piece occupancy reference bound explicitly to board_before or board_after."""

    model_config = ConfigDict(frozen=True)

    board_state: Literal["before", "after"]
    square: str
    piece: Literal["P", "N", "B", "R", "Q", "K"]
    color: Literal["white", "black"]


class BoardArrow(BaseModel):
    """Semantic board overlay arrow tied to a specific board state."""

    model_config = ConfigDict(frozen=True)

    from_sq: str
    to_sq: str
    color: Literal["red", "blue", "green"]
    board_state: Literal["before", "after"]


class CoachingLLMOutput(BaseModel):
    """Structured JSON contract requested from Gemini before metadata attachment."""

    model_config = ConfigDict(frozen=True)

    intent_read: str
    concrete_punishment: str
    better_plan: str
    checklist_question: str
    cited_variations: list[CitedVariation]
    referenced_pieces: list[ReferencedPiece]
    arrows: list[BoardArrow]


class CoachingExplanation(BaseModel):
    """Verified 4-part contrastive coaching card ready for persistence and UI rendering."""

    model_config = ConfigDict(frozen=True)

    intent_read: str
    concrete_punishment: str
    better_plan: str
    checklist_question: str
    cited_variations: list[CitedVariation]
    referenced_pieces: list[ReferencedPiece]
    arrows: list[BoardArrow]
    explanation_outcome: Literal["llm_verified", "llm_retry_verified", "template_fallback"]
    explanation_reason: str
    explanation_model: str


class ClientMaiaCalibrationPayload(BaseModel):
    """Client-computed on-device Maia-3 probabilities supplied for AI coaching context only."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tier_id: Literal["maia3-5m", "maia3-23m", "maia3-79m"]
    maia_best_move_uci: str | None = None
    human_best_move_uci: str | None = None
    human_best_move_prob: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    best_move_human_prob: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    practical_trap_score: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)

    @field_validator("maia_best_move_uci", "human_best_move_uci")
    @classmethod
    def _check_optional_uci(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_uci_move(value)


class VerificationResult(BaseModel):
    """Outcome of Tier 3 deterministic board verification."""

    model_config = ConfigDict(frozen=True)

    passed: bool
    errors: list[str] = Field(default_factory=list)
