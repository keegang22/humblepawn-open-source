"""Archive selection and local analysis, with optional verified explanations."""

from __future__ import annotations

from contextlib import closing
from typing import Literal

from backend.app.db import get_connection, get_critical_moments, get_game, get_game_analysis
from backend.app.dependencies import _scope_game_id_for_user
from backend.app.importers import (
    apply_range_spec,
    fetch_chesscom_games,
    fetch_games_for_scope,
    fetch_lichess_games,
    is_demo_game,
    save_imported_game,
)
from backend.app.schemas import (
    BatchImportCompleteEvent,
    BatchImportProgressEvent,
    BatchImportRequest,
    ImportedGame,
    PlatformScope,
    RangeSpec,
)
from backend.app.services.analysis import AnalysisContext, run_analysis
from backend.app.services.events import EmitEvent
from backend.app.services.explanations import CoachingContext, explain_one
from backend.app.services.saved_games import load_saved, select_saved


def _saved_batch(
    context: AnalysisContext, payload: BatchImportRequest, platform_scope: PlatformScope, range_spec: RangeSpec,
) -> list[ImportedGame]:
    with closing(get_connection(context.db_path)) as conn:
        rows = select_saved(conn, context.user_id, platform_scope, payload.time_controls,
                            range_spec.from_date, range_spec.to_date)
        games = [load_saved(conn, row["game_id"], context.user_id)
                 for row in apply_range_spec(rows, range_spec)[:payload.limit]]
    return [game for game in games if game is not None]


def run_batch(
    context: AnalysisContext, payload: BatchImportRequest, platform_scope: PlatformScope,
    chesscom_user: str, lichess_user: str, clean_username: str, range_spec: RangeSpec,
    coach: CoachingContext | None, emit: EmitEvent,
) -> None:
    emit(
        "batch_progress",
        BatchImportProgressEvent(
            stage="fetching",
            completed=0,
            total=range_spec.end if range_spec.mode in ("last_n", "first_n") else payload.limit,
            percent=0.0,
        ).model_dump(),
    )
    if payload.saved_only:
        fetched = _saved_batch(context, payload, platform_scope, range_spec)
    elif (
        platform_scope == "chesscom"
        and payload.range_spec is None
        and len(payload.time_controls) == 4
    ):
        fetched = fetch_chesscom_games(chesscom_user, limit=payload.limit)
    elif (
        platform_scope == "lichess"
        and payload.range_spec is None
        and len(payload.time_controls) == 4
    ):
        fetched = fetch_lichess_games(lichess_user, limit=payload.limit)
    else:
        fetched = fetch_games_for_scope(
            platform_scope=platform_scope,
            chesscom_username=chesscom_user or None,
            lichess_username=lichess_user or None,
            time_controls=payload.time_controls,
            range_spec=range_spec,
        )

    total = len(fetched)
    imported_count = 0
    analyzed_count = 0
    skipped_count = 0
    drills_enqueued = 0

    def progress(stage: Literal["skipped", "analyzing"], completed: int, game: ImportedGame) -> None:
        emit("batch_progress", BatchImportProgressEvent(
            stage=stage, completed=completed, total=total,
            percent=round(completed / total * 100.0, 1) if total else 100.0,
            current_game_id=game.game_id, current_game_label=f"{game.white} vs {game.black}",
            imported_count=imported_count, analyzed_count=analyzed_count, skipped_count=skipped_count,
        ).model_dump())

    for idx, raw in enumerate(fetched, start=1):
        # Saved games already carry their account-scoped ID.
        gid = raw.game_id if payload.saved_only else _scope_game_id_for_user(raw.game_id, context.user_id)
        game = raw.model_copy(update={"game_id": gid})
        if (not game.moves or is_demo_game(game) or game.source not in ("chesscom", "lichess")
                or (not payload.saved_only
                    and raw.game_id.startswith(("u_", "guest_", "temp_", "match_")))):
            skipped_count += 1
            progress("skipped", idx, game)
            continue

        with closing(get_connection(context.db_path)) as conn, conn:
            existing = get_game(conn, gid, user_id=context.user_id, enforce_scope=True)
            if existing is None:
                save_imported_game(conn, game, user_id=context.user_id)
                imported_count += 1
            elif any(existing[field] != getattr(game, field) for field in (
                "source", "pgn", "user_color", "white", "black", "result",
            )):
                raise ValueError("Saved game conflicts with the fetched game")
            already_analyzed = get_game_analysis(conn, gid) is not None

        if already_analyzed and coach is None:
            skipped_count += 1
            progress("skipped", idx, game)
            continue
        progress("analyzing", idx - 1, game)
        if not already_analyzed:
            drills_enqueued += run_analysis(context, game).drills_enqueued
        if coach is not None:
            with closing(get_connection(context.db_path)) as conn:
                moments = get_critical_moments(conn, gid)
            for moment in moments:
                reply = explain_one(coach, moment, refresh=False, endpoint="api.batch_import")
                if not reply.cached:
                    emit("moment_explained", {"event": "moment_explained", **reply.model_dump()})
        analyzed_count += 1
        progress("analyzing", idx, game)

    emit("complete", BatchImportCompleteEvent(
        source=platform_scope, username=clean_username, fetched_count=total,
        imported_count=imported_count, analyzed_count=analyzed_count,
        skipped_count=skipped_count, drills_enqueued=drills_enqueued,
    ).model_dump())
