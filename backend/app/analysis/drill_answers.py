"""The position and moves a saved puzzle accepts, independent of coaching text."""

from __future__ import annotations

import json
from typing import Any

import chess

from backend.app.schemas import PositionDossier

WIN_PCT_TOLERANCE = 3.0


def candidate_scores(moment: dict[str, Any]) -> dict[str, float]:
    dossier = PositionDossier.model_validate_json(moment["dossier_json"])
    if any(moment[key] != getattr(dossier, key) for key in (
        "ply", "fen_before", "played_uci", "best_uci", "label",
    )):
        raise ValueError("Puzzle and dossier disagree")
    board = chess.Board(dossier.fen_before)
    if (not board.is_valid() or board.turn != (dossier.mover == "white")
            or not board.parse_uci(dossier.best_uci) or not board.parse_uci(dossier.played_uci)):
        raise ValueError("Invalid puzzle position")
    scores = {}
    for line in dossier.candidate_lines:
        move = board.parse_uci(line.first_move_uci)
        if (not move or line.start_board != "before" or move.uci() in scores
                or board.san(move) != line.first_move_san
                or not line.pv_san or line.pv_san[0] != line.first_move_san):
            raise ValueError("Invalid puzzle candidate")
        scores[move.uci()] = line.win_pct
    if scores and next(iter(scores)) != dossier.best_uci:
        raise ValueError("Puzzle has no matching principal variation")
    return scores


def answer_snapshot(moment: dict[str, Any], scores: dict[str, float]) -> str:
    """Keep FSRS memory when scores move but the actual answer set stays the same."""
    best = moment["best_uci"]
    accepted = {best}
    for move, score in scores.items():
        if round(scores[best] - score, 4) <= WIN_PCT_TOLERANCE:
            accepted.add(move)
    return json.dumps({
        "fen": moment["fen_before"], "played": moment["played_uci"],
        "best": best, "accepted": sorted(accepted),
    }, sort_keys=True, separators=(",", ":"))
