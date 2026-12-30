"""Search and evaluation interchange contracts."""

from typing import Annotated, Literal, Self

from pydantic import (
    Field,
    NonNegativeInt,
    PositiveInt,
    model_validator,
)

from .chess_domain import DecisionAction
from .epistemic import (
    Digest,
    EvalType,
    EvidenceTag,
    FrozenContract,
    Identifier,
    Perspective,
    Probability,
    Source,
    StabilityClass,
    Uci,
)

Bound = Literal["EXACT", "LOWERBOUND", "UPPERBOUND"]
Permille = Annotated[int, Field(strict=True, ge=0, le=1000)]


class EngineConfiguration(FrozenContract):
    engine_name: Literal["Stockfish"]
    engine_version: Identifier
    git_commit: Identifier
    binary_sha256: Digest
    nnue_name: Identifier
    threads: Literal[1] = 1
    hash_mb: PositiveInt
    uci_show_wdl: Literal[True] = True
    syzygy_path: str | None
    syzygy_max_pieces: NonNegativeInt
    isolated_hash_reset: Literal[True] = True


class SearchEvent(FrozenContract):
    event_id: Identifier
    search_id: Identifier
    multipv_index: PositiveInt
    depth: NonNegativeInt
    seldepth: NonNegativeInt | None
    nodes: NonNegativeInt
    time_ms: NonNegativeInt
    raw_score_type: Literal["cp", "mate"]
    raw_score_value: int
    bound: Bound
    raw_wdl: tuple[Permille, Permille, Permille] | None
    pv_uci: tuple[Uci, ...]
    is_coherent_complete_iteration: bool

    @model_validator(mode="after")
    def validate_raw_wdl(self) -> Self:
        if self.raw_wdl is not None and sum(self.raw_wdl) != 1000:
            raise ValueError("raw WDL must total 1000")
        return self


class WDLDistribution(FrozenContract):
    win_permille: Permille
    draw_permille: Permille
    loss_permille: Permille
    perspective: Perspective
    source: Source

    @model_validator(mode="after")
    def validate_distribution(self) -> Self:
        if self.win_permille + self.draw_permille + self.loss_permille != 1000:
            raise ValueError("WDL must total 1000")
        if self.source == Source.UNAVAILABLE:
            raise ValueError("missing WDL must be represented by null")
        return self


class EvaluationScore(FrozenContract):
    eval_type: EvalType
    perspective: Perspective
    cp: int | None
    mate_in_moves: NonNegativeInt | None
    mate_delivering: Annotated[bool, Field(strict=True)] | None
    wdl: WDLDistribution | None
    expected_score: Probability | None
    tb_wdl: Literal[-2, -1, 0, 1, 2] | None
    tb_dtz: int | None
    tb_rounding_ambiguous: bool = False
    bound_type: Bound | None
    evidence_tag: EvidenceTag

    @model_validator(mode="after")
    def validate_score(self) -> Self:
        mate = self.eval_type in {
            EvalType.TERMINAL_CHECKMATE,
            EvalType.PROVEN_BOUNDED_MATE,
            EvalType.ENGINE_MATE_ESTIMATE,
        }
        if mate != (self.mate_in_moves is not None) or mate != (self.mate_delivering is not None):
            raise ValueError(
                "mate scores require distance and explicit direction, including mate zero"
            )
        if self.eval_type == EvalType.TERMINAL_CHECKMATE and self.mate_in_moves != 0:
            raise ValueError("terminal mate requires distance zero")
        if self.cp is not None and self.eval_type not in {
            EvalType.ENGINE_FINITE_EVALUATION,
            EvalType.ENGINE_BOUND,
        }:
            raise ValueError("centipawns require a finite score or bound")
        if self.eval_type == EvalType.ENGINE_FINITE_EVALUATION and self.cp is None:
            raise ValueError("finite evaluation requires centipawns")
        if self.wdl is not None and self.wdl.perspective != self.perspective:
            raise ValueError("WDL perspective differs from evaluation")
        if self.evidence_tag.source == Source.UNAVAILABLE and self.eval_type not in {
            EvalType.UNKNOWN,
            EvalType.INCOMPLETE,
        }:
            raise ValueError("score requires provenance")
        return self


class PrincipalVariation(FrozenContract):
    pv_id: Identifier
    branch_id: Identifier
    multipv_rank: PositiveInt
    depth: NonNegativeInt
    nodes: NonNegativeInt
    moves_uci: tuple[Uci, ...]
    moves_san: tuple[str, ...]
    evaluation: EvaluationScore
    verified_legal: bool

    @model_validator(mode="after")
    def validate_moves(self) -> Self:
        if len(self.moves_uci) != len(self.moves_san):
            raise ValueError("variation move counts differ")
        return self


class SearchResult(FrozenContract):
    search_id: Identifier
    root_history_id: Digest
    root_position_id: Digest
    restricted_root_move: Uci | None
    engine_config: EngineConfiguration
    node_budget: PositiveInt
    nodes_searched: NonNegativeInt
    multipv_requested: PositiveInt
    phase: Literal[1, 2, 3, 4, 5]
    lines: tuple[PrincipalVariation, ...]
    status: Literal["COMPLETE", "INCOMPLETE", "CRASHED", "BUDGET_EXHAUSTED"]
    error_detail: str | None


class CandidateMove(FrozenContract):
    action: DecisionAction
    discovery_sources: tuple[Identifier, ...] = Field(min_length=1)
    baseline_eval: EvaluationScore | None
    confirmed_eval: EvaluationScore | None
    confirmed_search_id: str | None
    pv: PrincipalVariation | None
    is_played_move: bool


class RegretBounds(FrozenContract):
    action_id: Identifier
    action_scope: Literal["BOARD_MOVE_ONLY", "COMPLETE_DECISION"]
    regret_kind: Literal["PROVEN_OUTCOME", "ESTIMATED_ENGINE", "CANDIDATE_RESTRICTED", "UNRESOLVED"]
    reference_action_id: str | None
    r_e_signed: float | None
    r_cp_signed: int | None
    r_lower: Probability | None
    r_upper: Probability | None
    ranking_contradiction_detected: bool
    witness_action_ids: tuple[str, ...]

    @model_validator(mode="after")
    def validate_bounds(self) -> Self:
        if self.r_lower is not None and self.r_upper is not None and self.r_lower > self.r_upper:
            raise ValueError("inverted regret interval")
        return self


class SearchStability(FrozenContract):
    decision_id: Identifier
    stability_class: StabilityClass
    ranking_stable: bool
    signed_gap_stable: bool
    outcome_stable: bool
    pv_head_stable: bool
    refutation_persistent: bool
    candidate_set_stable: bool
    budget_sensitivity_delta_e: float | None
    direct_gap_to_ref_e: float | None
