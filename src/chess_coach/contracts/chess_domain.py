"""Immutable input, position identity and action envelopes. No board reconstruction."""

from hashlib import sha256
from json import dumps
from typing import Literal, Self

from pydantic import Field, NonNegativeInt, PositiveInt, model_validator

from .epistemic import (
    DecisionActionKind,
    Digest,
    DrawClaimReason,
    FrozenContract,
    Identifier,
    Side,
    Source,
    Uci,
)


def identity_digest(*parts: object) -> str:
    """Hash a compact UTF-8 JSON array so field boundaries are unambiguous."""
    return sha256(dumps(parts, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


class GameContext(FrozenContract):
    game_id: Identifier
    source_format: Literal["PGN", "FEN"]
    variant: Literal["standard"]
    starting_fen: Identifier
    headers: dict[str, str]
    white_rating: NonNegativeInt | None
    black_rating: NonNegativeInt | None
    rating_system: str | None
    time_control_raw: str | None
    parsed_time_control: dict[str, int | float | str] | None
    termination_header: str | None
    clocks_ms_by_ply: dict[NonNegativeInt, NonNegativeInt | None]
    untrusted_comments_by_ply: dict[NonNegativeInt, str]
    is_ephemeral: bool
    analysis_cutoff_ply: NonNegativeInt | None


class RuleConfiguration(FrozenContract):
    ruleset: Literal["FIDE_2023"]
    allow_threefold_claim: bool
    allow_fifty_move_claim: bool
    enforce_fivefold_auto: bool
    enforce_75_move_auto: bool
    halfmove_clock_trustworthy: bool
    history_complete: bool


class PositionState(FrozenContract):
    position_id: Digest
    fen_standard: Identifier
    fen_legal_ep: Identifier
    canonical_fide_key: tuple[Identifier, Side, NonNegativeInt, str | None]
    turn: Side
    halfmove_clock: NonNegativeInt
    fullmove_number: PositiveInt
    legal_moves_uci: tuple[Uci, ...]
    is_check: bool
    material_score_sf: int

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        if self.canonical_fide_key[1] != self.turn:
            raise ValueError("canonical turn mismatch")
        if self.position_id != identity_digest(
            self.canonical_fide_key, self.halfmove_clock, self.fullmove_number
        ):
            raise ValueError("position_id does not match key and clocks")
        return self


class PositionHistory(FrozenContract):
    history_id: Digest
    starting_fen: Identifier
    moves_uci: tuple[Uci, ...]
    moves_san: tuple[str, ...]
    canonical_key_counts: dict[str, PositiveInt]
    current_position: PositionState
    current_occurrence_count: PositiveInt
    irreversible_reset_ply: NonNegativeInt
    ply_index: NonNegativeInt
    prior_8_fens: tuple[str, ...] = Field(max_length=8)

    @model_validator(mode="after")
    def validate_history(self) -> Self:
        if self.history_id != identity_digest(self.starting_fen, self.moves_uci):
            raise ValueError("history_id does not match starting FEN and UCI history")
        if not len(self.moves_san) == self.ply_index == len(self.moves_uci):
            raise ValueError("inconsistent ply counts")
        if self.irreversible_reset_ply > self.ply_index:
            raise ValueError("reset after current ply")
        return self


class DecisionAction(FrozenContract):
    action_id: Identifier
    kind: DecisionActionKind
    move_uci: Uci | None
    move_san: str | None
    claim_reason: DrawClaimReason | None

    @model_validator(mode="after")
    def validate_kind(self) -> Self:
        immediate = self.kind == DecisionActionKind.CLAIM_DRAW_NOW
        if immediate != (self.move_uci is None) or (immediate and self.move_san is not None):
            raise ValueError("only an immediate draw claim omits the move")
        if (self.kind == DecisionActionKind.PLAY_MOVE) != (self.claim_reason is None):
            raise ValueError("exactly the two draw claim kinds require a reason")
        return self


class AnalysisBranch(FrozenContract):
    branch_id: Identifier
    root_position_id: Digest
    root_history_id: Digest
    decision_id: Identifier
    root_action: DecisionAction
    continuation_uci: tuple[Uci, ...]
    continuation_san: tuple[str, ...]
    terminal_position_id: Digest
    provenance: Source
    replayed_legally: bool

    @model_validator(mode="after")
    def validate_branch(self) -> Self:
        if len(self.continuation_uci) != len(self.continuation_san):
            raise ValueError("branch move counts differ")
        if self.replayed_legally and self.provenance == Source.UNAVAILABLE:
            raise ValueError("replayed branches require provenance")
        return self


class PlayerProfile(FrozenContract):
    profile_id: Identifier
    profile_hash: Digest
    rating: NonNegativeInt | None
    rating_system: str | None
    is_hypothetical_rating: bool
    preferred_detail_level: Literal[1, 2, 3, 4]
    preferred_style_id: Identifier
    longitudinal_consent: bool
