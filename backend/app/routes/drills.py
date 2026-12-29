"""Puzzle queue and engine-based grading."""

from __future__ import annotations

import asyncio
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
import chess

from backend.app.analysis.drill_answers import WIN_PCT_TOLERANCE, answer_snapshot, candidate_scores
from backend.app.analysis.repetition import memory, review, streak_tag
from backend.app.analysis.win_accuracy import engine_line_win_pct
from backend.app.db import (
    get_connection,
    get_critical_moment,
    get_drill,
    get_due_drills,
    get_game,
    get_queue_summary,
    record_review,
)
from backend.app.dependencies import _active_user_id
from backend.app.engines.stockfish_pool import (
    AnalysisProfile,
    InvalidMoveError,
    InvalidPositionError,
    StockfishPool,
    validate_fen,
    validate_move,
)
from backend.app.schemas import (
    DrillAttemptRequest,
    DrillAttemptResponse,
    DueDrillItem,
    DueDrillsResponse,
    Side,
)
from backend.app.services.common import _resolve_best_san, _utc_now

router = APIRouter()


@router.get("/api/drills/due", response_model=DueDrillsResponse)
def list_due_drills(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
) -> DueDrillsResponse:
    resolved_db: Path = request.app.state.db_path
    with closing(get_connection(resolved_db)) as conn:
        active_uid = _active_user_id(request, conn)
        now = _utc_now()
        rows = get_due_drills(conn, as_of_iso=now.isoformat(), limit=limit, user_id=active_uid)
        total_due, upcoming = get_queue_summary(conn, active_uid, now.isoformat())
        items: list[DueDrillItem] = []
        for row in rows:
            game_id = str(row["game_id"])
            ply = int(row["ply"])
            fen = str(row["fen"])
            board = chess.Board(fen)
            mover: Side = "white" if board.turn == chess.WHITE else "black"
            moment = get_critical_moment(conn, game_id, ply)
            game = get_game(conn, game_id, user_id=active_uid, enforce_scope=True)
            items.append(
                DueDrillItem(
                    drill_id=str(row["drill_id"]),
                    game_id=game_id,
                    ply=ply,
                    fen=fen,
                    best_uci=str(row["best_uci"]),
                    best_san=_resolve_best_san(fen, str(row["best_uci"])),
                    played_san=moment["played_san"] if moment else None,
                    mover=mover,
                    motif=row["motif"],
                    game_phase=moment["game_phase"] if moment else None,
                    opening_name=game["opening_name"] if game else None,
                    white=game["white"] if game else None,
                    black=game["black"] if game else None,
                    win_pct_drop=moment["win_pct_drop"] if moment else None,
                    stage=str(row["stage"]),
                    memory=memory(row["fsrs_card_json"], now),
                    next_due_at=str(row["next_due_at"]),
                    times_passed=int(row["times_passed"] or 0),
                    times_failed=int(row["times_failed"] or 0),
                )
            )
    return DueDrillsResponse(total_due=total_due, drills=items, next_review_at=upcoming)


@router.post("/api/drills/{drill_id}/attempt", response_model=DrillAttemptResponse)
async def submit_drill_attempt(
    request: Request,
    drill_id: str,
    payload: DrillAttemptRequest,
) -> DrillAttemptResponse:
    resolved_db: Path = request.app.state.db_path
    pool: StockfishPool = request.app.state.stockfish_pool

    with closing(get_connection(resolved_db)) as conn:
        active_uid = _active_user_id(request, conn)
        drill = get_drill(conn, drill_id, user_id=active_uid, enforce_scope=True)
        if drill is None:
            raise HTTPException(status_code=404, detail=f"Drill '{drill_id}' not found")
        if payload.expected_due_at is not None and payload.expected_due_at != str(drill["next_due_at"]):
            raise HTTPException(409, "This puzzle has already been updated. Refresh the queue.")
        moment = get_critical_moment(conn, str(drill["game_id"]), int(drill["ply"]))

    fen = str(drill["fen"])
    try:
        board = validate_fen(fen)
        submitted_move = validate_move(board, payload.move_uci)
    except (InvalidPositionError, InvalidMoveError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    submitted_uci = submitted_move.uci()
    submitted_san = board.san(submitted_move)
    best_uci = str(drill["best_uci"])
    best_san = _resolve_best_san(fen, best_uci)

    # A versioned card must be graded only against the answer set it was issued with.
    candidate_win_by_uci: dict[str, float] = {}
    snapshot = drill["answer_json"]
    if moment is not None:
        if ((moment["user_id"] or None) != active_uid or moment["is_seed"] or moment["is_ephemeral"]
                or moment["fen_before"] != fen or moment["best_uci"] != best_uci
                or moment["label"] not in ("mistake", "blunder")):
            raise HTTPException(409, "Puzzle changed. Refresh the queue.")
        try:
            if moment["dossier_json"]:
                candidate_win_by_uci = candidate_scores(moment)
        except ValueError:
            raise HTTPException(409, "Invalid puzzle evidence. Analyze the game again.") from None
    if snapshot is not None and (
        not moment or not moment["dossier_json"] or answer_snapshot(moment, candidate_win_by_uci) != snapshot
    ):
        raise HTTPException(409, "Puzzle changed. Refresh the queue.")

    if snapshot is None and submitted_uci != best_uci and (
        len(candidate_win_by_uci) < 2 or submitted_uci not in candidate_win_by_uci
    ):
        focused_profile = AnalysisProfile.focused_pass(
            depth=20,
            multipv=4,
            hash_mb=pool.hash_mb,
        )
        analysis = await asyncio.to_thread(pool.analyze_position, fen, focused_profile)
        pov = board.turn
        for line in analysis.lines:
            if line.pv:
                candidate_win_by_uci[line.pv[0]] = round(
                    engine_line_win_pct(line, pov), 4
                )

    win_loss_vs_best: float | None = None
    if submitted_uci == best_uci:
        passed = True
        win_loss_vs_best = 0.0
    elif candidate_win_by_uci:
        best_win = candidate_win_by_uci.get(
            best_uci, max(candidate_win_by_uci.values())
        )
        if submitted_uci in candidate_win_by_uci:
            win_loss_vs_best = round(
                max(0.0, best_win - candidate_win_by_uci[submitted_uci]), 4
            )
            passed = win_loss_vs_best <= WIN_PCT_TOLERANCE
        else:
            passed = False
    else:
        passed = False

    now = _utc_now()
    previous_stage = str(drill["stage"])
    # Grade move quality independently of recall. A revealed solution needs another review.
    recalled = passed and not payload.assisted
    new_stage = streak_tag(previous_stage, recalled)
    card = review(drill_id, drill["fsrs_card_json"], recalled, now)
    next_due_at = card.due.isoformat()
    times_passed = int(drill["times_passed"] or 0) + (1 if passed else 0)
    times_failed = int(drill["times_failed"] or 0) + (0 if passed else 1)

    with closing(get_connection(resolved_db)) as conn, conn:
        if not record_review(
            conn, drill, stage=new_stage, card_json=card.to_json(),
            due=next_due_at, passed=passed, user_id=active_uid,
            submitted_uci=submitted_uci, assisted=payload.assisted, reviewed_at=now.isoformat(),
        ):
            raise HTTPException(409, "This puzzle has already been updated. Refresh the queue.")

    return DrillAttemptResponse(
        drill_id=drill_id,
        passed=passed,
        rating="good" if recalled else "again",
        submitted_uci=submitted_uci,
        submitted_san=submitted_san,
        best_uci=best_uci,
        best_san=best_san,
        previous_stage=previous_stage,
        new_stage=new_stage,
        memory=memory(card.to_json(), now),
        next_due_at=next_due_at,
        times_passed=times_passed,
        times_failed=times_failed,
        win_pct_loss_vs_best=win_loss_vs_best,
    )
