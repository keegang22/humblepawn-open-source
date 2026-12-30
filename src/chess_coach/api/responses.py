"""Versioned REST envelopes for existing analytical and educational payloads."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, JsonValue

from ..contracts.audit import Availability, StructuredError
from ..contracts.chess_domain import DecisionAction
from ..contracts.communication import ApprovedClaim, CoachingReport, EvidenceFact, ExplanationPlan, VerificationResult
from ..contracts.education import BehavioralHypothesis
from ..contracts.epistemic import Digest, RankingVerdict
from ..contracts.oracles import (
    CandidateMove, RegretBounds, SearchResult, SearchStability,
)
from ..contracts.reasoning import (
    CounterfactualComparison, DecisionDependency, ExplanationCertificate, ExplanationHypothesis,
    PermittedClaimStrength, PositionalFeature, ProofCertificate, TacticalEvidence,
)
from ..decision import SeverityBreakdown
from ..education import ExercisePublic, FourLevelLesson
from ..falsification import FalsificationReport
from ..tactics import TacticalBoardFact


class Envelope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class ErrorEnvelope(Envelope):
    detail: StructuredError


class CoachingPublication(Envelope):
    lesson: FourLevelLesson
    report: CoachingReport
    certificate: ExplanationCertificate
    verification: VerificationResult
    facts: list[EvidenceFact]
    claims: list[ApprovedClaim]
    plan: ExplanationPlan
    challenge: FalsificationReport


class ProofResponse(Envelope):
    certificate: ProofCertificate
    verification: VerificationResult


EXPLANATION_NOTICE = {
    RankingVerdict.STABLE_SEARCH_PREFERENCE:
        "The engine search prefers one move, but no verified human-understandable reason was established.",
    RankingVerdict.PROVEN_OUTCOME_DIFFERENCE:
        "The outcomes of the moves are proven to differ, but no verified human-understandable reason was established.",
}


class Objective(Envelope):
    decision_id: str
    reference_action_id: str | None
    stability: SearchStability
    regret_board: RegretBounds | None
    regret_decision: RegretBounds | None
    candidates: list[CandidateMove]
    nodes_spent: int
    budget_exhausted: bool
    severity: SeverityBreakdown
    search_statuses: list[str]


class Tactics(Envelope):
    mate_in_one: list[str]
    checking_moves: list[TacticalBoardFact]
    double_attacks: list[TacticalBoardFact]
    # Predicates 5, 6, 8 and 9 that held on the examined lines. Each names the line it rests on.
    validated: list[TacticalBoardFact]
    # Active registry concepts on the board, plus captures that a confirmed branch validated.
    evidence: list[TacticalEvidence]


Tier = Literal["RULES_ONLY", "FULL_DETERMINISTIC", "LLM_ASSISTED_PLANNING"]


class PositionResponse(Envelope):
    history_id: Digest
    position_id: Digest
    fen: str
    turn: Literal["WHITE", "BLACK"]
    legal_actions: list[DecisionAction]
    ranking_verdict: RankingVerdict
    objective: Objective | None
    coaching: CoachingPublication | None
    # Says that a preference is established while its reason is not (Section 9). Null otherwise.
    explanation_notice: str | None
    # A forced mate that the search found and an independent checker confirmed, within the profile's depth.
    forced_mate: ProofResponse | None
    tactics: Tactics
    positional_features: list[PositionalFeature]
    capabilities_used: dict[str, Availability]
    degradation_tier: Tier
    degradations: list[str]
    dependency_fingerprint: Digest


class CompareResponse(Envelope):
    coaching: CoachingPublication | None
    # Says that a preference is established while its reason is not (Section 9). Null otherwise.
    explanation_notice: str | None
    comparison: CounterfactualComparison
    pair_searches: list[SearchResult]
    reply_searches: list[SearchResult]
    # Searches behind the comparison's probes and behind the challenges to its hypotheses.
    probe_searches: list[SearchResult]
    degradations: list[str]
    falsification_reports: list[FalsificationReport]
    hypotheses: list[ExplanationHypothesis]
    permitted_claim_strength: PermittedClaimStrength
    capabilities_used: dict[str, Availability]


class GameDecision(Envelope):
    decision_id: str
    ply: int
    played_move_uci: str | None
    position_id: Digest
    ranking_verdict: RankingVerdict
    capabilities_used: dict[str, Availability]
    degradation_tier: Tier
    degradations: list[str]
    severity: SeverityBreakdown
    forced_mate: ProofResponse | None
    coaching: CoachingPublication | None
    # Says that a preference is established while its reason is not (Section 9). Null otherwise.
    explanation_notice: str | None
    search_statuses: list[str]


class ComputeAllocation(Envelope):
    decision_id: str
    priority_score: float
    allocated_nodes: int
    screening_nodes: int
    confirmation_limit: int
    nodes_spent: int


class GameResult(Envelope):
    game_id: str
    is_ephemeral: bool
    capabilities_used: dict[str, Availability | Literal["PARTIAL"]]
    degradation_tier: Tier | Literal["MIXED", "UNAVAILABLE"]
    degradations: list[str]
    decisions: list[GameDecision]
    decision_dependencies: list[DecisionDependency]
    independent_mistake_ids: list[str]
    independent_mistake_count: int
    compute_schedule: list[ComputeAllocation]
    nodes_spent: int
    node_limit: int


JobStatus = Literal["QUEUED", "RUNNING", "COMPLETED", "FAILED", "CANCELLED"]


class JobAccepted(Envelope):
    job_id: str
    game_id: str
    status: JobStatus
    is_ephemeral: bool
    total_plies: int


class JobError(Envelope):
    code: str
    detail: str


class NotFoundEnvelope(Envelope):
    detail: JobError


class JobProgress(JobAccepted):
    completed_plies: int
    nodes_spent: int
    # Verified decisions so far. Empty once result holds the whole game.
    partial_decisions: list[GameDecision]
    result: GameResult | None
    error: JobError | None


class JobCancellation(Envelope):
    job_id: str
    status: JobStatus
    cancelled: bool


class DiagnosisResponse(Envelope):
    hypothesis: BehavioralHypothesis
    proposed_line_valid: bool
    first_illegal_ply: int | None
    earliest_divergence_ply: int | None
    matched_prefix_plies: int


class ExercisesResponse(Envelope):
    concept_id: str
    exercises: list[ExercisePublic]


class ErasureResponse(Envelope):
    deleted_records: int
    erased: Literal[True]


class BenchmarkResponse(Envelope):
    schema_version: str
    input_sha256: dict[str, Digest]
    generated_utc: str
    split_disjointness: dict[str, JsonValue]
    proposed_release_targets: dict[str, str]
    measured_results: dict[str, JsonValue]
    unexecuted_experiments: list[dict[str, str]]
    known_limitations: list[str]
