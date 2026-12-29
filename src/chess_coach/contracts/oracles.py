"""Search, evaluation and human-policy interchange contracts."""

from math import isclose
from typing import Annotated, Literal, Self

from pydantic import (
    Field,
    NonNegativeFloat,
    NonNegativeInt,
    PositiveFloat,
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
ModelVariant = Literal["maia3-5m", "maia3-23m", "maia3-79m"]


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
    human_prob_raw: Probability | None
    human_prob_calibrated: Probability | None
    is_played_move: bool


class HumanPolicy(FrozenContract):
    policy_id: Identifier
    history_id: Digest
    model_variant: ModelVariant
    checkpoint_sha256: Digest
    self_elo: int
    oppo_elo: int
    is_hypothetical_elo: bool
    history_frames_used: int = Field(ge=0, le=8)
    raw_legal_probs: dict[Uci, Probability]
    raw_legal_log_probs: dict[Uci, float]
    calibrated_legal_probs: dict[Uci, Probability] | None
    calibration_temperature: PositiveFloat | None
    temperature_adjusted_probs: dict[Uci, Probability] | None
    sampled_move_uci: Uci | None
    value_head_wdl: WDLDistribution | None
    status: Literal["AVAILABLE", "UNAVAILABLE"]
    evidence_tag: EvidenceTag

    @model_validator(mode="after")
    def validate_policy(self) -> Self:
        raw = self.raw_legal_probs
        if raw.keys() != self.raw_legal_log_probs.keys():
            raise ValueError("probability and log-probability moves differ")
        if self.status == "UNAVAILABLE":
            if raw or any(
                v is not None
                for v in (
                    self.calibrated_legal_probs,
                    self.temperature_adjusted_probs,
                    self.sampled_move_uci,
                    self.value_head_wdl,
                )
            ):
                raise ValueError("unavailable policy cannot carry predictions")
            return self
        if self.evidence_tag.source != Source.HUMAN_POLICY_MODEL:
            raise ValueError("available policy requires model provenance")
        for dist in (raw, self.calibrated_legal_probs, self.temperature_adjusted_probs):
            if dist is not None and (
                dist.keys() != raw.keys() or not isclose(sum(dist.values()), 1, abs_tol=1e-6)
            ):
                raise ValueError("policy distributions must normalize over the same moves")
        if self.sampled_move_uci is not None and self.sampled_move_uci not in raw:
            raise ValueError("sampled move outside policy")
        return self


class PolicyCoverage(FrozenContract):
    confirmed_acceptable_uci: tuple[Uci, ...]
    confirmed_unacceptable_uci: tuple[Uci, ...]
    unclassified_uci: tuple[Uci, ...]
    f_good_lower: Probability
    f_good_upper: Probability
    mass_acceptable: Probability
    mass_unacceptable: Probability
    mass_unclassified: Probability
    reference_action_id: Identifier
    acceptance_policy_id: Identifier

    @model_validator(mode="after")
    def validate_partition(self) -> Self:
        moves = (
            self.confirmed_acceptable_uci + self.confirmed_unacceptable_uci + self.unclassified_uci
        )
        if len(moves) != len(set(moves)):
            raise ValueError("move groups overlap")
        if not isclose(
            self.mass_acceptable + self.mass_unacceptable + self.mass_unclassified, 1, abs_tol=1e-6
        ):
            raise ValueError("coverage mass must sum to one")
        if self.f_good_lower > self.f_good_upper:
            raise ValueError("inverted coverage interval")
        return self


class PracticalValue(FrozenContract):
    action_id: Identifier
    retained_reply_count: NonNegativeInt
    omitted_probability_mass: Probability
    v_h1_lower: Probability
    v_h1_upper: Probability
    v_h1_point_retained: Probability
    entropy_bits: NonNegativeFloat
    surprisal_bits: NonNegativeFloat | None
    is_zero_prob: bool
    pv_variation_entropy_bits: NonNegativeFloat | None
    adversarial_safety_certified: Literal[False] = False

    @model_validator(mode="after")
    def validate_interval(self) -> Self:
        if self.v_h1_lower > self.v_h1_upper:
            raise ValueError("inverted practical interval")
        return self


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
