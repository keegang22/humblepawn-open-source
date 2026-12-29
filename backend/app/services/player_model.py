"""Website bridge to M7's consented, opportunity-normalized longitudinal player model."""

from __future__ import annotations

import logging
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, StrictBool

from backend.app.db import get_connection, get_game, get_user_by_id, is_postgres_mode

logger = logging.getLogger(__name__)


class LongitudinalConsentRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    longitudinal_consent: StrictBool


class ConceptExposureItem(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    concept_id: str
    opportunities: int
    errors: int
    conditional_error_rate: float | None
    game_balanced_error_rate: float | None
    recency_weighted_error_rate: float | None
    within_game_correlation: float | None
    wilson_ci_95: tuple[float, float] | None
    severity_sum: float
    distinct_games: int
    weakness_declared: bool
    suppression_reason: str | None


class DueReviewItem(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    exercise_id: str
    due_at: float


class PlayerModelResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool
    longitudinal_consent: bool
    concepts: list[ConceptExposureItem]
    due_reviews: list[DueReviewItem]


class PlayerModelEraseResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    deleted_records: int
    erased: Literal[True]


def build_player_model_store(db_path: Path) -> Any | None:
    """Attach M7 PlayerModelStore to backend/app/db.py's SQLite or PostgreSQL adapter."""
    try:
        from chess_coach.player_model import PlayerModelStore
        from chess_coach.player_model.persistence import RelationalAdapter
    except ModuleNotFoundError:
        return None

    dialect: Literal["sqlite", "postgresql"] = "postgresql" if is_postgres_mode() else "sqlite"
    adapter = RelationalAdapter(dialect, lambda: get_connection(db_path))
    return PlayerModelStore(adapter=adapter, require_explicit_consent=True)


def player_model_snapshot(store: Any, user_id: str) -> PlayerModelResponse:
    """Return the signed-in account's opt-in status, ranked stats, and due reviews."""
    scoped = store.for_account(user_id)
    consent = bool(scoped.get_consent(user_id))
    if not consent:
        return PlayerModelResponse(
            enabled=True,
            longitudinal_consent=False,
            concepts=[],
            due_reviews=[],
        )
    ranked = scoped.ranked_concepts(user_id)
    concepts = [
        ConceptExposureItem(
            concept_id=row.concept_id,
            opportunities=row.opportunities,
            errors=row.errors,
            conditional_error_rate=row.conditional_error_rate,
            game_balanced_error_rate=row.game_balanced_error_rate,
            recency_weighted_error_rate=row.recency_weighted_error_rate,
            within_game_correlation=row.within_game_correlation,
            wilson_ci_95=row.wilson_ci_95,
            severity_sum=row.severity_sum,
            distinct_games=row.distinct_games,
            weakness_declared=row.weakness_declared,
            suppression_reason=row.suppression_reason,
        )
        for row in ranked
    ]
    due = [DueReviewItem(exercise_id=eid, due_at=due_at) for eid, due_at in scoped.due_reviews(user_id)]
    return PlayerModelResponse(
        enabled=True,
        longitudinal_consent=True,
        concepts=concepts,
        due_reviews=due,
    )


def record_saved_game_opportunities(
    db_path: Path,
    store: Any | None,
    *,
    user_id: str | None,
    game_id: str,
) -> int:
    """Record verified immediate-mate-defense opportunities for an opted-in account's saved game."""
    if store is None or not user_id or user_id.startswith("guest_"):
        return 0
    try:
        from chess_coach.ingest import IngestError, ingest_pgn
    except ModuleNotFoundError:
        return 0

    with closing(get_connection(db_path)) as conn:
        if get_user_by_id(conn, user_id) is None:
            return 0
        saved = get_game(conn, game_id, user_id=user_id, enforce_scope=True)
    if saved is None or saved.get("source") == "demo":
        return 0
    user_color = saved.get("user_color")
    if user_color not in ("white", "black"):
        return 0

    scoped = store.for_account(user_id)
    if not scoped.get_consent(user_id):
        return 0

    try:
        ingested = ingest_pgn(str(saved["pgn"]), is_ephemeral=False)
    except IngestError:
        logger.warning("Skipped longitudinal recording due to unsupported PGN")
        return 0

    recorded = 0
    for ply, history in enumerate(ingested.histories[:-1]):
        if history.current_position.turn.lower() != user_color:
            continue
        try:
            if scoped.record_mating_decision(
                player_id=user_id,
                game=ingested,
                ply=ply,
                longitudinal_consent=True,
                is_demo=False,
            ):
                recorded += 1
        except ValueError as exc:
            logger.warning("Skipped longitudinal decision (%s)", type(exc).__name__)
    return recorded
