"""Two-pass Stockfish analysis funnel, Lichess Win%/Accuracy% math, and regret-based move grading."""

from __future__ import annotations

import io
import math
from collections.abc import Callable, Sequence

import chess
import chess.pgn

from backend.app.analysis.critical import select_critical_moments
from backend.app.analysis.information import policy_information
from backend.app.analysis.regret import expected_points_loss, expected_score, grade_loss
from backend.app.engines.stockfish_pool import (
    AnalysisProfile,
    EngineLine,
    PositionAnalysis,
    StockfishPool,
    validate_fen,
    validate_move,
)
from backend.app.schemas import (
    GameAnalysisResult,
    MoveClassification,
    MoveLabel,
    PlyEvaluation,
)

PIECE_PAWN_VALUES: dict[chess.PieceType, int] = {
    chess.PAWN: 1,
    chess.KNIGHT: 3,
    chess.BISHOP: 3,
    chess.ROOK: 5,
    chess.QUEEN: 9,
    chess.KING: 0,
}


def cp_to_win_pct(
    cp: int | None,
    mate_in: int | None = None,
    *,
    mate_winner_is_pov: bool | None = None,
) -> float:
    """Lichess Win% formula from centipawns or forced mate distance."""
    if mate_in is not None:
        if mate_in > 0:
            return 100.0
        if mate_in < 0:
            return 0.0
        return 100.0 if mate_winner_is_pov is True else 0.0

    if cp is None:
        raise ValueError("Either cp or mate_in must be provided")

    # Clamp exponent to avoid math.exp overflow on extreme centipawn scores.
    exponent = max(-500.0, min(500.0, -0.00368208 * cp))
    win_pct = 50.0 + 50.0 * (2.0 / (1.0 + math.exp(exponent)) - 1.0)
    return max(0.0, min(100.0, win_pct))


def engine_line_win_pct(line: EngineLine, pov: chess.Color) -> float:
    """Compute Win% for an EngineLine from the given side's perspective."""
    return cp_to_win_pct(
        line.cp_for(pov),
        line.mate_for(pov),
        mate_winner_is_pov=line.is_mate_win_for(pov),
    )


def move_accuracy_pct(win_before: float, win_after: float) -> float:
    """Lichess Accuracy% formula from mover POV Win% before and after the move."""
    loss = max(0.0, win_before - win_after)
    raw = 103.1668 * math.exp(-0.04354 * loss) - 3.1669
    return max(0.0, min(100.0, raw))


def _population_std(values: Sequence[float]) -> float:
    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    variance = sum((v - mean) ** 2 for v in values) / len(values)
    return math.sqrt(variance)


def _harmonic_mean(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    if any(v <= 0.0 for v in values):
        return 0.0
    return len(values) / sum(1.0 / v for v in values)


def compute_game_accuracy(
    win_pcts_white: Sequence[float],
    move_accuracies_white: Sequence[float],
    move_accuracies_black: Sequence[float],
    *,
    starts_white: bool = True,
) -> tuple[float | None, float | None]:
    """Compute White and Black game accuracy via volatility-weighted + harmonic mean.

    win_pcts_white contains P + 1 Win% values (initial position + after each ply).
    Window size = clamp(total_plies // 10, 2, 8); window std dev clamped to [0.5, 12.0].
    """
    total_plies = max(0, len(win_pcts_white) - 1)
    if total_plies == 0:
        return None, None

    window_size = max(2, min(8, total_plies // 10))
    effective_w = min(window_size, len(win_pcts_white))

    white_weights: list[float] = []
    black_weights: list[float] = []

    for ply_idx in range(total_plies):
        # Right-align early plies so every window spans effective_w evaluations.
        end = min(len(win_pcts_white), max(effective_w, ply_idx + 2))
        start = max(0, end - effective_w)
        std = _population_std(win_pcts_white[start:end])
        weight = max(0.5, min(12.0, std))
        if (ply_idx % 2 == 0) == starts_white:
            white_weights.append(weight)
        else:
            black_weights.append(weight)

    white_acc = _player_accuracy(move_accuracies_white, white_weights)
    black_acc = _player_accuracy(move_accuracies_black, black_weights)
    return white_acc, black_acc


def _player_accuracy(
    accuracies: Sequence[float],
    weights: Sequence[float],
) -> float | None:
    if not accuracies:
        return None
    if len(accuracies) != len(weights):
        raise ValueError("Move accuracies and volatility weights must align in length")
    total_weight = sum(weights)
    vol_weighted_mean = (
        sum(acc * w for acc, w in zip(accuracies, weights)) / total_weight
        if total_weight > 0
        else sum(accuracies) / len(accuracies)
    )
    harm_mean = _harmonic_mean(accuracies)
    return max(0.0, min(100.0, 0.5 * (vol_weighted_mean + harm_mean)))


def material_balance_pawns(board: chess.Board, pov: chess.Color) -> int:
    """Return non-king material balance in pawn units from pov's perspective."""
    total = 0
    for piece_type, value in PIECE_PAWN_VALUES.items():
        if value == 0:
            continue
        mine = len(board.pieces(piece_type, pov))
        theirs = len(board.pieces(piece_type, not pov))
        total += (mine - theirs) * value
    return total


def is_material_sacrifice_in_pv(
    board_before: chess.Board,
    mover: chess.Color,
    pv_uci: Sequence[str],
    *,
    max_plies: int = 7,
    min_pawns: int = 2,
) -> bool:
    """Check if PV sacrifices >= min_pawns and stays down material across up to 7 plies."""
    if not pv_uci:
        return False

    sim = board_before.copy(stack=False)
    base_material = material_balance_pawns(sim, mover)
    deltas: list[int] = []

    for uci in pv_uci[:max_plies]:
        try:
            move = validate_move(sim, uci)
        except ValueError:
            break
        sim.push(move)
        deltas.append(material_balance_pawns(sim, mover) - base_material)

    if not deltas:
        return False

    # Sacrifice must materialize on the move itself, opponent's reply, or immediate follow-up.
    sac_index: int | None = None
    for idx in range(min(3, len(deltas))):
        if deltas[idx] <= -min_pawns:
            sac_index = idx
            break

    if sac_index is None:
        return False

    return all(delta < 0 for delta in deltas[sac_index:])


def _label_symbol(label: MoveLabel) -> str:
    return {
        "brilliant": "!!",
        "great": "!",
        "best": "",
        "good": "",
        "inaccuracy": "?!",
        "mistake": "?",
        "blunder": "??",
    }[label]


def classify_move(
    board_before: chess.Board,
    played_move: chess.Move,
    eval_before: PositionAnalysis,
    eval_after: PositionAnalysis,
    *,
    previous_capture_square: chess.Square | None = None,
) -> MoveClassification:
    """Grade expected-point regret while retaining V1 practical losses and tactical awards."""
    if not eval_before.lines or not eval_after.lines:
        raise ValueError("Both eval_before and eval_after must contain at least one line")

    mover = board_before.turn
    line1 = eval_before.lines[0]
    after_line1 = eval_after.lines[0]

    win_before = engine_line_win_pct(line1, mover)
    win_after = engine_line_win_pct(after_line1, mover)
    win_loss = max(0.0, win_before - win_after)
    accuracy = move_accuracy_pct(win_before, win_after)

    legal_count = board_before.legal_moves.count()
    best_uci = line1.pv[0] if line1.pv else played_move.uci()
    is_best_move = played_move.uci() == best_uci

    if legal_count == 1:
        return MoveClassification(
            label="best",
            symbol="",
            win_pct_before=win_before,
            win_pct_after=win_after,
            win_pct_loss=0.0,
            accuracy_pct=100.0,
            is_best_move=True,
            reason="Forced single legal move",
        )

    if is_best_move and len(eval_before.lines) >= 2:
        line2 = eval_before.lines[1]
        line1_win = engine_line_win_pct(line1, mover)
        line2_win = engine_line_win_pct(line2, mover)
        gap = line1_win - line2_win

        # Brilliant (!!): >=10 Win% over #2, stays >=50% Win%, sacrifices >=2 pawns across PV
        if gap >= 10.0 and line1_win >= 50.0 and win_after >= 50.0:
            pv_for_sac = line1.pv if len(line1.pv) >= 2 else [played_move.uci(), *after_line1.pv]
            if is_material_sacrifice_in_pv(board_before, mover, pv_for_sac, max_plies=7, min_pawns=2):
                return MoveClassification(
                    label="brilliant",
                    symbol="!!",
                    win_pct_before=win_before,
                    win_pct_after=win_after,
                    win_pct_loss=win_loss,
                    accuracy_pct=accuracy,
                    is_best_move=True,
                    is_sacrifice=True,
                    reason=(
                        f"Sacrifices >=2 pawns while staying >=50% Win% "
                        f"(+{gap:.1f}% over 2nd best)"
                    ),
                )

        # Great (!): >=20 Win% over #2, non-decided (#2 <70, #1 >=30), non-recapture, >=3 legal moves
        is_recapture = (
            previous_capture_square is not None
            and played_move.to_square == previous_capture_square
        )
        if (
            gap >= 20.0
            and line2_win < 70.0
            and line1_win >= 30.0
            and legal_count >= 3
            and not is_recapture
        ):
            return MoveClassification(
                label="great",
                symbol="!",
                win_pct_before=win_before,
                win_pct_after=win_after,
                win_pct_loss=win_loss,
                accuracy_pct=accuracy,
                is_best_move=True,
                reason=f"Only winning/saving move (+{gap:.1f}% Win% over 2nd best)",
            )

    # Root and reply searches can disagree even on the same move. Following
    # the best line incurs zero regret. Keep the empirical human-loss band
    # when engine WDL has saturated (for example in a lost but tricky ending).
    regret = 0.0 if is_best_move else expected_points_loss(
        expected_score(line1, mover, win_pct=win_before),
        expected_score(after_line1, mover, win_pct=win_after),
    )
    practical_loss = 0.0 if is_best_move else win_loss / 100
    label = grade_loss(max(regret, practical_loss))
    reason = f"Expected points lost {regret:.3f}, Win% loss {win_loss:.1f} points"

    mate_before = line1.mate_for(mover)
    mate_after = after_line1.mate_for(mover)
    allowed_forced_mate = (
        (mate_before is None or mate_before > 0)
        and (
            (mate_after is not None and mate_after < 0)
            or after_line1.is_mate_win_for(not mover)
        )
    )
    if not is_best_move and allowed_forced_mate and label in ("best", "good"):
        label = "inaccuracy"
        reason = "Allowed forced mate where none existed"

    return MoveClassification(
        label=label,
        symbol=_label_symbol(label),
        win_pct_before=win_before,
        win_pct_after=win_after,
        win_pct_loss=win_loss,
        accuracy_pct=accuracy,
        is_best_move=is_best_move,
        expected_points_loss=regret,
        reason=reason,
    )


def _extract_mainline(pgn_text: str) -> tuple[chess.Board, list[chess.Move]]:
    if not pgn_text or not pgn_text.strip():
        raise ValueError("PGN text must not be empty")
    game = chess.pgn.read_game(io.StringIO(pgn_text))
    if game is None:
        raise ValueError("Could not parse PGN string")
    board = game.board()
    validate_fen(board.fen())
    moves: list[chess.Move] = []
    for move in game.mainline_moves():
        validated = validate_move(board, move)
        moves.append(validated)
        board.push(validated)
    return game.board(), moves


def analyze_game_two_pass(
    pgn_text: str,
    pool: StockfishPool,
    *,
    fast_profile: AnalysisProfile | None = None,
    focused_profile: AnalysisProfile | None = None,
    max_critical_moments: int = 10,
    human_policy: Callable[[str], dict[str, float] | None] | None = None,
    progress_callback: Callable[[str, int, int], None] | None = None,
) -> GameAnalysisResult:
    """Run Pass 1 (Fast) on all plies, select critical moments, then run Pass 2 (Focused)."""
    start_board, moves = _extract_mainline(pgn_text)
    if not moves:
        return GameAnalysisResult(
            plies=[],
            critical_moments=[],
            white_accuracy=None,
            black_accuracy=None,
            engine_version=pool.engine_version,
            fast_cache_hits=0,
            fast_cache_misses=0,
            focused_cache_hits=0,
            focused_cache_misses=0,
        )

    fast = fast_profile or AnalysisProfile.fast_pass(hash_mb=pool.hash_mb)
    focused = focused_profile or AnalysisProfile.focused_pass(hash_mb=pool.hash_mb)

    boards: list[chess.Board] = [start_board.copy(stack=False)]
    sans: list[str] = []
    prev_capture_squares: list[chess.Square | None] = []
    last_capture_sq: chess.Square | None = None

    cursor = start_board.copy(stack=False)
    for move in moves:
        prev_capture_squares.append(last_capture_sq)
        sans.append(cursor.san(move))
        is_cap = cursor.is_capture(move)
        cursor.push(move)
        boards.append(cursor.copy(stack=False))
        last_capture_sq = move.to_square if is_cap else None

    fens = [b.fen() for b in boards]

    # Pass 1: Fast scan across every position
    hits_before = pool.cache_hits
    misses_before = pool.cache_misses
    fast_results = pool.analyze_positions(
        fens,
        fast,
        progress_callback=(
            (lambda done, total: progress_callback("fast_pass_progress", done, total))
            if progress_callback is not None
            else None
        ),
    )
    fast_hits = pool.cache_hits - hits_before
    fast_misses = pool.cache_misses - misses_before

    eval_by_fen: dict[str, PositionAnalysis] = {
        fen: res for fen, res in zip(fens, fast_results)
    }

    preliminary = _score_all_plies(
        boards=boards,
        moves=moves,
        sans=sans,
        prev_capture_squares=prev_capture_squares,
        eval_by_fen=eval_by_fen,
        critical_plies=set(),
    )
    selected_prelim = select_critical_moments(
        preliminary,
        # Compare the first runner-up at the same depth and MultiPV as the
        # last available coaching slot. Never expand the paid coaching budget.
        max_moments=max_critical_moments + 1 if max_critical_moments > 0 else 0,
        include_search_swings=True,
    )
    critical_ply_set = {m.ply for m in selected_prelim}

    # Pass 2: Focused MultiPV=4 pass on before/after FENs of selected critical moments
    focused_fens: list[str] = []
    for ply in sorted(critical_ply_set):
        focused_fens.append(fens[ply - 1])
        focused_fens.append(fens[ply])
    unique_focused_fens = list(dict.fromkeys(focused_fens))

    hits_before_p2 = pool.cache_hits
    misses_before_p2 = pool.cache_misses
    if unique_focused_fens:
        focused_results = pool.analyze_positions(
            unique_focused_fens,
            focused,
            progress_callback=(
                (lambda done, total: progress_callback("focused_pass_progress", done, total))
                if progress_callback is not None
                else None
            ),
        )
        for fen, res in zip(unique_focused_fens, focused_results):
            eval_by_fen[fen] = res
    elif progress_callback is not None:
        progress_callback("focused_pass_progress", 0, 0)
    focused_hits = pool.cache_hits - hits_before_p2
    focused_misses = pool.cache_misses - misses_before_p2

    final_plies = _score_all_plies(
        boards=boards,
        moves=moves,
        sans=sans,
        prev_capture_squares=prev_capture_squares,
        eval_by_fen=eval_by_fen,
        critical_plies=critical_ply_set,
        human_policy=human_policy,
    )
    final_critical = select_critical_moments(
        [ply for ply in final_plies if ply.ply in critical_ply_set],
        max_moments=max_critical_moments,
    )
    final_critical_plies = {m.ply for m in final_critical}
    final_plies = [
        p.model_copy(update={"is_critical": p.ply in final_critical_plies})
        for p in final_plies
    ]

    win_pcts_white = [
        engine_line_win_pct(eval_by_fen[fens[0]].lines[0], chess.WHITE)
    ] + [item.win_pct_white_after for item in final_plies]

    white_accs = [p.accuracy_pct for p in final_plies if p.mover == "white"]
    black_accs = [p.accuracy_pct for p in final_plies if p.mover == "black"]
    white_accuracy, black_accuracy = compute_game_accuracy(
        win_pcts_white,
        white_accs,
        black_accs,
        starts_white=start_board.turn,
    )

    return GameAnalysisResult(
        plies=final_plies,
        critical_moments=final_critical,
        white_accuracy=white_accuracy,
        black_accuracy=black_accuracy,
        engine_version=pool.engine_version,
        fast_cache_hits=fast_hits,
        fast_cache_misses=fast_misses,
        focused_cache_hits=focused_hits,
        focused_cache_misses=focused_misses,
    )


def _score_all_plies(
    *,
    boards: Sequence[chess.Board],
    moves: Sequence[chess.Move],
    sans: Sequence[str],
    prev_capture_squares: Sequence[chess.Square | None],
    eval_by_fen: dict[str, PositionAnalysis],
    critical_plies: set[int],
    human_policy: Callable[[str], dict[str, float] | None] | None = None,
) -> list[PlyEvaluation]:
    results: list[PlyEvaluation] = []
    for idx, move in enumerate(moves):
        ply = idx + 1
        board_before = boards[idx]
        board_after = boards[idx + 1]
        fen_before = board_before.fen()
        fen_after = board_after.fen()
        eval_before = eval_by_fen[fen_before]
        eval_after = eval_by_fen[fen_after]

        classification = classify_move(
            board_before,
            move,
            eval_before,
            eval_after,
            previous_capture_square=prev_capture_squares[idx],
        )

        best_uci = eval_before.lines[0].pv[0] if eval_before.lines[0].pv else move.uci()
        best_san = board_before.san(chess.Move.from_uci(best_uci))

        win_white_before = engine_line_win_pct(eval_before.lines[0], chess.WHITE)
        win_white_after = engine_line_win_pct(eval_after.lines[0], chess.WHITE)

        scores = {
            line.pv[0]: expected_score(
                line, board_before.turn, win_pct=engine_line_win_pct(line, board_before.turn)
            )
            for line in eval_before.lines if line.pv
        }
        human = None
        # Query Maia policy only on multi-PV errors to avoid unnecessary model inference.
        if human_policy and len(scores) > 1 and classification.label in ("inaccuracy", "mistake", "blunder"):
            human = human_policy(fen_before)
        engine_bits, human_bits, divergence = policy_information(scores, human)

        results.append(
            PlyEvaluation(
                expected_points_loss=classification.expected_points_loss,
                engine_entropy_bits=engine_bits,
                human_entropy_bits=human_bits,
                policy_kl_bits=divergence,
                ply=ply,
                mover="white" if board_before.turn == chess.WHITE else "black",
                fen_before=fen_before,
                fen_after=fen_after,
                played_uci=move.uci(),
                played_san=sans[idx],
                best_uci=best_uci,
                best_san=best_san,
                win_pct_before=classification.win_pct_before,
                win_pct_after=classification.win_pct_after,
                win_pct_drop=classification.win_pct_loss,
                win_pct_white_before=win_white_before,
                win_pct_white_after=win_white_after,
                accuracy_pct=classification.accuracy_pct,
                label=classification.label,
                symbol=classification.symbol,
                is_critical=ply in critical_plies,
                depth_reached=max(eval_before.depth_reached, eval_after.depth_reached),
                eval_before=eval_before,
                eval_after=eval_after,
                reason=classification.reason,
            )
        )
    return results
