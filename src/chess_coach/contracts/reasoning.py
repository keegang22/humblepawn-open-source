"""Evidence, proof and explanation contracts."""

from typing import Literal

from pydantic import Field, NonNegativeInt

from .chess_domain import RuleConfiguration
from .epistemic import (
    AttributionStatus,
    Digest,
    EvidenceTag,
    FalsificationOutcome,
    FrozenContract,
    Identifier,
    MechanismStatus,
    ProofVerdict,
    RankingVerdict,
    ResourceAccessState,
    Scope,
    Side,
    Status,
    Uci,
)


class PermittedClaimStrength(FrozenContract):
    ranking_verdict: RankingVerdict
    mechanism_status: MechanismStatus
    attribution_status: AttributionStatus


class TacticalEvidence(FrozenContract):
    evidence_id: Identifier
    concept_id: Identifier
    position_id: Digest
    branch_id: Identifier
    actor_square: Identifier
    target_squares: tuple[str, ...]
    attack_predicate_level: int = Field(ge=1, le=9)
    see_net_material: int | None
    tactically_validated_branch_id: str | None
    evidence_tag: EvidenceTag


class PositionalFeature(FrozenContract):
    feature_id: Identifier
    concept_id: Identifier
    position_id: Digest
    side: Literal["WHITE", "BLACK"]
    squares: tuple[str, ...]
    pieces: tuple[str, ...]
    numeric_value: float | None
    unit: str | None
    ranking_blind: Literal[True] = True
    evidence_tag: EvidenceTag


class FeatureDifference(FrozenContract):
    diff_id: Identifier
    root_position_id: Digest
    action_a_id: Identifier
    action_b_id: Identifier
    feature_kind: Identifier
    a_preserves_b_loses: tuple[str, ...]
    b_preserves_a_loses: tuple[str, ...]
    legality_matrix: dict[str, dict[str, bool]]
    ranking_blind: Literal[True] = True
    evidence_tag: EvidenceTag


class ResourceAccess(FrozenContract):
    resource_id: Identifier
    branch_id: Identifier
    target_move_uci: Uci
    access_state: ResourceAccessState
    enabling_conditions: tuple[str, ...]
    blocking_factors: tuple[str, ...]
    evidence_tag: EvidenceTag


class ResourceCost(FrozenContract):
    cost_id: Identifier
    decision_id: Identifier
    goal_predicate_id: Identifier
    candidate_set_ids: tuple[str, ...]
    qualifying_subset_ids: tuple[str, ...]
    metric_unit: Literal["EXPECTED_SCORE", "CENTIPAWNS"]
    best_overall_value: float
    best_qualifying_value: float | None
    cost_value: float | None
    candidate_restricted_notice: str
    evidence_tag: EvidenceTag


class StrategicPlan(FrozenContract):
    plan_id: Identifier
    objective: Identifier
    enabling_conditions: tuple[str, ...]
    missing_conditions: tuple[str, ...]
    candidate_preparation_uci: tuple[Uci, ...]
    alternative_preparation_uci: tuple[Uci, ...]
    execution_sequence_uci: tuple[Uci, ...]
    defensive_interruptions: tuple[str, ...]
    recovery_options: tuple[str, ...]
    supporting_variation_ids: tuple[str, ...]
    evidence_limitations: tuple[str, ...]
    evidence_tag: EvidenceTag


class ThreatEvidence(FrozenContract):
    threat_id: Identifier
    position_id: Digest
    threatening_side: Side
    threat_move_uci: Uci
    threat_kind: Identifier
    addressed_by_action_ids: tuple[str, ...]
    unaddressed_by_action_ids: tuple[str, ...]
    defensive_mechanisms: dict[str, str]
    evidence_tag: EvidenceTag


class CounterfactualComparison(FrozenContract):
    comparison_id: Identifier
    root_position_id: Digest
    root_history_id: Digest
    decision_id: Identifier
    candidate_a_id: Identifier
    candidate_b_id: Identifier
    immediate_diffs: tuple[FeatureDifference, ...]
    same_response_tests: tuple[dict, ...]
    alt_response_tests: tuple[dict, ...]
    minimal_controls: tuple[str, ...]
    nearby_negative_examples: tuple[str, ...]
    compensation_items: tuple[str, ...]
    uncertainty_notes: tuple[str, ...]


class ProofCertificate(FrozenContract):
    proof_id: Identifier
    root_position_id: Digest
    root_history_id: Digest
    target_predicate: Identifier
    proving_side: Side
    horizon_plies: NonNegativeInt
    verdict: ProofVerdict
    minimality_proven: bool = False
    rule_config: RuleConfiguration
    nodes_expanded: NonNegativeInt
    budget_exhausted: bool
    proof_tree_nodes: dict[str, dict]
    independently_checked: bool = False


class ExplanationHypothesis(FrozenContract):
    hypothesis_id: Identifier
    comparison_id: Identifier
    proposed_mechanism: Identifier
    mechanism_chain: tuple[str, ...]
    supporting_fact_ids: tuple[str, ...]
    distinguishing_fact_ids: tuple[str, ...]
    falsification_outcome: FalsificationOutcome
    counterexamples_found: tuple[str, ...]
    score_components: dict[str, float]


class ExplanationCertificate(FrozenContract):
    certificate_id: Identifier
    root_position_id: Digest
    history_id: Digest
    decision_id: Identifier
    candidate_A: Identifier
    candidate_B: Identifier
    comparison_scope: Scope
    target_predicate: Identifier
    proposed_mechanism: Identifier
    supporting_fact_ids: tuple[str, ...]
    distinguishing_fact_ids: tuple[str, ...]
    supporting_variation_ids: tuple[str, ...]
    opponent_response_ids: tuple[str, ...]
    alternative_defense_ids: tuple[str, ...]
    counterexample_searches: tuple[str, ...]
    counterexamples_found: tuple[str, ...]
    compensation_evidence: tuple[str, ...]
    proof_ids: tuple[str, ...]
    engine_search_ids: tuple[str, ...]
    evidence_limitations: tuple[str, ...]
    permitted_claim_strength: PermittedClaimStrength
    verification_status: Status
    dependency_fingerprint: Digest


class DecisionDependency(FrozenContract):
    dependency_id: Identifier
    game_id: Identifier
    from_decision_id: Identifier
    to_decision_id: Identifier
    edge_kind: Literal[
        "VULNERABILITY_CREATED",
        "REPAIR_AVAILABLE",
        "MISSED_REPAIR",
        "OPPONENT_EXPLOITED",
        "FORCED_CONTINUATION",
        "INDEPENDENT_LATER_MISTAKE",
        "FINAL_CONSEQUENCE",
    ]
    earliest_intervention_decision_id: Identifier
    evidence_tag: EvidenceTag
