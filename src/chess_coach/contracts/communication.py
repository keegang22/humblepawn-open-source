"""Approved content, verification and report envelopes."""

from typing import Literal

from pydantic import NonNegativeInt

from .epistemic import (
    Digest,
    EvidenceEdgeType,
    EvidenceTag,
    ExplanatoryRelation,
    FrozenContract,
    Identifier,
    Perspective,
    Quantifier,
    Status,
    Uci,
)


class VerificationViolation(FrozenContract):
    code: Identifier
    severity: Identifier
    detail: str
    offending_id: Identifier


class EvidenceFact(FrozenContract):
    fact_id: Identifier
    position_id: Digest
    history_id: Digest
    branch_id: Identifier
    decision_id: Identifier
    perspective: Perspective
    ply: NonNegativeInt
    pieces: tuple[str, ...]
    squares: tuple[str, ...]
    moves_uci: tuple[Uci, ...]
    predicate: Identifier
    numeric_value: float | None
    unit: str | None
    supporting_artifact_ids: tuple[str, ...]
    analysis_config_hash: Digest
    uncertainty_note: str | None
    evidence_tag: EvidenceTag
    verification_state: Status


class EvidenceRelationship(FrozenContract):
    relation_id: Identifier
    from_fact_id: Identifier
    to_fact_id: Identifier
    edge_type: EvidenceEdgeType
    explanatory_relation: ExplanatoryRelation
    supporting_certificate_id: str | None
    evidence_tag: EvidenceTag
    verification_state: Status


class ApprovedClaim(FrozenContract):
    claim_id: Identifier
    template_key: Identifier
    slot_values: dict[str, str | int | float]
    authorized_connectives: tuple[str, ...]
    authorized_quantifier: Quantifier
    supporting_fact_ids: tuple[str, ...]
    supporting_relation_ids: tuple[str, ...]
    certificate_id: str | None
    dependency_fingerprint: Digest


class ExplanationPlan(FrozenContract):
    plan_id: Identifier
    game_id: Identifier
    position_id: Digest
    analysis_revision: NonNegativeInt
    player_profile_hash: Digest
    evidence_set_hash: Digest
    detail_level: Literal[1, 2, 3, 4]
    style_id: str
    ordered_sections: tuple[str, ...]
    ordered_claim_ids: tuple[str, ...]
    variation_ids_to_display: tuple[str, ...]
    recognition_question_id: str | None
    uncertainty_notices: tuple[str, ...]
    priority_score: float


class VerificationResult(FrozenContract):
    verification_id: Identifier
    target_artifact_id: Identifier
    passed: bool
    violations: tuple[VerificationViolation, ...]
    checked_procedures: tuple[str, ...]
    repaired: bool
    abstained_sections: tuple[str, ...]


class CoachingReport(FrozenContract):
    report_id: Identifier
    game_id: Identifier
    decision_id: Identifier
    analysis_revision: NonNegativeInt
    selected_plan_id: Identifier
    selection_provider: Literal["deterministic", "openai", "gemini"]
    sections: tuple[dict, ...]
    clause_traces: tuple[dict, ...]
    severity_breakdown: dict
    exercises: tuple[dict, ...]
    verification_result: VerificationResult
    capabilities_used: dict[str, str]
