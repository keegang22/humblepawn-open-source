"""Single two-pass analysis and dossier pipeline for saved games and Paste PGN."""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import chess

from backend.app.analysis.dossier import build_dossier_from_ply
from backend.app.analysis.drill_answers import answer_snapshot, candidate_scores
from backend.app.analysis.leaks import get_top_leak_descriptions
from backend.app.analysis.openings import classify_game_phase, identify_opening
from backend.app.analysis.repetition import new_card
from backend.app.analysis.win_accuracy import _extract_mainline, analyze_game_two_pass
from backend.app.db import (
    get_connection,
    get_critical_moments,
    get_game,
    remove_superseded_moments,
    upsert_critical_moment,
    upsert_drill,
    upsert_game_analysis,
)
from backend.app.engines.maia_client import MaiaAnalysis, MaiaClient
from backend.app.engines.maia_policy import HISTORY_FRAMES
from backend.app.engines.stockfish_pool import AnalysisProfile, StockfishPool
from backend.app.persistence.drills import bind_drill_answer, current_game_drills, lock_drill_game, retire_drill
from backend.app.schemas import (
    AnalyzeCompleteEvent,
    GameAnalysisResult,
    ImportedGame,
    PlySummary,
    PositionDossier,
)
from backend.app.services.common import _utc_now
from backend.app.services.player_model import record_saved_game_opportunities


@dataclass(frozen=True, slots=True)
class AnalysisContext:
    db_path: Path
    pool: StockfishPool
    maia: MaiaClient | None
    fast_profile: AnalysisProfile | None
    focused_profile: AnalysisProfile | None
    user_id: str | None
    user_elo: int
    player_model_store: Any | None = None


def _maia_histories(pgn: str) -> dict[str, chess.Board]:
    """Match the scorer's six-field FEN to a snapshot within this game only."""
    board, moves = _extract_mainline(pgn)
    snapshots = {}
    for move in moves:
        snapshots[board.fen()] = board.copy(stack=HISTORY_FRAMES - 1)
        board.push(move)
    return snapshots


def _build_records(
    game: ImportedGame, result: GameAnalysisResult, context: AnalysisContext, leaks: list[str],
    predictions: dict[str, MaiaAnalysis], histories: dict[str, chess.Board],
) -> tuple[dict[str, Any], dict[int, dict[str, Any]]]:
    clock_by_ply = {move.ply: move.clock_seconds for move in game.moves}
    opening_entry = identify_opening(game.pgn)
    win_pct_series: list[float] = []
    if result.plies:
        win_pct_series.append(round(result.plies[0].win_pct_white_before, 4))
        win_pct_series.extend(round(p.win_pct_white_after, 4) for p in result.plies)

    ply_summaries = [
        PlySummary(
            ply=p.ply,
            mover=p.mover,
            played_uci=p.played_uci,
            played_san=p.played_san,
            best_uci=p.best_uci,
            best_san=p.best_san,
            fen_before=p.fen_before,
            fen_after=p.fen_after,
            win_pct_white_before=round(p.win_pct_white_before, 4),
            win_pct_white_after=round(p.win_pct_white_after, 4),
            win_pct_before=round(p.win_pct_before, 4),
            win_pct_after=round(p.win_pct_after, 4),
            win_pct_drop=round(p.win_pct_drop, 4),
            accuracy_pct=round(p.accuracy_pct, 4),
            label=p.label,
            game_phase=classify_game_phase(p.fen_before),
            expected_points_loss=p.expected_points_loss,
            engine_entropy_bits=p.engine_entropy_bits,
            human_entropy_bits=p.human_entropy_bits,
            policy_kl_bits=p.policy_kl_bits,
            symbol=p.symbol,
            is_critical=p.is_critical,
            clock_seconds=clock_by_ply.get(p.ply),
        )
        for p in result.plies
    ]

    ply_map = {p.ply: p for p in result.plies}
    moments: dict[int, dict[str, Any]] = {}
    for cm in result.critical_moments:
        ply_eval = ply_map[cm.ply]
        clock_sec = clock_by_ply.get(cm.ply)
        dossier = build_dossier_from_ply(
            ply_eval,
            opening_entry=opening_entry,
            clock_seconds=clock_sec,
            user_elo=context.user_elo,
            maia_client=context.maia,
            maia_before=predictions.get(ply_eval.fen_before),
            history_board=histories[ply_eval.fen_before] if context.maia is not None else None,
            recurring_leaks=leaks,
        )
        moments[cm.ply] = {
            "game_id": game.game_id,
            "ply": cm.ply,
            "fen_before": ply_eval.fen_before,
            "fen_after": ply_eval.fen_after,
            "played_uci": ply_eval.played_uci,
            "played_san": ply_eval.played_san,
            "best_uci": ply_eval.best_uci,
            "best_san": ply_eval.best_san,
            "win_pct_before": round(ply_eval.win_pct_before, 4),
            "win_pct_after": round(ply_eval.win_pct_after, 4),
            "win_pct_drop": round(ply_eval.win_pct_drop, 4),
            "label": ply_eval.label,
            "game_phase": dossier.game_phase,
            "clock_seconds": clock_sec,
            "dossier_json": dossier.model_dump_json(),
            "coaching_json": None,
            "explanation_outcome": None,
            "explanation_reason": None,
            "explanation_model": None,
        }

    analysis_payload = {
        "game_id": game.game_id,
        "white_accuracy": (
            round(result.white_accuracy, 4) if result.white_accuracy is not None else None
        ),
        "black_accuracy": (
            round(result.black_accuracy, 4) if result.black_accuracy is not None else None
        ),
        "win_pcts_json": json.dumps(win_pct_series),
        "ply_summaries_json": json.dumps([ply.model_dump() for ply in ply_summaries]),
        "engine_version": result.engine_version,
        "analyzed_at": _utc_now().isoformat(),
    }
    return analysis_payload, moments


def _save_records(
    context: AnalysisContext, game: ImportedGame, result: GameAnalysisResult,
    analysis: dict[str, Any], moments: dict[int, dict[str, Any]],
) -> int:
    pending: dict[int, tuple[str, str]] = {}
    for cm in result.critical_moments:
        if cm.label not in ("mistake", "blunder") or (game.user_color and cm.mover != game.user_color):
            continue
        row = moments[cm.ply]
        dossier = PositionDossier.model_validate_json(row["dossier_json"])
        motif = (
            dossier.tactical_motifs[0].name if dossier.tactical_motifs
            else dossier.top_concepts[0] if dossier.top_concepts else dossier.game_phase
        )
        pending[cm.ply] = (answer_snapshot(row, candidate_scores(row)), motif)

    with closing(get_connection(context.db_path)) as conn, conn:
        lock_drill_game(conn, game.game_id)
        upsert_game_analysis(conn, analysis)
        saved = get_game(conn, game.game_id, user_id=context.user_id, enforce_scope=True)
        if saved is None or saved["pgn"] != game.pgn or saved["user_color"] != game.user_color:
            raise ValueError("Saved game changed during analysis")
        existing = {row["ply"]: row for row in get_critical_moments(conn, game.game_id)}
        if any((item["user_id"] or None) != context.user_id for item in existing.values()):
            raise ValueError("Critical moment ownership mismatch")

        for drill in current_game_drills(conn, game.game_id, context.user_id):
            ply = drill["ply"]
            previous = existing.get(ply)
            answer = drill["answer_json"]
            if (answer is None and previous and previous["dossier_json"]
                    and previous["fen_before"] == drill["fen"] and previous["best_uci"] == drill["best_uci"]):
                # A legacy card can keep its schedule only with matching historical evidence.
                try:
                    answer = answer_snapshot(previous, candidate_scores(previous))
                except ValueError:
                    answer = None
            if (ply in pending and previous and answer == pending[ply][0]
                    and previous["label"] in ("mistake", "blunder")
                    and drill["fen"] == moments[ply]["fen_before"]
                    and drill["best_uci"] == moments[ply]["best_uci"]):
                bind_drill_answer(conn, drill["drill_id"], *pending.pop(ply))
                continue
            reason = "superseded" if ply not in moments else "ineligible" if ply not in pending else "answer_changed"
            retire_drill(conn, drill["drill_id"], answer, analysis["analyzed_at"], reason)

        remove_superseded_moments(conn, game.game_id, existing.keys() - moments.keys(), context.user_id)
        for cm in result.critical_moments:
            row = moments[cm.ply]
            # A fresh analysis owns a new generation, even if its top move is unchanged.
            upsert_critical_moment(conn, {**row, "user_id": context.user_id})
            if cm.ply not in pending:
                continue
            answer, motif = pending[cm.ply]
            # Never reuse a retired ID, even when a future search returns to an older answer.
            drill_id = uuid4().hex
            upsert_drill(conn, {
                "drill_id": drill_id, "game_id": game.game_id, "ply": cm.ply,
                "fen": row["fen_before"], "best_uci": row["best_uci"], "motif": motif,
                "stage": "4h", "next_due_at": analysis["analyzed_at"],
                "fsrs_card_json": new_card(drill_id, datetime.fromisoformat(analysis["analyzed_at"])).to_json(),
                "times_passed": 0, "times_failed": 0, "user_id": context.user_id,
                "is_ephemeral": 0, "is_seed": 0,
            })
            bind_drill_answer(conn, drill_id, answer, motif)
    return len(pending)


def run_analysis(
    context: AnalysisContext, game: ImportedGame,
    ephemeral_entry: dict[str, Any] | None = None,
    progress: Callable[[str, int, int], None] | None = None,
) -> AnalyzeCompleteEvent:
    """Run on a worker thread. Build all dossiers before taking a write lock."""
    predictions: dict[str, MaiaAnalysis] = {}
    histories = _maia_histories(game.pgn) if context.maia is not None else {}

    def policy(fen: str) -> dict[str, float] | None:
        if context.maia is None:
            return None
        prediction = context.maia.analyze_position(histories[fen], self_elo=context.user_elo)
        if prediction is None:
            return None
        predictions[fen] = prediction
        return prediction.move_probabilities

    result = analyze_game_two_pass(
        game.pgn, context.pool, fast_profile=context.fast_profile,
        focused_profile=context.focused_profile, max_critical_moments=10,
        progress_callback=progress, human_policy=policy,
    )
    leaks: list[str] = []
    if ephemeral_entry is None:
        with closing(get_connection(context.db_path)) as conn:
            leaks = get_top_leak_descriptions(conn, limit=3, user_id=context.user_id)
    analysis, moments = _build_records(game, result, context, leaks, predictions, histories)
    if ephemeral_entry is None:
        drills = _save_records(context, game, result, analysis, moments)
        record_saved_game_opportunities(
            context.db_path,
            context.player_model_store,
            user_id=context.user_id,
            game_id=game.game_id,
        )
    else:
        ephemeral_entry.pop("ordinary_coaching", None)
        ephemeral_entry.update(analysis=analysis, critical_moments=moments)
        drills = 0
    return AnalyzeCompleteEvent(
        game_id=game.game_id, white_accuracy=analysis["white_accuracy"],
        black_accuracy=analysis["black_accuracy"], critical_moments_count=len(moments),
        drills_enqueued=drills, engine_version=result.engine_version,
    )
