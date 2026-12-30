"""Independent verification endpoints: tactical proofs and certificates."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from ..contracts.communication import CoachingReport, EvidenceFact, ExplanationPlan, VerificationResult
from .responses import ProofResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..contracts.chess_domain import AnalysisBranch, PositionHistory, RuleConfiguration, identity_digest
from ..contracts.epistemic import ProofVerdict, Side
from ..contracts.reasoning import ExplanationCertificate, ProofCertificate
from ..ingest import IngestError, ingest_fen
from ..proof import certify_proof_certificate
from ..report_audit.live import verify_received_report
from ..state import DEFAULT_RULE_CONFIGURATION
from ..verify import verify_analysis_branch, verify_explanation_certificate, verify_position_history
from .auditing import engine_versions, record_request
from .publication import certificate_claim_request
from .reuse import forced_mate_proof

router = APIRouter()


class TacticalProofRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fen: str
    moves_uci: list[str] = Field(default_factory=list)
    proving_side: Side | None = None
    horizon_plies: int = Field(default=3, ge=1, le=8)
    max_nodes: int = Field(default=100_000, ge=1, le=5_000_000)
    prove_minimality: bool = False
    # Leave this out to use horizon_plies alone. A profile also limits how deep the proof may go.
    profile_name: str | None = None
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


def _tactical_proof_sync(
    req: TacticalProofRequest, app_state: Any, *, request_id: str | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    if req.profile_name is not None:
        profile = app_state.settings.profiles.profiles.get(req.profile_name)
        if profile is None:
            raise HTTPException(status_code=422, detail={"code": "UNKNOWN_PROFILE"})
        if req.horizon_plies > profile.proof_max_plies:
            raise HTTPException(status_code=422, detail={
                "code": "PROOF_HORIZON_EXCEEDS_PROFILE",
                "detail": f"{req.profile_name} allows proofs of up to {profile.proof_max_plies} plies",
            })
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
