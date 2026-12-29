"""Education, interactive self-report diagnosis, and opt-in player erasure endpoints (REQ-024, REQ-025)."""

from __future__ import annotations

from dataclasses import asdict
import os
from typing import Any

import jwt
import secrets
import time
from fastapi import APIRouter, HTTPException, Request, Response, Security
from ..education import ExerciseAttemptResult
from .responses import DiagnosisResponse, ErasureResponse, ExercisesResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from ..contracts.chess_domain import identity_digest
from ..education import ExerciseStore, load_active_teaching_concepts
from ..education.drills import InsufficientExerciseEvidence
from ..ingest import IngestError, ingest_fen
from ..player_model import PlayerModelStore, diagnose_player_self_report
from ..verify.education import PREDICATES
from .auditing import artifact_digests, engine_versions, record_request
from .runtime import _get_or_init_stockfish, request_pool

router = APIRouter()

EXERCISE_SESSION_TTL_SECONDS = 3600
MAX_ACTIVE_EXERCISE_SESSIONS = 1024
MAX_NEW_SESSIONS_PER_CLIENT_PER_MIN = 30
_TRUSTED_PROXY_HOSTS = frozenset({"127.0.0.1", "::1"})


def _is_secure_request(request: Request) -> bool:
    """Determine cookie Secure flag, honoring X-Forwarded-Proto only from trusted local proxies."""
    if os.environ.get("ENGINE_COOKIE_SECURE", "").strip().lower() in {"1", "true", "yes"}:
        return True
    if request.url.scheme == "https":
        return True
    if os.environ.get("ENGINE_TRUST_PROXY_HEADERS", "").strip().lower() in {"1", "true", "yes"}:
        client_host = request.client.host if request.client else ""
        if client_host in _TRUSTED_PROXY_HOSTS:
            proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
            return proto == "https"
    return False


def _client_rate_key(request: Request) -> str:
    return request.client.host if request.client and request.client.host else "unknown"


class DiagnosisSubmitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision_id: str = Field(min_length=1)
    fen: str
    moves_uci: list[str] = Field(default_factory=list)
    proposed_line_uci: list[str]
    reference_line_uci: list[str]


class GenerateExercisesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fen: str
    moves_uci: list[str] = Field(default_factory=list)
    concept_id: str = Field(min_length=1)
    positive_move_uci: str
    negative_distractor_uci: str
    boundary_fen: str | None = None
    boundary_solution_uci: str | None = None


class ExerciseAttemptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    submitted_move_uci: str = Field(min_length=4, max_length=5)
    elapsed_days: float = Field(default=0.0, ge=0.0)


@router.post("/v1/diagnosis/submit", response_model=DiagnosisResponse)
def submit_diagnosis(req: DiagnosisSubmitRequest) -> dict[str, Any]:
    """Validate a player's self-reported line on a fresh board and identify earliest divergence."""
    try:
        ingested = ingest_fen(req.fen, moves=req.moves_uci, is_ephemeral=True)
    except IngestError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": exc.code, "detail": exc.detail},
        ) from exc

    diag = diagnose_player_self_report(
        ingested.histories[-1],
        req.proposed_line_uci,
        req.reference_line_uci,
        decision_id=req.decision_id,
    )
    return {
        "hypothesis": diag.hypothesis.model_dump(mode="json"),
        "proposed_line_valid": diag.proposed_line_valid,
        "first_illegal_ply": diag.first_illegal_ply,
        "earliest_divergence_ply": diag.earliest_divergence_ply,
        "matched_prefix_plies": diag.matched_prefix_plies,
    }


@router.post("/v1/exercises/generate", response_model=ExercisesResponse)
def generate_exercises(req: GenerateExercisesRequest, request: Request, response: Response) -> dict[str, Any]:
    """Generate POSITIVE_TRANSFER, NEGATIVE_DISCRIMINATION, and BOUNDARY_CASE exercises with hidden answers."""
    try:
        ingested = ingest_fen(req.fen, moves=req.moves_uci, is_ephemeral=True)
    except IngestError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": exc.code, "detail": exc.detail},
        ) from exc

    active_concepts = load_active_teaching_concepts()
    concept = active_concepts.get(req.concept_id)
    if concept is None:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "CONCEPT_NOT_ACTIVE",
                "detail": f"Concept {req.concept_id!r} is not an ACTIVE teaching concept.",
            },
        )

    # Cookies identify a session only within the verified owner's namespace.
    # Validate and generate exercises BEFORE allocating or touching any session slot so invalid
    # requests cannot exhaust capacity or evict active sessions.
    sessions = request.app.state.exercise_sessions
    creations = getattr(request.app.state, "exercise_session_creations", None)
    if creations is None:
        creations = {}
        request.app.state.exercise_session_creations = creations
    now = time.monotonic()
    incoming_sid = request.cookies.get("exercise_session")
    session_key = (request.state.owner, incoming_sid)
    existing_store: ExerciseStore | None = None
    with request.app.state.session_lock:
        for stale_sid in [k for k, (expiry, _) in sessions.items() if expiry <= now]:
            del sessions[stale_sid]
        if incoming_sid and session_key in sessions:
            existing_store = sessions[session_key][1]

    target_store = existing_store if existing_store is not None else ExerciseStore()
    started = time.perf_counter()
    engine = _get_or_init_stockfish(request.app.state) if PREDICATES[concept.concept_id].engine_required else None
    pool = request_pool(request.app.state, engine) if engine is not None else None
    refusal: str | None = "EXERCISE_GENERATION_FAILED"
    try:
        publics = target_store.generate_exercise_set(
            root_history=ingested.histories[-1],
            concept=concept,
            positive_move_uci=req.positive_move_uci,
            negative_distractor_uci=req.negative_distractor_uci,
            boundary_fen=req.boundary_fen,
            boundary_solution_uci=req.boundary_solution_uci,
            stockfish_pool=pool,
            syzygy=request.app.state.tablebase if pool is not None else None,
        )
        refusal = None
    except InsufficientExerciseEvidence as exc:
        code = "STOCKFISH_UNAVAILABLE" if str(exc).startswith("STOCKFISH_UNAVAILABLE") else (
            "BUDGET_EXHAUSTED" if str(exc).startswith("BUDGET_EXHAUSTED") else "INSUFFICIENT_EXERCISE_EVIDENCE")
        refusal = code
        raise HTTPException(
            status_code=422,
            detail={"code": code,
                    "detail": "Verified exercise contrast unavailable within the current capabilities and budget"},
        ) from exc
    except ValueError as exc:
        refusal = "INVALID_EXERCISE_INPUT"
        raise HTTPException(
            status_code=422,
            detail={"code": "INVALID_EXERCISE_INPUT", "detail": "Exercise validation failed"},
        ) from exc
    finally:
        # A refused exercise may still have used the engine.
        config = pool.engine_config if pool is not None else None
        record_request(
            request.app.state, request_id=request.state.request_id,
            fingerprint=identity_digest("exercises", ingested.histories[-1].history_id, concept.concept_id),
            profile_name="exercises", started=started, versions=engine_versions(config),
            digests=artifact_digests(config), nodes_spent=pool.searched_nodes if pool is not None else 0,
            abstentions=int(refusal is not None), degradations=() if refusal is None else (refusal,),
        )

    now = time.monotonic()
    with request.app.state.session_lock:
        for stale_sid in [k for k, (expiry, _) in sessions.items() if expiry <= now]:
            del sessions[stale_sid]
        if existing_store is not None and session_key in sessions:
            sid = incoming_sid
            expiry = now + EXERCISE_SESSION_TTL_SECONDS
            sessions[session_key] = (expiry, existing_store)
        else:
            client_key = _client_rate_key(request)
            window_cutoff = now - 60.0
            for stale_key in [
                k for k, timestamps in creations.items() if not any(ts > window_cutoff for ts in timestamps)
            ]:
                del creations[stale_key]
            recent = [ts for ts in creations.get(client_key, ()) if ts > window_cutoff]
            if len(recent) >= MAX_NEW_SESSIONS_PER_CLIENT_PER_MIN:
                creations[client_key] = recent
                raise HTTPException(
                    status_code=429,
                    detail="Too many exercise sessions created; retry later",
                )
            if len(sessions) >= MAX_ACTIVE_EXERCISE_SESSIONS:
                raise HTTPException(
                    status_code=503,
                    detail="Exercise session capacity reached; retry later",
                )
            sid = secrets.token_urlsafe(32)
            expiry = now + EXERCISE_SESSION_TTL_SECONDS
            sessions[request.state.owner, sid] = (expiry, target_store)
            recent.append(now)
            creations[client_key] = recent

    response.set_cookie(
        "exercise_session",
        sid,
        max_age=EXERCISE_SESSION_TTL_SECONDS,
        path="/v1/exercises",
        httponly=True,
        secure=_is_secure_request(request),
        samesite="strict",
    )

    return {
        "concept_id": concept.concept_id,
        "exercises": [asdict(pub) for pub in publics],
    }


@router.post("/v1/exercises/{exercise_id}/attempt", response_model=ExerciseAttemptResult)
def submit_exercise_attempt(
    exercise_id: str,
    req: ExerciseAttemptRequest,
    request: Request,
) -> dict[str, Any]:
    """Submit a move attempt, reveal the verified solution, and return updated FSRS scheduling."""
    sid = request.cookies.get("exercise_session")
    session_key = (request.state.owner, sid)
    now = time.monotonic()
    with request.app.state.session_lock:
        sessions = request.app.state.exercise_sessions
        session = sessions.get(session_key) if sid else None
        if not session or session[0] <= now:
            if sid and session_key in sessions:
                del sessions[session_key]
            raise HTTPException(404, "Exercise unavailable")
        store = session[1]
    try:
        result = store.submit_attempt(
            exercise_id,
            req.submitted_move_uci,
            elapsed_days=req.elapsed_days,
        )
    except KeyError:
        raise HTTPException(404, "Exercise unavailable") from None

    return asdict(result)


@router.delete("/v1/player/{player_id}", response_model=ErasureResponse)
def delete_player_data(
    player_id: str,
    request: Request,
    credentials: HTTPAuthorizationCredentials = Security(HTTPBearer()),
) -> dict[str, Any]:
    """Permanently erase all consented longitudinal records for player_id."""
    key = getattr(request.app.state, "erasure_public_key", None)
    if not key:
        raise HTTPException(503, "Erasure authorization unavailable")
    try:
        claims = jwt.decode(
            credentials.credentials, key, algorithms=["EdDSA"],
            issuer="humblepawn", audience="chess-coach-engine",
            options={"require": ["sub", "iat", "exp", "scope", "jti"]},
        )
        jti = claims["jti"]
        if (not isinstance(jti, str) or not 1 <= len(jti) <= 128
                or jti != jti.strip()
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in jti)
                or type(claims["exp"]) is not int or type(claims["iat"]) is not int
                or not 0 < claims["exp"] - claims["iat"] <= 300):
            raise ValueError("Invalid token lifetime or nonce")
    except (jwt.PyJWTError, ValueError, TypeError, OverflowError):
        raise HTTPException(401, "Invalid erasure authorization") from None
    if claims["sub"] != player_id or claims["scope"] != "player:erase":
        raise HTTPException(403, "Erasure forbidden")
    store: PlayerModelStore | None = request.app.state.player_model_store
    if store is None:
        raise HTTPException(503, "Account persistence unavailable")
    # The verified erasure grant binds its subject to the global account user_id
    # above. Use the app-owned repository so authorization, nonce consumption,
    # transactional deletion and failure reporting stay on the same instance.
    erased_result = store.erase_once(player_id, claims["jti"], claims["exp"])
    if erased_result is None:
        raise HTTPException(401, "Expired or consumed erasure authorization")
    deleted, erased = erased_result
    if not erased:
        raise HTTPException(500, "Erasure verification failed")
    with request.app.state.session_lock:
        sessions = request.app.state.exercise_sessions
        for session_key in tuple(sessions):
            if isinstance(session_key, tuple) and session_key[0].subject == player_id:
                del sessions[session_key]
    return {
        "deleted_records": deleted,
        "erased": erased,
    }
