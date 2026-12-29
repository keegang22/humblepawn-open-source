"""Local teaching text derived from board facts and ranked Stockfish evidence."""

from __future__ import annotations

from dataclasses import dataclass

import chess

from backend.app.analysis.dossier import HUMAN_BEST_WIN_PCT_TOLERANCE
from backend.app.schemas import CandidateLine, PositionDossier


@dataclass(frozen=True, slots=True)
class OrdinaryMoveFacts:
    intent_read: str
    concrete_punishment: str
    better_plan: str
    checklist_question: str
    lines: list[CandidateLine]


def ordinary_move_facts(
    dossier: PositionDossier, before: chess.Board, after: chess.Board, played: chess.Move,
) -> OrdinaryMoveFacts:
    best = next((line for line in dossier.candidate_lines if line.rank == 1), None)
    reply = next((line for line in dossier.refutation_lines if line.rank == 1), None)
    if best is None:
        raise ValueError("Ordinary move requires ranked Stockfish evidence")
    played_line = next((line for line in dossier.candidate_lines if line.first_move_uci == played.uci()), None)
    intent = [f"You played {dossier.played_san}."]
    if before.legal_moves.count() == 1:
        intent.append("It was the only legal move.")
    if before.is_castling(played):
        intent.append("Castling repositions the king and rook in one move.")
    if before.is_capture(played):
        captured = before.piece_at(played.to_square)
        piece = chess.piece_name(captured.piece_type) if captured else "pawn"
        intent.append(f"It captures a {piece}.")
    if played.promotion:
        intent.append(f"It promotes the pawn to a {chess.piece_name(played.promotion)}.")
    if after.is_checkmate():
        intent.append("It delivers checkmate.")
    elif after.is_check():
        intent.append("It gives check.")
    if played_line is best:
        intent.append("Stockfish ranked it first.")
    elif played_line is not None:
        intent.append(f"Stockfish ranked it {played_line.rank} among the searched moves.")
    if played_line is not None:
        intent.append(f"Its continuation starts with {' '.join(played_line.pv_san[:3])}.")
    intent.append(f"Stockfish's evaluation after the move corresponds to {dossier.win_pct_after:.1f}% on the Win% scale.")

    if reply is not None:
        opponent = "White" if dossier.mover == "black" else "Black"
        reply_text = f"Stockfish's main reply for {opponent} starts with {' '.join(reply.pv_san[:3])}."
    elif after.is_stalemate():
        reply_text = "The move ends the game in stalemate."
    elif after.is_checkmate():
        reply_text = "There is no legal reply to checkmate."
    else:
        reply_text = "Stockfish returned no reply line."

    alternatives = [
        line for line in dossier.candidate_lines
        if line.first_move_uci != played.uci()
        and best.win_pct - line.win_pct <= HUMAN_BEST_WIN_PCT_TOLERANCE
    ][:2]
    comparisons = [
        f"{line.first_move_san} is ranked {line.rank} ({line.win_pct:.1f}% on the Win% scale). "
        f"The line starts with {' '.join(line.pv_san[:3])}."
        for line in alternatives
    ]
    if not comparisons:
        comparisons.append(
            f"The search found no other candidate within {HUMAN_BEST_WIN_PCT_TOLERANCE:g} "
            "Win% points of its top move."
        )
    if dossier.maia_best_move_san is not None:
        comparisons.append(f"The local Maia-3 estimate favors {dossier.maia_best_move_san} for human play.")

    cited = [line for line in (played_line, *alternatives, reply) if line is not None]
    return OrdinaryMoveFacts(
        intent_read=" ".join(intent), concrete_punishment=reply_text,
        better_plan=" ".join(comparisons),
        checklist_question=(
            f"How would you respond to {reply.first_move_san}?"
            if reply else "What made this the final move?"
        ),
        lines=cited,
    )
