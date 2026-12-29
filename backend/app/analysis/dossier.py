"""Assemble verified PositionDossiers combining Stockfish, Layer 3 motifs, and optional Maia-3."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

import chess

from backend.app.analysis.openings import (
    OpeningEntry,
    classify_game_phase,
    identify_opening,
    is_opening_book_position,
)
from backend.app.analysis.positional import (
    analyze_piece_tension,
    compute_positional_deltas,
    material_balance,
)
from backend.app.analysis.tactics import detect_move_motifs, is_passed_pawn
from backend.app.analysis.win_accuracy import engine_line_win_pct
from backend.app.engines.maia_client import MaiaAnalysis, MaiaClient
from backend.app.engines.maia_policy import HISTORY_FRAMES
from backend.app.schemas import (
    MAX_LINE_PLIES,
    CandidateLine,
    ClientMaiaCalibrationPayload,
    ClockBucket,
    EngineLine,
    GamePhase,
    MoveLabel,
    PlyEvaluation,
    PositionAnalysis,
    PositionDossier,
    PositionalDeltaReport,
    Side,
    SquareTension,
    TacticalMotif,
)

_PIECE_ORDER: tuple[chess.PieceType, ...] = (
    chess.KING,
    chess.QUEEN,
    chess.ROOK,
    chess.BISHOP,
    chess.KNIGHT,
    chess.PAWN,
)

_PIECE_ABBR: dict[chess.PieceType, str] = {
    chess.KING: "K",
    chess.QUEEN: "Q",
    chess.ROOK: "R",
    chess.BISHOP: "B",
    chess.KNIGHT: "N",
    chess.PAWN: "P",
}

_BISHOP_DIRS: tuple[tuple[int, int], ...] = ((1, 1), (1, -1), (-1, 1), (-1, -1))
HUMAN_BEST_WIN_PCT_TOLERANCE = 4.0
DEFAULT_CALIBRATION_ELO = 1500


def _side_name(color: chess.Color) -> Side:
    return "white" if color == chess.WHITE else "black"


def _clock_bucket(clock_seconds: float | None) -> ClockBucket:
    if clock_seconds is None:
        return "unknown"
    if clock_seconds < 30.0:
        return "time_trouble"
    if clock_seconds < 120.0:
        return "low"
    return "normal"


def build_piece_inventory(board: chess.Board) -> dict[str, list[str]]:
    """Build deterministic color-grouped piece inventories (e.g. White: ['Ke1', 'Rd1', ...])."""
    inventory: dict[str, list[str]] = {"white": [], "black": []}
    for color, key in ((chess.WHITE, "white"), (chess.BLACK, "black")):
        entries: list[str] = []
        for piece_type in _PIECE_ORDER:
            abbr = _PIECE_ABBR[piece_type]
            for sq in sorted(board.pieces(piece_type, color), key=chess.square_name):
                entries.append(f"{abbr}{chess.square_name(sq)}")
        inventory[key] = entries
    return inventory


def format_piece_inventory(inventory: dict[str, list[str]]) -> str:
    """Format color-grouped inventory as a compact single-line summary string."""
    white_str = ", ".join(inventory.get("white", [])) or "(none)"
    black_str = ", ".join(inventory.get("black", [])) or "(none)"
    return f"White: {white_str} | Black: {black_str}"


def translate_engine_lines(
    board: chess.Board,
    lines: Sequence[EngineLine],
    *,
    start_board: Literal["before", "after"],
    pov: chess.Color,
    max_plies: int = MAX_LINE_PLIES,
) -> list[CandidateLine]:
    """Translate Stockfish MultiPV lines into SAN capped strictly at max_plies."""
    cap = min(max_plies, MAX_LINE_PLIES)
    if cap <= 0:
        return []

    base_material = material_balance(board, pov)
    translated: list[CandidateLine] = []

    for rank_idx, line in enumerate(lines, start=1):
        if not line.pv:
            continue

        sim = board.copy(stack=False)
        pv_san: list[str] = []
        final_material = base_material

        for index, uci in enumerate(line.pv):
            try:
                move = chess.Move.from_uci(uci)
            except ValueError:
                break
            if move not in sim.legal_moves:
                break
            if index < cap:
                pv_san.append(sim.san(move))
            sim.push(move)
            if index + 1 == min(cap, len(line.pv)):
                final_material = material_balance(sim, pov)
        # A display cap must never turn a corrupt PV into a verified prefix.
        if len(sim.move_stack) != len(line.pv):
            continue

        material_delta_cp = round((final_material - base_material) * 100)
        win_pct = round(engine_line_win_pct(line, pov), 4)
        mate_in = line.mate_for(pov)

        translated.append(
            CandidateLine(
                rank=rank_idx,
                first_move_uci=line.pv[0],
                first_move_san=pv_san[0],
                pv_san=pv_san,
                win_pct=win_pct,
                mate_in=mate_in,
                material_delta_cp=material_delta_cp,
                start_board=start_board,
            )
        )

    return translated


def _diagonal_label(sq: chess.Square, df: int, dr: int) -> str:
    """Return canonical end-to-end diagonal name (e.g. 'a2-g8' or 'h2-b8')."""
    f, r = chess.square_file(sq), chess.square_rank(sq)
    f1, r1 = f, r
    while 0 <= f1 - df <= 7 and 0 <= r1 - dr <= 7:
        f1 -= df
        r1 -= dr
    f2, r2 = f, r
    while 0 <= f2 + df <= 7 and 0 <= r2 + dr <= 7:
        f2 += df
        r2 += dr
    end_a = chess.square_name(chess.square(f1, r1))
    end_b = chess.square_name(chess.square(f2, r2))
    return f"{end_a}-{end_b}"


def extract_negative_spatial_facts(
    board_after: chess.Board,
    contested_squares: Sequence[SquareTension],
) -> list[str]:
    """Extract deterministic negative spatial constraints (blocked diagonals, luft, pins, blockades)."""
    facts: list[str] = []

    # 1. King luft / escape squares on back rank
    for color in (chess.WHITE, chess.BLACK):
        king_sq = board_after.king(color)
        if king_sq is None:
            continue
        back_rank = 0 if color == chess.WHITE else 7
        if chess.square_rank(king_sq) != back_rank:
            continue
        forward_rank = 1 if color == chess.WHITE else 6
        kf = chess.square_file(king_sq)
        enemy = not color

        blocked: list[str] = []
        safe_escape: list[str] = []
        for adj_f in (kf - 1, kf, kf + 1):
            if not (0 <= adj_f <= 7):
                continue
            esc_sq = chess.square(adj_f, forward_rank)
            piece = board_after.piece_at(esc_sq)
            if piece is not None and piece.color == color:
                blocked.append(chess.square_name(esc_sq))
            elif piece is None and not board_after.attackers(enemy, esc_sq):
                safe_escape.append(chess.square_name(esc_sq))

        side_cap = _side_name(color).capitalize()
        king_name = chess.square_name(king_sq)
        if len(blocked) >= 2 and not safe_escape:
            facts.append(
                f"{side_cap} king on {king_name} has no luft ({', '.join(blocked)} occupied)."
            )
        elif safe_escape:
            plural = "squares" if len(safe_escape) > 1 else "square"
            facts.append(
                f"{side_cap} king on {king_name} has escape {plural} {', '.join(safe_escape)}."
            )

    # 2. Friendly pawns blocking bishop diagonals toward the enemy camp
    for color in (chess.WHITE, chess.BLACK):
        side_cap = _side_name(color).capitalize()
        direction = 1 if color == chess.WHITE else -1
        for bishop_sq in sorted(board_after.pieces(chess.BISHOP, color)):
            bf, br = chess.square_file(bishop_sq), chess.square_rank(bishop_sq)
            for df, dr in _BISHOP_DIRS:
                # Only report forward diagonals relevant to attacking reach
                if dr != direction:
                    continue
                f, r = bf + df, br + dr
                while 0 <= f <= 7 and 0 <= r <= 7:
                    cur_sq = chess.square(f, r)
                    blocker = board_after.piece_at(cur_sq)
                    if blocker is not None:
                        if blocker.color == color and blocker.piece_type == chess.PAWN:
                            diag = _diagonal_label(bishop_sq, df, dr)
                            facts.append(
                                f"{side_cap} pawn on {chess.square_name(cur_sq)} blocks the "
                                f"{diag} diagonal for {side_cap.lower()} bishop on "
                                f"{chess.square_name(bishop_sq)}."
                            )
                        break
                    f += df
                    r += dr

    # 3. Pinned pieces that cannot legally recapture on contested squares
    for tension in contested_squares:
        for pinned_desc in tension.pinned_non_recapturers:
            facts.append(
                f"{pinned_desc.capitalize()} is absolutely pinned and cannot legally recapture "
                f"on {tension.square}."
            )

    # 4. Blockaded passed pawns
    for color in (chess.WHITE, chess.BLACK):
        side_cap = _side_name(color).capitalize()
        direction = 1 if color == chess.WHITE else -1
        enemy = not color
        for pawn_sq in sorted(board_after.pieces(chess.PAWN, color)):
            r_idx = chess.square_rank(pawn_sq)
            if (color == chess.WHITE and r_idx < 3) or (color == chess.BLACK and r_idx > 4):
                continue
            if not is_passed_pawn(board_after, pawn_sq):
                continue
            stop_rank = r_idx + direction
            if not (0 <= stop_rank <= 7):
                continue
            stop_sq = chess.square(chess.square_file(pawn_sq), stop_rank)
            blocker = board_after.piece_at(stop_sq)
            if blocker is not None and blocker.color == enemy:
                blocker_name = chess.piece_name(blocker.piece_type)
                facts.append(
                    f"{side_cap} passed pawn on {chess.square_name(pawn_sq)} is blockaded by "
                    f"{_side_name(enemy)} {blocker_name} on {chess.square_name(stop_sq)}."
                )

    # Preserve order while deduplicating
    return list(dict.fromkeys(facts))


def prioritize_concepts(
    *,
    tactical_motifs: Sequence[TacticalMotif],
    positional_report: PositionalDeltaReport,
    board_after: chess.Board,
    mate_before: int | None,
    mate_after: int | None,
    best_move_motifs: Sequence[TacticalMotif] = (),
) -> list[str]:
    """Rank top 2-3 concepts strictly by urgency tier (max 3).

    Urgency order:
    1) forced_mate / missed_mate
    2) immediate material loss / hanging_piece
    3) concrete tactical motif (fork, pin, skewer, discovered_attack, double_check)
    4) king_safety collapse
    5) pawn_structure / outpost weakness
    6) development / mobility / space
    """
    candidates: list[tuple[int, int, str]] = []
    seen: set[str] = set()

    def _add(tier: int, sub_priority: int, concept: str) -> None:
        if concept not in seen:
            seen.add(concept)
            candidates.append((tier, sub_priority, concept))

    # Tier 1: forced_mate / missed_mate
    motif_names = {m.name for m in tactical_motifs}
    best_motif_names = {m.name for m in best_move_motifs}
    if "missed_mate" in motif_names:
        _add(1, 0, "missed_mate")
    if (
        "back_rank_mate" in motif_names
        or "smothered_mate" in motif_names
        or board_after.is_checkmate()
        or (mate_before is not None and mate_before != 0)
        or (mate_after is not None and mate_after != 0)
    ):
        _add(1, 1, "forced_mate")

    # Tier 2: immediate material loss / hanging_piece
    kept_names = {f.name: f for f in positional_report.factors}
    if "hanging_piece" in motif_names or any(t.is_hanging for t in positional_report.piece_tension):
        _add(2, 0, "hanging_piece")
    mat_factor = kept_names.get("material_balance")
    mat_vs_best = kept_names.get("material_vs_best")
    if (
        (mat_factor is not None and mat_factor.delta <= -1.0)
        or (mat_vs_best is not None and mat_vs_best.delta <= -1.0)
        or "sacrifice" in motif_names
    ):
        _add(2, 1, "immediate_material_loss")

    # Tier 3: concrete tactical motifs (on played move or missed from best move)
    for idx, tactical_name in enumerate(
        ("double_check", "fork", "discovered_attack", "pin", "skewer")
    ):
        if tactical_name in motif_names:
            _add(3, idx, tactical_name)
        elif tactical_name in best_motif_names:
            _add(3, idx + 10, f"missed_{tactical_name}")

    # Tier 4: king_safety collapse
    ks_factor = kept_names.get("king_safety")
    if ks_factor is not None and abs(ks_factor.delta) >= 0.5:
        _add(4, 0, "king_safety")

    # Tier 5: pawn_structure / outpost weakness
    if "pawn_structure" in kept_names or positional_report.pawn_structure_facts:
        _add(5, 0, "pawn_structure")
    if "knight_outposts" in kept_names or positional_report.outpost_facts:
        _add(5, 1, "knight_outposts")
    if "advanced_pawn" in motif_names or "promotion" in motif_names:
        _add(5, 2, "advanced_pawn" if "advanced_pawn" in motif_names else "promotion")

    # Tier 6: development / mobility / space / open files
    for idx, name in enumerate(
        ("development_lead", "open_files", "controlled_squares_space", "legal_move_mobility")
    ):
        if name in kept_names:
            _add(6, idx, name)

    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    return [concept for _, _, concept in candidates[:3]]


def _parse_legal_move(board: chess.Board, move: chess.Move | str) -> chess.Move:
    parsed = chess.Move.from_uci(move) if isinstance(move, str) else move
    if parsed not in board.legal_moves:
        raise ValueError(f"Illegal move {parsed.uci()} for FEN {board.fen()!r}")
    return parsed


def build_position_dossier(
    *,
    board_before: chess.Board,
    played_move: chess.Move | str,
    ply: int,
    win_pct_before: float,
    win_pct_after: float,
    label: MoveLabel,
    best_move: chess.Move | str | None = None,
    eval_before: PositionAnalysis | None = None,
    eval_after: PositionAnalysis | None = None,
    game_phase: GamePhase | None = None,
    opening_entry: OpeningEntry | None = None,
    opening_eco: str | None = None,
    opening_name: str | None = None,
    is_book_position: bool | None = None,
    clock_seconds: float | None = None,
    user_elo: int | None = None,
    opponent_elo: int | None = None,
    maia_client: MaiaClient | None = None,
    maia_before: MaiaAnalysis | None = None,
    maia_best_move_uci: str | None = None,
    maia_best_move_san: str | None = None,
    practical_trap_score: float | None = None,
    human_best_move_uci: str | None = None,
    human_best_move_san: str | None = None,
    human_best_move_prob: float | None = None,
    best_move_human_prob: float | None = None,
    recurring_leaks: Sequence[str] | None = None,
) -> PositionDossier:
    """Build a fully grounded, Sign-Agreement-filtered PositionDossier for a critical moment."""
    mover = board_before.turn
    played = _parse_legal_move(board_before, played_move)

    if best_move is not None:
        best = _parse_legal_move(board_before, best_move)
    elif eval_before is not None and eval_before.lines and eval_before.lines[0].pv:
        best = _parse_legal_move(board_before, eval_before.lines[0].pv[0])
    else:
        best = played

    board_after = board_before.copy(stack=HISTORY_FRAMES - 1)
    board_after.push(played)

    for evaluation, board in ((eval_before, board_before), (eval_after, board_after)):
        if evaluation is not None and chess.Board(evaluation.fen).fen() != board.fen():
            raise ValueError("Engine analysis belongs to another board")

    played_san = board_before.san(played)
    best_san = board_before.san(best)
    phase = game_phase if game_phase is not None else classify_game_phase(board_before)

    position_book_entry = identify_opening(board_before)
    resolved_eco = (
        opening_eco
        if opening_eco is not None
        else (
            opening_entry.eco
            if opening_entry is not None
            else (position_book_entry.eco if position_book_entry is not None else None)
        )
    )
    resolved_name = (
        opening_name
        if opening_name is not None
        else (
            opening_entry.name
            if opening_entry is not None
            else (position_book_entry.name if position_book_entry is not None else None)
        )
    )
    resolved_is_book = (
        is_book_position
        if is_book_position is not None
        else is_opening_book_position(board_before)
    )

    mate_before = (
        eval_before.lines[0].mate_for(mover)
        if eval_before is not None and eval_before.lines
        else None
    )
    mate_after = (
        eval_after.lines[0].mate_for(mover)
        if eval_after is not None and eval_after.lines
        else None
    )
    pv_for_sac = (
        eval_before.lines[0].pv
        if eval_before is not None and eval_before.lines and eval_before.lines[0].pv
        and eval_before.lines[0].pv[0] == played.uci()
        else (
            [played.uci(), *eval_after.lines[0].pv]
            if eval_after is not None and eval_after.lines
            else None
        )
    )

    tactical_motifs = detect_move_motifs(
        board_before,
        played,
        pv_uci=pv_for_sac,
        win_pct_before=win_pct_before,
        win_pct_after=win_pct_after,
        mate_before=mate_before,
        mate_after=mate_after,
    )
    best_move_motifs = (
        detect_move_motifs(board_before, best, mate_before=mate_before)
        if best != played
        else []
    )

    positional_report = compute_positional_deltas(
        board_before,
        played,
        best_move=best,
        game_phase=phase,
        win_pct_before=win_pct_before,
        win_pct_after=win_pct_after,
    )

    before_inventory = build_piece_inventory(board_before)
    after_inventory = build_piece_inventory(board_after)

    contested_squares = list(positional_report.piece_tension)
    if best != played and board_before.piece_at(best.to_square) is not None:
        # Expose hanging enemy targets missed on best_move only if that exact piece stayed on the square
        existing_sqs = {t.square for t in contested_squares}
        for tension in analyze_piece_tension(board_before):
            sq = chess.parse_square(tension.square)
            if (
                tension.is_hanging
                and tension.square not in existing_sqs
                and board_after.piece_at(sq) == board_before.piece_at(sq)
            ):
                contested_squares.append(tension)
                existing_sqs.add(tension.square)

    candidate_lines = (
        translate_engine_lines(
            board_before,
            eval_before.lines,
            start_board="before",
            pov=mover,
            max_plies=MAX_LINE_PLIES,
        )
        if eval_before is not None
        else []
    )
    refutation_lines = (
        translate_engine_lines(
            board_after,
            eval_after.lines,
            start_board="after",
            pov=not mover,
            max_plies=MAX_LINE_PLIES,
        )
        if eval_after is not None
        else []
    )

    negative_spatial_facts = extract_negative_spatial_facts(board_after, contested_squares)
    top_concepts = prioritize_concepts(
        tactical_motifs=tactical_motifs,
        positional_report=positional_report,
        board_after=board_after,
        mate_before=mate_before,
        mate_after=mate_after,
        best_move_motifs=best_move_motifs,
    )

    # Layer 2 (Maia-3) calibration — STRICTLY gated off on opening book positions.
    resolved_maia_uci = maia_best_move_uci
    resolved_maia_san = maia_best_move_san
    resolved_trap_score = practical_trap_score
    resolved_human_uci = human_best_move_uci
    resolved_human_san = human_best_move_san
    resolved_human_prob = human_best_move_prob
    resolved_best_prob = best_move_human_prob

    if resolved_is_book:
        resolved_maia_uci = None
        resolved_maia_san = None
        resolved_trap_score = None
        resolved_human_uci = None
        resolved_human_san = None
        resolved_human_prob = None
        resolved_best_prob = None
    elif maia_client is not None:
        mover_elo = user_elo if user_elo is not None else DEFAULT_CALIBRATION_ELO
        oppo_elo = opponent_elo if opponent_elo is not None else mover_elo

        need_before = (
            resolved_maia_uci is None
            or resolved_human_uci is None
            or resolved_human_prob is None
            or resolved_best_prob is None
        )
        if need_before:
            maia_before = maia_before or maia_client.analyze_position(
                board_before,
                self_elo=mover_elo,
                oppo_elo=oppo_elo,
                is_book_position=False,
            )
            if maia_before is not None and maia_before.top_moves:
                if resolved_maia_uci is None:
                    resolved_maia_uci = maia_before.top_moves[0].uci
                    resolved_maia_san = maia_before.top_moves[0].san

                best_prob = maia_before.probability_of(best.uci())
                if resolved_best_prob is None and best_prob is not None:
                    resolved_best_prob = round(best_prob, 4)

                if resolved_human_uci is None:
                    if candidate_lines:
                        best_line = next(
                            (line for line in candidate_lines if line.first_move_uci == best.uci()),
                            candidate_lines[0],
                        )
                        best_win_pct = best_line.win_pct
                        # Pick the highest-frequency human move within tolerance of Stockfish #1 Win%.
                        eligible = [
                            line
                            for line in candidate_lines
                            if (best_win_pct - line.win_pct) <= HUMAN_BEST_WIN_PCT_TOLERANCE
                        ]
                        scored_candidates: list[tuple[float, float, int, CandidateLine]] = []
                        for line in eligible:
                            prob = maia_before.probability_of(line.first_move_uci)
                            if prob is not None:
                                scored_candidates.append(
                                    (prob, line.win_pct, -line.rank, line)
                                )
                        if scored_candidates:
                            scored_candidates.sort(
                                key=lambda item: (item[0], item[1], item[2]),
                                reverse=True,
                            )
                            chosen_prob, _, _, chosen_line = scored_candidates[0]
                            resolved_human_uci = chosen_line.first_move_uci
                            resolved_human_san = chosen_line.first_move_san
                            resolved_human_prob = round(chosen_prob, 4)
                    elif best_prob is not None:
                        resolved_human_uci = best.uci()
                        resolved_human_san = best_san
                        resolved_human_prob = round(best_prob, 4)

        if (
            resolved_trap_score is None
            and refutation_lines
            and not board_after.is_game_over(claim_draw=False)
        ):
            maia_after = maia_client.analyze_position(
                board_after,
                self_elo=oppo_elo,
                oppo_elo=mover_elo,
                is_book_position=False,
            )
            if maia_after is not None:
                ref_uci = refutation_lines[0].first_move_uci
                trap_prob = maia_after.probability_of(ref_uci)
                if trap_prob is not None:
                    resolved_trap_score = round(trap_prob, 4)

    win_pct_drop = round(max(0.0, win_pct_before - win_pct_after), 4)

    return PositionDossier(
        fen_before=board_before.fen(),
        fen_after=board_after.fen(),
        mover=_side_name(mover),
        ply=ply,
        played_uci=played.uci(),
        played_san=played_san,
        best_uci=best.uci(),
        best_san=best_san,
        win_pct_before=round(win_pct_before, 4),
        win_pct_after=round(win_pct_after, 4),
        win_pct_drop=win_pct_drop,
        label=label,
        game_phase=phase,
        is_book_position=resolved_is_book,
        opening_eco=resolved_eco,
        opening_name=resolved_name,
        clock_seconds=clock_seconds,
        clock_bucket=_clock_bucket(clock_seconds),
        user_elo=user_elo,
        board_before_inventory=before_inventory,
        board_after_inventory=after_inventory,
        board_before_summary=format_piece_inventory(before_inventory),
        board_after_summary=format_piece_inventory(after_inventory),
        contested_squares=contested_squares,
        tactical_motifs=tactical_motifs,
        positional_factors=positional_report.factors,
        suppressed_positional_factors=positional_report.suppressed_factors,
        suppressed_factors_count=positional_report.suppressed_factors_count,
        top_concepts=top_concepts,
        negative_spatial_facts=negative_spatial_facts,
        candidate_lines=candidate_lines,
        refutation_lines=refutation_lines,
        maia_best_move_uci=resolved_maia_uci,
        maia_best_move_san=resolved_maia_san,
        practical_trap_score=resolved_trap_score,
        human_best_move_uci=resolved_human_uci,
        human_best_move_san=resolved_human_san,
        human_best_move_prob=resolved_human_prob,
        best_move_human_prob=resolved_best_prob,
        recurring_leaks=list(recurring_leaks)[:3] if recurring_leaks else [],
    )


def build_dossier_from_ply(
    ply_eval: PlyEvaluation,
    *,
    history_board: chess.Board | None = None,
    opening_entry: OpeningEntry | None = None,
    clock_seconds: float | None = None,
    user_elo: int | None = None,
    opponent_elo: int | None = None,
    maia_client: MaiaClient | None = None,
    maia_before: MaiaAnalysis | None = None,
    recurring_leaks: Sequence[str] | None = None,
) -> PositionDossier:
    """Convenience wrapper building a PositionDossier directly from a Layer-1 PlyEvaluation."""
    board_before = chess.Board(ply_eval.fen_before)
    if history_board is not None:
        if history_board.fen() != board_before.fen():
            raise ValueError("Maia history does not match the analyzed ply")
        board_before = history_board
    return build_position_dossier(
        board_before=board_before,
        played_move=ply_eval.played_uci,
        best_move=ply_eval.best_uci,
        ply=ply_eval.ply,
        win_pct_before=ply_eval.win_pct_before,
        win_pct_after=ply_eval.win_pct_after,
        label=ply_eval.label,
        eval_before=ply_eval.eval_before,
        eval_after=ply_eval.eval_after,
        opening_entry=opening_entry,
        clock_seconds=clock_seconds,
        user_elo=user_elo,
        opponent_elo=opponent_elo,
        maia_client=maia_client,
        maia_before=maia_before,
        recurring_leaks=recurring_leaks,
    )


def apply_client_maia_calibration(
    dossier: PositionDossier,
    calibration: ClientMaiaCalibrationPayload | None,
    *,
    allow_book: bool = False,
) -> tuple[PositionDossier, bool]:
    """Validate and overlay client-computed Maia-3 fields strictly in-memory for AI coaching.

    Never overwrites Stockfish evaluations, moves, or existing server Maia fields, and
    never trusts client-supplied SAN strings (recomputed deterministically via python-chess).
    """
    if calibration is None or (dossier.is_book_position and not allow_book):
        return dossier, False

    try:
        board_before = chess.Board(dossier.fen_before)
        board_after = chess.Board(dossier.fen_after)
    except ValueError:
        return dossier, False

    updates: dict[str, object] = {}

    if dossier.maia_best_move_uci is None and calibration.maia_best_move_uci is not None:
        try:
            mv = chess.Move.from_uci(calibration.maia_best_move_uci)
        except ValueError:
            mv = None
        if mv is not None and mv in board_before.legal_moves:
            updates["maia_best_move_uci"] = mv.uci()
            updates["maia_best_move_san"] = board_before.san(mv)

    if dossier.best_move_human_prob is None and calibration.best_move_human_prob is not None:
        updates["best_move_human_prob"] = round(float(calibration.best_move_human_prob), 4)

    if dossier.human_best_move_uci is None and calibration.human_best_move_uci is not None:
        try:
            hmv = chess.Move.from_uci(calibration.human_best_move_uci)
        except ValueError:
            hmv = None
        if hmv is not None and hmv in board_before.legal_moves:
            uci = hmv.uci()
            san = board_before.san(hmv)
            allowed = True
            if dossier.candidate_lines:
                best_line = next(
                    (line for line in dossier.candidate_lines if line.first_move_uci == dossier.best_uci),
                    dossier.candidate_lines[0],
                )
                matched = next(
                    (line for line in dossier.candidate_lines if line.first_move_uci == uci),
                    None,
                )
                if matched is None or (best_line.win_pct - matched.win_pct) > HUMAN_BEST_WIN_PCT_TOLERANCE:
                    allowed = False
            if allowed:
                updates["human_best_move_uci"] = uci
                updates["human_best_move_san"] = san
                if dossier.human_best_move_prob is None and calibration.human_best_move_prob is not None:
                    updates["human_best_move_prob"] = round(float(calibration.human_best_move_prob), 4)

    if (
        dossier.practical_trap_score is None
        and calibration.practical_trap_score is not None
        and dossier.refutation_lines
        and not board_after.is_game_over(claim_draw=False)
    ):
        updates["practical_trap_score"] = round(float(calibration.practical_trap_score), 4)

    if not updates:
        return dossier, False
    return dossier.model_copy(update=updates), True
