"""Reproducibility, health and error envelopes."""

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, NonNegativeFloat, NonNegativeInt, field_validator

from .epistemic import Digest, FrozenContract, Identifier


class StructuredError(FrozenContract):
    code: Identifier
    detail: str
    request_id: Identifier


Availability = Literal["AVAILABLE", "UNAVAILABLE"]


class CapabilityStatus(FrozenContract):
    rules: Availability
    stockfish: Availability
    syzygy: Availability
    maia3: Availability
    openai: Availability
    gemini: Availability
    checksums: dict[str, Digest]
    analysis_available: bool = True


ExactUSD = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]


class ProviderAttemptAudit(FrozenContract):
    provider: Literal["openai", "gemini"]
    model: Identifier
    rate_version: Identifier
    outcome: Identifier
    rejection_reason: str | None
    token_cap_exceeded: bool | None = None
    cost_cap_exceeded: bool | None = None
    input_tokens: NonNegativeInt | None
    cached_tokens: NonNegativeInt | None
    output_tokens: NonNegativeInt | None
    reasoning_tokens: NonNegativeInt | None
    billable_output_tokens: NonNegativeInt | None
    cost_usd: ExactUSD | None


class PublicationAudit(FrozenContract):
    evidence_digest: Digest
    plan_digest: Digest
    attempted_plan_digest: Digest
    approved_claim_ids: tuple[Identifier, ...]
    requested_provider: str
    published_provider: Literal["deterministic", "openai", "gemini"] | None
    provider_attempts: tuple[ProviderAttemptAudit, ...]
    known_cost_usd: ExactUSD
    total_cost_usd: ExactUSD | None
    selected_clause_audit_passed: bool
    final_clause_audit_passed: bool
    fallback_reason: str | None


class AnalysisAuditLog(FrozenContract):
    audit_id: Identifier
    timestamp_utc: AwareDatetime
    request_id: Identifier
    dependency_fingerprint: Digest
    engine_versions: dict[str, str]
    artifact_digests: dict[str, Digest]
    profile_name: Identifier
    nodes_spent: NonNegativeInt
    maia_batches: NonNegativeInt
    llm_tokens_in: NonNegativeInt
    llm_tokens_cached: NonNegativeInt
    llm_tokens_out: NonNegativeInt
    llm_tokens_reasoning: NonNegativeInt
    llm_cost_usd: NonNegativeFloat
    latency_ms: NonNegativeFloat
    verification_failures: NonNegativeInt
    abstentions: NonNegativeInt
    degradations: tuple[str, ...]
    publication: PublicationAudit | None = None

    @field_validator("timestamp_utc")
    @classmethod
    def require_utc(cls, value):
        if value.utcoffset().total_seconds():
            raise ValueError("audit timestamp must be UTC")
        return value
