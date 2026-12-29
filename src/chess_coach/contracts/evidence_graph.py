"""Additive serialization for graph lineage over the frozen domain contracts."""

from typing import Literal

from pydantic import NonNegativeInt, PositiveInt

from .chess_domain import AnalysisBranch, PositionHistory, RuleConfiguration
from .communication import ApprovedClaim, EvidenceFact, EvidenceRelationship, VerificationResult
from .epistemic import Digest, FrozenContract, Identifier, Probability, Side, Uci
from .oracles import EvaluationScore, HumanPolicy, SearchEvent, SearchResult
from .reasoning import (
    CounterfactualComparison,
    DecisionDependency,
    ExplanationCertificate,
    ExplanationHypothesis,
    FeatureDifference,
    ProofCertificate,
    PositionalFeature,
    ResourceAccess,
    StrategicPlan,
    TacticalEvidence,
    ThreatEvidence,
)


class SearchBudgetEvidence(FrozenContract):
    history_id: Digest
    search_id: Identifier
    nodes_requested: PositiveInt
    nodes_observed: NonNegativeInt
    completed_depth: NonNegativeInt | None
    multipv: PositiveInt


class ComparisonBudgetEvidence(FrozenContract):
    root_history_id: Digest
    node_cap: NonNegativeInt


class AdjudicationEvidence(FrozenContract):
    history_id: Digest
    rule_config: RuleConfiguration
    root_side: Side
    tablebase_manifest_digest: Digest | None
    evaluation: EvaluationScore
    utility_bounds: tuple[Probability, Probability]


class ReplyEvidence(FrozenContract):
    reply_id: Digest
    candidate_history_id: Digest
    reply_uci: Uci
    reply_history_id: Digest
    rule_config: RuleConfiguration
    search_id: Identifier | None
    coverage: Literal[
        "SYMBOLIC_ONLY", "OBJECTIVE_SEARCH", "EXACT_ADJUDICATION",
        "BUDGET_EXHAUSTED", "INCOMPLETE_SEARCH", "OBJECTIVE_UNAVAILABLE",
    ]


class DecisionObservation(FrozenContract):
    decision_id: Identifier
    history_id: Digest
    rule_config: RuleConfiguration
    legal_action_count: NonNegativeInt
    objective_loss: float | None


class ProbeObservation(FrozenContract):
    observation_id: Digest
    root_history_id: Digest
    hypothesis_id: Identifier
    probe_name: Identifier
    target_predicate: Literal["OPPONENT_MATE_THREAT", "MATERIAL_ADVANTAGE", "CONTROLS_SQUARE", "IN_CHECK"]
    target_square: Identifier | None
    paths_uci: tuple[tuple[Uci, ...], ...]
    verdict: Literal["PASSED", "COUNTEREXAMPLE_FOUND", "NOT_APPLICABLE", "UNVERIFIED", "BUDGET_TRUNCATED"]
    search_ids: tuple[Identifier, ...]
    detail: Identifier


class ObjectiveClaim(FrozenContract):
    claim_id: Identifier
    root_history_id: Digest
    kind: Literal["FORCED_MATE", "FORCED_WIN", "UNIQUE_OPTIMAL", "OPTIMAL"]
    played_uci: Uci
    horizon_plies: PositiveInt | None = None


EvidenceArtifact = (
    PositionHistory | AnalysisBranch | RuleConfiguration | SearchBudgetEvidence | ComparisonBudgetEvidence |
    SearchResult | SearchEvent | AdjudicationEvidence | HumanPolicy | ReplyEvidence |
    CounterfactualComparison | FeatureDifference | ResourceAccess | ThreatEvidence |
    PositionalFeature | StrategicPlan | TacticalEvidence |
    ExplanationHypothesis | ProofCertificate | EvidenceFact | EvidenceRelationship |
    ExplanationCertificate | ApprovedClaim | DecisionObservation | DecisionDependency |
    ProbeObservation | ObjectiveClaim | VerificationResult
)


class EvidenceNode(FrozenContract):
    node_id: Digest
    dependency_fingerprint: Digest
    provenance: Literal[
        "REPLAY", "RULE_CONFIG", "SEARCH_BUDGET", "STOCKFISH_SEARCH", "ADJUDICATION",
        "HUMAN_POLICY_MODEL", "REPLY_COVERAGE", "DERIVED",
    ]
    artifact: EvidenceArtifact
    support_groups: tuple[tuple[Digest, ...], ...]


class EvidenceGraphSnapshot(FrozenContract):
    nodes: tuple[EvidenceNode, ...]
    invalidated_node_ids: tuple[Digest, ...]
    retired_fingerprints: tuple[Digest, ...]
