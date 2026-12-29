"""Oracle and independent verification endpoints: Maia-3, tactical proofs, and certificates."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from ..contracts.communication import CoachingReport, EvidenceFact, ExplanationPlan, VerificationResult
from .responses import PolicyResponse, ProofResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..contracts.chess_domain import AnalysisBranch, PositionHistory, RuleConfiguration, identity_digest
from ..contracts.epistemic import ProofVerdict, Side
from ..contracts.reasoning import ExplanationCertificate, ProofCertificate
from ..difficulty import shannon_entropy_bits, surprisal_bits
from ..ingest import IngestError, ingest_fen
from ..proof import certify_proof_certificate
from ..report_audit.live import verify_received_report
from ..state import DEFAULT_RULE_CONFIGURATION
from ..verify import verify_analysis_branch, verify_explanation_certificate, verify_position_history
from .auditing import artifact_digests, engine_versions, record_request
from .publication import certificate_claim_request
from .reuse import forced_mate_proof, human_policy
from .runtime import _get_or_init_maia, unavailable_maia_result

router = APIRouter()


class Maia3PolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fen: str
    moves_uci: list[str] = Field(default_factory=list)
    self_elo: int | None = None
    oppo_elo: int | None = None
    is_hypothetical_elo: bool = False
    target_move_uci: str | None = None
    calibration_temperature: float | None = Field(default=None, gt=0.0)


class TacticalProofRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fen: str
    moves_uci: list[str] = Field(default_factory=list)
    proving_side: Side | None = None
    horizon_plies: int = Field(default=3, ge=1, le=8)
    max_nodes: int = Field(default=100_000, ge=1, le=5_000_000)
    prove_minimality: bool = False
    rule_config: RuleConfiguration = Field(default_factory=lambda: DEFAULT_RULE_CONFIGURATION)


class VerifyCertificateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    root_history: PositionHistory
    branch: AnalysisBranch | None = None
    proof_certificate: ProofCertificate | None = None
    explanation_certificate: ExplanationCertificate | None = None
    facts: list[EvidenceFact] = Field(default_factory=list, max_length=64)
    # A report is checked against its certificate, facts and plan, for the learner it was written for.
    report: CoachingReport | None = None
    plan: ExplanationPlan | None = None
    learner_rating: int | None = None
    is_hypothetical_elo: bool = False

    @model_validator(mode="after")
    def require_one_complete_target(self) -> VerifyCertificateRequest:
        if sum(x is not None for x in (self.branch, self.proof_certificate, self.explanation_certificate)) > 1:
            raise ValueError("verify one artifact per request")
        if (self.report is None) != (self.plan is None):
            raise ValueError("a report needs its plan, and a plan needs its report")
        if self.explanation_certificate is None and (self.report is not None or self.facts):
            raise ValueError("a report or facts need their explanation certificate")
        return self


def _maia3_policy_sync(
    req: Maia3PolicyRequest, app_state: Any, *, request_id: str | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        ingested = ingest_fen(req.fen, moves=req.moves_uci, is_ephemeral=True)
    except IngestError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": exc.code, "detail": exc.detail},
        ) from exc

    history = ingested.histories[-1]
    engine = _get_or_init_maia(app_state)
    if engine is None:
        record_request(
            app_state, request_id=request_id, fingerprint=identity_digest("policy", history.history_id, "none"),
            profile_name="policy", started=started, versions=engine_versions(), digests={}, abstentions=1,
            degradations=(app_state.maia_failure or "MAIA3_UNAVAILABLE",),
        )
        return {
            "policy": unavailable_maia_result(app_state, history.history_id),
            "entropy_bits": None,
            "target_surprisal_bits": None,
            "target_is_zero_prob": None,
        }

    policy, inferred = human_policy(
        getattr(app_state, "result_cache", None),
        engine,
        history,
        self_elo=req.self_elo,
        oppo_elo=req.oppo_elo,
        is_hypothetical_elo=req.is_hypothetical_elo,
        calibration_temperature=req.calibration_temperature,
        limits=getattr(app_state, "engine_limits", None),
    )
    entropy: float | None = None
    surp: float | None = None
    zero_prob: bool | None = None
    if policy.status == "AVAILABLE":
        entropy = shannon_entropy_bits(policy.raw_legal_probs, policy.raw_legal_log_probs)
        if req.target_move_uci is not None:
            surp, zero_prob = surprisal_bits(
                req.target_move_uci,
                policy.raw_legal_probs,
                policy.raw_legal_log_probs,
            )
    available = policy.status == "AVAILABLE"
    record_request(
        app_state, request_id=request_id,
        fingerprint=identity_digest("policy", history.history_id, policy.checkpoint_sha256),
        profile_name="policy", started=started, versions=engine_versions(policy=policy),
        digests=artifact_digests(policy=policy), maia_batches=int(available and inferred),
        abstentions=int(not available),
        degradations=() if available else tuple("MAIA3_" + reason for reason in policy.evidence_tag.conditions),
    )
    return {
        "policy": policy.model_dump(mode="json"),
        "entropy_bits": entropy,
        "target_surprisal_bits": surp,
        "target_is_zero_prob": zero_prob,
    }


@router.post("/v1/policy/maia3", response_model=PolicyResponse)
async def maia3_policy(req: Maia3PolicyRequest, request: Request) -> dict[str, Any]:
    """Return legal-masked FP32 Maia-3 human policy distribution, or UNAVAILABLE cleanly."""
    return await asyncio.to_thread(
        _maia3_policy_sync, req, request.app.state, request_id=request.state.request_id,
    )


def _tactical_proof_sync(
    req: TacticalProofRequest, app_state: Any, *, request_id: str | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        ingested = ingest_fen(
            req.fen,
            moves=req.moves_uci,
            rule_config=req.rule_config,
            is_ephemeral=True,
        )
    except IngestError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": exc.code, "detail": exc.detail},
        ) from exc

    history = ingested.histories[-1]
    raw_cert, searched = forced_mate_proof(
        getattr(app_state, "result_cache", None),
        history,
        proving_side=req.proving_side,
        horizon_plies=req.horizon_plies,
        rule_config=req.rule_config,
        max_nodes=req.max_nodes,
        prove_minimality=req.prove_minimality,
    )
    checked_cert, verification = certify_proof_certificate(history, raw_cert)
    record_request(
        app_state, request_id=request_id,
        fingerprint=identity_digest("proof", history.history_id, req.rule_config.model_dump(mode="json")),
        profile_name="proof", started=started, versions=engine_versions(), digests={},
        nodes_spent=raw_cert.nodes_expanded if searched else 0,
        verification_failures=int(not verification.passed),
        abstentions=int(raw_cert.verdict == ProofVerdict.UNKNOWN),
        degradations=("BUDGET_EXHAUSTED",) if raw_cert.budget_exhausted else (),
    )
    return {
        "certificate": checked_cert.model_dump(mode="json"),
        "verification": verification.model_dump(mode="json"),
    }


@router.post("/v1/proof/tactical", response_model=ProofResponse)
async def tactical_proof(req: TacticalProofRequest, request: Request) -> dict[str, Any]:
    """Run horizon-bounded df-pn tactical prover and independent proof checker."""
    return await asyncio.to_thread(
        _tactical_proof_sync, req, request.app.state, request_id=request.state.request_id,
    )


def _verify(req: VerifyCertificateRequest) -> VerificationResult:
    if req.proof_certificate is not None:
        return certify_proof_certificate(req.root_history, req.proof_certificate)[1]
    if req.branch is not None:
        return verify_analysis_branch(req.root_history, req.branch)
    if req.explanation_certificate is None:
        return verify_position_history(req.root_history)
    result = verify_explanation_certificate(req.root_history, req.explanation_certificate, facts=tuple(req.facts))
    if not result.passed or req.report is None or req.plan is None:
        return result
    claims = certificate_claim_request(
        req.root_history, req.explanation_certificate, req.facts, game_id=req.report.game_id,
        decision_id=req.report.decision_id, rating=req.learner_rating, hypothetical_rating=req.is_hypothetical_elo,
    )
    return verify_received_report(claims, req.plan, req.report)


@router.post("/v1/verify/certificate", response_model=VerificationResult)
def verify_certificate_endpoint(req: VerifyCertificateRequest, request: Request) -> dict[str, Any]:
    """Independently verify a history, branch, proof, explanation certificate or coaching report."""
    started = time.perf_counter()
    result = _verify(req)
    record_request(
        request.app.state, request_id=request.state.request_id,
        fingerprint=identity_digest("verification", result.verification_id, result.target_artifact_id),
        profile_name="verification", started=started, versions=engine_versions(), digests={},
        verification_failures=int(not result.passed),
    )
    return result.model_dump(mode="json")
