"""Clean-room Layer 3 tactical motif detectors and pin-aware legal Static Exchange Evaluation."""

from __future__ import annotations

from collections.abc import Sequence

import chess

from backend.app.analysis.win_accuracy import is_material_sacrifice_in_pv, material_balance_pawns
from backend.app.schemas import Side, TacticalMotif

PIECE_VALUES_CP: dict[chess.PieceType, int] = {
    chess.PAWN: 100,
    chess.KNIGHT: 300,
    chess.BISHOP: 300,
    chess.ROOK: 500,
    chess.QUEEN: 900,
    chess.KING: 20_000,
}

_BISHOP_DIRS: tuple[tuple[int, int], ...] = ((1, 1), (1, -1), (-1, 1), (-1, -1))
_ROOK_DIRS: tuple[tuple[int, int], ...] = ((1, 0), (-1, 0), (0, 1), (0, -1))
_QUEEN_DIRS: tuple[tuple[int, int], ...] = _BISHOP_DIRS + _ROOK_DIRS

_SLIDER_DIRS: dict[chess.PieceType, tuple[tuple[int, int], ...]] = {
    chess.BISHOP: _BISHOP_DIRS,
    chess.ROOK: _ROOK_DIRS,
    chess.QUEEN: _QUEEN_DIRS,
}

_SACRIFICE_MIN_PAWNS = 2
_SACRIFICE_MIN_CP = _SACRIFICE_MIN_PAWNS * 100
_SOUND_SAC_MIN_WIN_PCT = 48.0
_SOUND_SAC_MAX_WIN_DROP = 5.0


def _side_name(color: chess.Color) -> Side:
    return "white" if color == chess.WHITE else "black"


def _piece_label(color: chess.Color, piece_type: chess.PieceType, sq: chess.Square) -> str:
    return f"{_side_name(color)} {chess.piece_name(piece_type)} on {chess.square_name(sq)}"


def _ray_directions_for_piece(piece_type: chess.PieceType) -> tuple[tuple[int, int], ...]:
    return _SLIDER_DIRS.get(piece_type, ())


def _can_piece_legally_target(
    board: chess.Board,
    color: chess.Color,
    attacker_sq: chess.Square,
    target_sq: chess.Square,
) -> bool:
    """Return True if the piece at attacker_sq can legally capture/attack target_sq.

    Strictly rejects pieces that are absolutely pinned along a different ray from
    target_sq, king captures onto defended squares, and non-evasion moves when the
    side to move is currently in check.
    """
    piece = board.piece_at(attacker_sq)
    if piece is None or piece.color != color:
        return False

    if piece.piece_type == chess.KING:
        # In chess a king cannot capture onto a square attacked by any enemy piece,
        # including an enemy piece that is itself pinned.
        return not bool(board.attackers(not color, target_sq))

    if board.is_pinned(color, attacker_sq):
        pin_mask = board.pin(color, attacker_sq)
        if not bool(pin_mask & chess.BB_SQUARES[target_sq]):
            return False

    if color == board.turn and board.is_check():
        # Double-check or non-capturing/non-blocking capture check
        target_piece = board.piece_at(target_sq)
        if target_piece is not None and target_piece.color != color:
            promo = (
                chess.QUEEN
                if piece.piece_type == chess.PAWN and chess.square_rank(target_sq) in (0, 7)
                else None
            )
            return chess.Move(attacker_sq, target_sq, promotion=promo) in board.legal_moves
        return False

    return True


def legal_attackers(
    board: chess.Board,
    attacker_color: chess.Color,
    target_sq: chess.Square,
) -> list[chess.Square]:
    """Return all squares of attacker_color that can legally attack/recapture on target_sq."""
    candidates = board.attackers(attacker_color, target_sq)
    return sorted(
        sq
        for sq in candidates
        if _can_piece_legally_target(board, attacker_color, sq, target_sq)
    )


def pinned_pseudo_attackers(
    board: chess.Board,
    attacker_color: chess.Color,
    target_sq: chess.Square,
) -> list[chess.Square]:
    """Return pieces that pseudo-legally attack target_sq but are pinned off that ray."""
    result: list[chess.Square] = []
    for sq in sorted(board.attackers(attacker_color, target_sq)):
        piece = board.piece_at(sq)
        if piece is None or piece.piece_type == chess.KING:
            continue
        if board.is_pinned(attacker_color, sq):
            pin_mask = board.pin(attacker_color, sq)
            if not bool(pin_mask & chess.BB_SQUARES[target_sq]):
                result.append(sq)
    return result


def _least_valuable_legal_attacker(
    board: chess.Board,
    attacker_color: chess.Color,
    target_sq: chess.Square,
) -> tuple[chess.Square, chess.Piece] | None:
    """Select the lowest-value piece of attacker_color that can legally capture on target_sq."""
    best_sq: chess.Square | None = None
    best_piece: chess.Piece | None = None
    best_val = 1_000_000

    for sq in legal_attackers(board, attacker_color, target_sq):
        piece = board.piece_at(sq)
        if piece is None:
            continue
        val = PIECE_VALUES_CP[piece.piece_type]
        if val < best_val:
            best_val = val
            best_sq = sq
            best_piece = piece

    if best_sq is None or best_piece is None:
        return None
    return best_sq, best_piece


def static_exchange_evaluation(
    board: chess.Board,
    target_sq: chess.Square,
    *,
    attacker_color: chess.Color | None = None,
) -> int:
    """Compute Static Exchange Evaluation (SEE) in centipawns on target_sq.

    Simulates alternating least-valuable *legal* captures on a scratch board copy,
    so pinned defenders (filtered out), unpinning, x-ray batteries, king-capture
    safety, and back-rank pawn promotions are handled accurately.

    Returns the net centipawn gain for attacker_color (default: board.turn).
    Returns 0 if target_sq is empty or attacker_color has no legal attacker.
    """
    target_piece = board.piece_at(target_sq)
    if target_piece is None:
        return 0

    side = board.turn if attacker_color is None else attacker_color
    if target_piece.color == side:
        return 0

    sim = board.copy(stack=False)
    # Keep sim.turn aligned only for initial board.is_check() legality check on side
    if side != sim.turn:
        sim.turn = side

    # On initial turn alignment, if original board wasn't attacker_color's turn, clear ep/check artifact
    if attacker_color is not None and attacker_color != board.turn:
        sim = board.copy(stack=False)
        sim.ep_square = None

    gains: list[int] = []
    occupied_value = PIECE_VALUES_CP[target_piece.piece_type]
    current_side = side
    use_board_turn_check = attacker_color is None or attacker_color == board.turn

    while True:
        if use_board_turn_check:
            sim.turn = current_side
            choice = _least_valuable_legal_attacker(sim, current_side, target_sq)
        else:
            # Avoid false check-evasion filtering on synthetic off-turn initial query
            orig_turn = sim.turn
            sim.turn = not current_side
            choice = _least_valuable_legal_attacker(sim, current_side, target_sq)
            sim.turn = orig_turn

        use_board_turn_check = True
        if choice is None:
            break

        att_sq, att_piece = choice
        # Prevent non-king recapture sequence if capturing piece leaves no legal capture
        if att_piece.piece_type == chess.KING and bool(sim.attackers(not current_side, target_sq)):
            break

        promo_gain = 0
        placed_piece = att_piece
        if att_piece.piece_type == chess.PAWN and chess.square_rank(target_sq) in (0, 7):
            placed_piece = chess.Piece(chess.QUEEN, current_side)
            promo_gain = PIECE_VALUES_CP[chess.QUEEN] - PIECE_VALUES_CP[chess.PAWN]

        gain_val = occupied_value + promo_gain
        if not gains:
            gains.append(gain_val)
        else:
            gains.append(gain_val - gains[-1])

        sim.remove_piece_at(att_sq)
        sim.set_piece_at(target_sq, placed_piece)
        occupied_value = PIECE_VALUES_CP[placed_piece.piece_type]
        current_side = not current_side

        if att_piece.piece_type == chess.KING:
            # King capture is terminal in a legal exchange
            break

    if not gains:
        return 0

    # Negamax stand-pat pruning so neither side is forced into a losing recapture.
    for idx in range(len(gains) - 1, 0, -1):
        gains[idx - 1] = -max(-gains[idx - 1], gains[idx])

    return gains[0]


def see_for_move(board_before: chess.Board, move: chess.Move) -> int:
    """Compute net SEE (centipawns) for executing a specific legal move on board_before."""
    if move not in board_before.legal_moves:
        raise ValueError(f"Illegal move {move.uci()} for position {board_before.fen()!r}")

    mover = board_before.turn
    enemy = not mover

    if board_before.is_en_passant(move):
        captured_value = PIECE_VALUES_CP[chess.PAWN]
    else:
        captured_piece = board_before.piece_at(move.to_square)
        captured_value = PIECE_VALUES_CP[captured_piece.piece_type] if captured_piece else 0

    promo_gain = (
        PIECE_VALUES_CP[move.promotion] - PIECE_VALUES_CP[chess.PAWN]
        if move.promotion is not None
        else 0
    )

    board_after = board_before.copy(stack=False)
    board_after.push(move)

    opponent_reply_see = static_exchange_evaluation(
        board_after,
        move.to_square,
        attacker_color=enemy,
    )
    return captured_value + promo_gain - max(0, opponent_reply_see)


def is_passed_pawn(board: chess.Board, sq: chess.Square) -> bool:
    """Return True if the pawn at sq has no enemy pawn ahead on its file or adjacent files."""
    piece = board.piece_at(sq)
    if piece is None or piece.piece_type != chess.PAWN:
        return False

    color = piece.color
    enemy_pawns = board.pieces_mask(chess.PAWN, not color)
    pawn_file = chess.square_file(sq)
    pawn_rank = chess.square_rank(sq)

    file_indices = [f for f in (pawn_file - 1, pawn_file, pawn_file + 1) if 0 <= f <= 7]
    rank_indices = range(pawn_rank + 1, 8) if color == chess.WHITE else range(0, pawn_rank)

    blocking_mask = 0
    for r_idx in rank_indices:
        for f_idx in file_indices:
            blocking_mask |= chess.BB_SQUARES[chess.square(f_idx, r_idx)]

    return not bool(enemy_pawns & blocking_mask)


def _find_pinning_slider(
    board: chess.Board,
    pinned_color: chess.Color,
    pinned_sq: chess.Square,
    king_sq: chess.Square,
) -> chess.Square | None:
    """Find the enemy sliding piece pinning pinned_sq to king_sq along their shared ray."""
    df = chess.square_file(pinned_sq) - chess.square_file(king_sq)
    dr = chess.square_rank(pinned_sq) - chess.square_rank(king_sq)
    step_f = 0 if df == 0 else (1 if df > 0 else -1)
    step_r = 0 if dr == 0 else (1 if dr > 0 else -1)

    is_diagonal = step_f != 0 and step_r != 0
    expected_sliders = (
        (chess.BISHOP, chess.QUEEN) if is_diagonal else (chess.ROOK, chess.QUEEN)
    )

    f = chess.square_file(pinned_sq) + step_f
    r = chess.square_rank(pinned_sq) + step_r
    while 0 <= f <= 7 and 0 <= r <= 7:
        sq = chess.square(f, r)
        piece = board.piece_at(sq)
        if piece is not None:
            if piece.color != pinned_color and piece.piece_type in expected_sliders:
                return sq
            return None
        f += step_f
        r += step_r
    return None


def _is_valid_fork_target(
    board: chess.Board,
    attacker_color: chess.Color,
    attacker_sq: chess.Square,
    attacker_type: chess.PieceType,
    target_sq: chess.Square,
) -> bool:
    """Return True if target_sq is a meaningful fork target for attacker_sq."""
    enemy = not attacker_color
    target_piece = board.piece_at(target_sq)
    if target_piece is None or target_piece.color != enemy:
        return False

    target_type = target_piece.piece_type
    if target_type == chess.PAWN:
        return False

    if target_type == chess.KING:
        return True

    # Non-king fork targets require legality if attacker is pinned
    if board.is_pinned(attacker_color, attacker_sq):
        if not bool(board.pin(attacker_color, attacker_sq) & chess.BB_SQUARES[target_sq]):
            return False

    if PIECE_VALUES_CP[target_type] > PIECE_VALUES_CP[attacker_type]:
        return True

    # Same or lower value non-pawn target counts only if undefended / winning SEE
    defenders = legal_attackers(board, enemy, target_sq)
    if not defenders:
        return True
    return static_exchange_evaluation(board, target_sq, attacker_color=attacker_color) > 0


def detect_forks(
    board: chess.Board,
    *,
    mover_square: chess.Square | None = None,
    side: chess.Color | None = None,
) -> list[TacticalMotif]:
    """Detect forks where a single piece attacks two or more valuable enemy targets."""
    motifs: list[TacticalMotif] = []
    colors = (side,) if side is not None else (chess.WHITE, chess.BLACK)

    for color in colors:
        enemy = not color
        if mover_square is not None:
            piece_at_sq = board.piece_at(mover_square)
            candidate_sqs = (
                [mover_square] if piece_at_sq is not None and piece_at_sq.color == color else []
            )
        else:
            candidate_sqs = sorted(board.pieces(chess.PAWN, color))
            for ptype in (chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN, chess.KING):
                candidate_sqs.extend(sorted(board.pieces(ptype, color)))

        is_double_check = board.is_check() and board.turn == enemy and len(board.checkers()) >= 2

        for sq in candidate_sqs:
            piece = board.piece_at(sq)
            if piece is None or piece.color != color:
                continue

            # Reject bogus "forks" where the enemy can immediately win the forking piece
            if not is_double_check:
                opp_attackers = legal_attackers(board, enemy, sq)
                if opp_attackers and static_exchange_evaluation(
                    board, sq, attacker_color=enemy
                ) > 0:
                    continue

            targets: list[chess.Square] = []
            for target_sq in sorted(board.attacks(sq)):
                if _is_valid_fork_target(board, color, sq, piece.piece_type, target_sq):
                    targets.append(target_sq)

            if len(targets) < 2:
                continue

            targets_sorted = sorted(
                targets,
                key=lambda s: (
                    -PIECE_VALUES_CP[board.piece_at(s).piece_type],  # type: ignore[union-attr]
                    chess.square_name(s),
                ),
            )
            has_king = any(
                board.piece_at(s).piece_type == chess.KING  # type: ignore[union-attr]
                for s in targets_sorted
            )
            has_queen = any(
                board.piece_at(s).piece_type == chess.QUEEN  # type: ignore[union-attr]
                for s in targets_sorted
            )
            if has_king and has_queen:
                severity = 9
            elif has_king or has_queen:
                severity = 8
            else:
                severity = 7

            target_descs = [
                _piece_label(enemy, board.piece_at(s).piece_type, s)  # type: ignore[union-attr]
                for s in targets_sorted
            ]
            squares = [chess.square_name(sq), *[chess.square_name(s) for s in targets_sorted]]
            attacker_label = _piece_label(color, piece.piece_type, sq)
            joined_targets = " and ".join(target_descs)

            motifs.append(
                TacticalMotif(
                    name="fork",
                    side=_side_name(color),
                    squares=squares,
                    target_pieces=target_descs,
                    description_fact=f"Fork: {attacker_label} simultaneously attacks {joined_targets}.",
                    severity=severity,
                )
            )

    return motifs


def detect_pins(
    board: chess.Board,
    *,
    pinner_side: chess.Color | None = None,
) -> list[TacticalMotif]:
    """Detect both absolute pins (to the king) and relative pins (to a higher-value piece)."""
    motifs: list[TacticalMotif] = []
    colors = (pinner_side,) if pinner_side is not None else (chess.WHITE, chess.BLACK)

    for attacker_color in colors:
        enemy = not attacker_color
        enemy_king_sq = board.king(enemy)

        # 1. Absolute pins to the enemy king
        if enemy_king_sq is not None:
            for pinned_sq in sorted(chess.SquareSet(board.occupied_co[enemy])):
                if pinned_sq == enemy_king_sq:
                    continue
                if not board.is_pinned(enemy, pinned_sq):
                    continue
                pinned_piece = board.piece_at(pinned_sq)
                if pinned_piece is None:
                    continue
                pinner_sq = _find_pinning_slider(board, enemy, pinned_sq, enemy_king_sq)
                if pinner_sq is None:
                    continue
                pinner_piece = board.piece_at(pinner_sq)
                if pinner_piece is None:
                    continue

                pinner_desc = _piece_label(attacker_color, pinner_piece.piece_type, pinner_sq)
                pinned_desc = _piece_label(enemy, pinned_piece.piece_type, pinned_sq)
                king_desc = _piece_label(enemy, chess.KING, enemy_king_sq)

                motifs.append(
                    TacticalMotif(
                        name="pin",
                        side=_side_name(attacker_color),
                        squares=[
                            chess.square_name(pinner_sq),
                            chess.square_name(pinned_sq),
                            chess.square_name(enemy_king_sq),
                        ],
                        target_pieces=[pinned_desc, king_desc],
                        description_fact=(
                            f"Absolute pin: {pinner_desc} pins {pinned_desc} to {king_desc}."
                        ),
                        severity=7,
                    )
                )

        # 2. Relative pins (slider -> enemy front piece -> strictly higher-value enemy non-king)
        for slider_type in (chess.BISHOP, chess.ROOK, chess.QUEEN):
            for pinner_sq in sorted(board.pieces(slider_type, attacker_color)):
                pinner_val = PIECE_VALUES_CP[slider_type]
                pf = chess.square_file(pinner_sq)
                pr = chess.square_rank(pinner_sq)

                for df, dr in _ray_directions_for_piece(slider_type):
                    f, r = pf + df, pr + dr
                    front_sq: chess.Square | None = None
                    back_sq: chess.Square | None = None

                    while 0 <= f <= 7 and 0 <= r <= 7:
                        cur_sq = chess.square(f, r)
                        cur_piece = board.piece_at(cur_sq)
                        if cur_piece is not None:
                            if cur_piece.color != enemy:
                                break
                            if front_sq is None:
                                if cur_piece.piece_type == chess.KING:
                                    break
                                front_sq = cur_sq
                            else:
                                back_sq = cur_sq
                                break
                        f += df
                        r += dr

                    if front_sq is None or back_sq is None:
                        continue

                    front_piece = board.piece_at(front_sq)
                    back_piece = board.piece_at(back_sq)
                    if front_piece is None or back_piece is None:
                        continue
                    if back_piece.piece_type == chess.KING:
                        continue

                    front_val = PIECE_VALUES_CP[front_piece.piece_type]
                    back_val = PIECE_VALUES_CP[back_piece.piece_type]
                    if back_val <= front_val:
                        continue

                    back_defended = bool(legal_attackers(board, enemy, back_sq))
                    if back_val <= pinner_val and back_defended:
                        continue

                    pinner_desc = _piece_label(attacker_color, slider_type, pinner_sq)
                    front_desc = _piece_label(enemy, front_piece.piece_type, front_sq)
                    back_desc = _piece_label(enemy, back_piece.piece_type, back_sq)

                    motifs.append(
                        TacticalMotif(
                            name="pin",
                            side=_side_name(attacker_color),
                            squares=[
                                chess.square_name(pinner_sq),
                                chess.square_name(front_sq),
                                chess.square_name(back_sq),
                            ],
                            target_pieces=[front_desc, back_desc],
                            description_fact=(
                                f"Relative pin: {pinner_desc} pins {front_desc} to {back_desc}."
                            ),
                            severity=5,
                        )
                    )

    return motifs


def detect_skewers(
    board: chess.Board,
    *,
    attacker_side: chess.Color | None = None,
) -> list[TacticalMotif]:
    """Detect skewers where a slider attacks a high-value enemy piece shielding a lower-value one."""
    motifs: list[TacticalMotif] = []
    colors = (attacker_side,) if attacker_side is not None else (chess.WHITE, chess.BLACK)

    for attacker_color in colors:
        enemy = not attacker_color
        for slider_type in (chess.BISHOP, chess.ROOK, chess.QUEEN):
            for slider_sq in sorted(board.pieces(slider_type, attacker_color)):
                # Skip skewers where the skewering piece itself can be won immediately
                opp_attackers = legal_attackers(board, enemy, slider_sq)
                if opp_attackers and static_exchange_evaluation(
                    board, slider_sq, attacker_color=enemy
                ) > 0:
                    continue

                slider_val = PIECE_VALUES_CP[slider_type]
                sf = chess.square_file(slider_sq)
                sr = chess.square_rank(slider_sq)

                for df, dr in _ray_directions_for_piece(slider_type):
                    f, r = sf + df, sr + dr
                    front_sq: chess.Square | None = None
                    back_sq: chess.Square | None = None

                    while 0 <= f <= 7 and 0 <= r <= 7:
                        cur_sq = chess.square(f, r)
                        cur_piece = board.piece_at(cur_sq)
                        if cur_piece is not None:
                            if cur_piece.color != enemy:
                                break
                            if front_sq is None:
                                front_sq = cur_sq
                            else:
                                back_sq = cur_sq
                                break
                        f += df
                        r += dr

                    if front_sq is None or back_sq is None:
                        continue

                    front_piece = board.piece_at(front_sq)
                    back_piece = board.piece_at(back_sq)
                    if front_piece is None or back_piece is None:
                        continue
                    if (
                        front_piece.piece_type == chess.PAWN
                        or back_piece.piece_type == chess.PAWN
                    ):
                        continue

                    front_val = PIECE_VALUES_CP[front_piece.piece_type]
                    back_val = PIECE_VALUES_CP[back_piece.piece_type]
                    if front_val <= back_val:
                        continue

                    back_defended = bool(legal_attackers(board, enemy, back_sq))
                    if back_defended and back_val <= slider_val:
                        continue

                    severity = 7 if front_piece.piece_type == chess.KING else 6
                    slider_desc = _piece_label(attacker_color, slider_type, slider_sq)
                    front_desc = _piece_label(enemy, front_piece.piece_type, front_sq)
                    back_desc = _piece_label(enemy, back_piece.piece_type, back_sq)

                    motifs.append(
                        TacticalMotif(
                            name="skewer",
                            side=_side_name(attacker_color),
                            squares=[
                                chess.square_name(slider_sq),
                                chess.square_name(front_sq),
                                chess.square_name(back_sq),
                            ],
                            target_pieces=[front_desc, back_desc],
                            description_fact=(
                                f"Skewer: {slider_desc} skewers {front_desc} with {back_desc} behind it."
                            ),
                            severity=severity,
                        )
                    )

    return motifs


def detect_discovered_attacks(board_before: chess.Board, move: chess.Move) -> list[TacticalMotif]:
    """Detect discovered attacks (including discovered checks) opened by vacating a square."""
    if move not in board_before.legal_moves:
        raise ValueError(f"Illegal move {move.uci()} for position {board_before.fen()!r}")
    if board_before.is_castling(move):
        return []

    mover = board_before.turn
    enemy = not mover
    vacated_squares = {move.from_square}
    if board_before.is_en_passant(move):
        ep_pawn_sq = chess.square(
            chess.square_file(move.to_square),
            chess.square_rank(move.from_square),
        )
        vacated_squares.add(ep_pawn_sq)

    board_after = board_before.copy(stack=False)
    board_after.push(move)

    motifs: list[TacticalMotif] = []
    for slider_type in (chess.BISHOP, chess.ROOK, chess.QUEEN):
        for slider_sq in sorted(board_after.pieces(slider_type, mover)):
            if slider_sq == move.to_square:
                continue

            for target_sq in sorted(board_after.attacks(slider_sq)):
                target_piece = board_after.piece_at(target_sq)
                if target_piece is None or target_piece.color != enemy:
                    continue
                if target_piece.piece_type == chess.PAWN:
                    continue
                if slider_sq in board_before.attackers(mover, target_sq):
                    continue

                between = chess.SquareSet.between(slider_sq, target_sq)
                if not any(v_sq in between for v_sq in vacated_squares):
                    continue

                is_check = target_piece.piece_type == chess.KING
                if not is_check:
                    if board_after.is_pinned(mover, slider_sq) and not bool(
                        board_after.pin(mover, slider_sq) & chess.BB_SQUARES[target_sq]
                    ):
                        continue
                    higher_value = (
                        PIECE_VALUES_CP[target_piece.piece_type] > PIECE_VALUES_CP[slider_type]
                    )
                    undefended = not bool(legal_attackers(board_after, enemy, target_sq))
                    winning_see = (
                        static_exchange_evaluation(board_after, target_sq, attacker_color=mover) > 0
                    )
                    if not (higher_value or undefended or winning_see):
                        continue

                slider_desc = _piece_label(mover, slider_type, slider_sq)
                target_desc = _piece_label(enemy, target_piece.piece_type, target_sq)
                moved_san = board_before.san(move)
                attack_kind = "Discovered check" if is_check else "Discovered attack"

                motifs.append(
                    TacticalMotif(
                        name="discovered_attack",
                        side=_side_name(mover),
                        squares=[
                            chess.square_name(move.from_square),
                            chess.square_name(move.to_square),
                            chess.square_name(slider_sq),
                            chess.square_name(target_sq),
                        ],
                        target_pieces=[target_desc],
                        description_fact=(
                            f"{attack_kind}: {moved_san} uncovers {slider_desc} attacking {target_desc}."
                        ),
                        severity=8 if is_check else 6,
                    )
                )

    return motifs


def detect_double_check(board_after: chess.Board) -> list[TacticalMotif]:
    """Detect when the side to move is in check from two or more pieces simultaneously."""
    if not board_after.is_check():
        return []
    checkers = sorted(board_after.checkers())
    if len(checkers) < 2:
        return []

    loser = board_after.turn
    winner = not loser
    king_sq = board_after.king(loser)
    if king_sq is None:
        return []

    checker_descs = [
        _piece_label(winner, board_after.piece_at(sq).piece_type, sq)  # type: ignore[union-attr]
        for sq in checkers
    ]
    king_desc = _piece_label(loser, chess.KING, king_sq)
    squares = [chess.square_name(sq) for sq in checkers] + [chess.square_name(king_sq)]

    return [
        TacticalMotif(
            name="double_check",
            side=_side_name(winner),
            squares=squares,
            target_pieces=[king_desc],
            description_fact=(
                f"Double check: {' and '.join(checker_descs)} both give check to {king_desc}."
            ),
            severity=9,
        )
    ]


def _hanging_severity(see_gain_cp: int) -> int:
    if see_gain_cp >= 800:
        return 8
    if see_gain_cp >= 450:
        return 6
    if see_gain_cp >= 250:
        return 5
    return 3


def detect_hanging_pieces(
    board: chess.Board,
    *,
    vulnerable_side: chess.Color | None = None,
    only_square: chess.Square | None = None,
) -> list[TacticalMotif]:
    """Detect genuinely undefended or under-defended pieces via pin-aware SEE.

    By default checks pieces belonging to `not board.turn` (targets immediately
    capturable by the side to move). Any pinned pseudo-defender that cannot
    legally recapture is ignored in SEE and noted in description_fact.
    """
    target_color = (not board.turn) if vulnerable_side is None else vulnerable_side
    attacker_color = not target_color

    if only_square is not None:
        piece = board.piece_at(only_square)
        candidate_sqs = (
            [only_square]
            if piece is not None and piece.color == target_color and piece.piece_type != chess.KING
            else []
        )
    else:
        candidate_sqs = [
            sq
            for sq in sorted(chess.SquareSet(board.occupied_co[target_color]))
            if board.piece_at(sq) is not None
            and board.piece_at(sq).piece_type != chess.KING  # type: ignore[union-attr]
        ]

    motifs: list[TacticalMotif] = []
    for sq in candidate_sqs:
        piece = board.piece_at(sq)
        if piece is None or piece.piece_type == chess.KING:
            continue

        attackers = legal_attackers(board, attacker_color, sq)
        if not attackers:
            continue

        see_gain = static_exchange_evaluation(board, sq, attacker_color=attacker_color)
        if see_gain <= 0:
            continue

        defenders = legal_attackers(board, target_color, sq)
        pinned_defs = pinned_pseudo_attackers(board, target_color, sq)
        best_att_sq = min(
            attackers,
            key=lambda s: PIECE_VALUES_CP[board.piece_at(s).piece_type],  # type: ignore[union-attr]
        )
        best_att_piece = board.piece_at(best_att_sq)
        if best_att_piece is None:
            continue

        target_desc = _piece_label(target_color, piece.piece_type, sq)
        att_desc = _piece_label(attacker_color, best_att_piece.piece_type, best_att_sq)
        status = "undefended" if not defenders else "under-defended"
        fact = f"Hanging piece: {target_desc} is {status} against {att_desc} (SEE +{see_gain} cp)"
        if pinned_defs:
            pinned_labels = ", ".join(
                _piece_label(target_color, board.piece_at(ps).piece_type, ps)  # type: ignore[union-attr]
                for ps in pinned_defs
            )
            fact += f"; pinned {pinned_labels} cannot legally recapture."
        else:
            fact += "."

        motifs.append(
            TacticalMotif(
                name="hanging_piece",
                side=_side_name(attacker_color),
                squares=[chess.square_name(sq), chess.square_name(best_att_sq)],
                target_pieces=[target_desc],
                description_fact=fact,
                severity=_hanging_severity(see_gain),
            )
        )

    return motifs


def detect_sacrifice(
    board_before: chess.Board,
    move: chess.Move,
    *,
    pv_uci: Sequence[str] | None = None,
    win_pct_before: float | None = None,
    win_pct_after: float | None = None,
    mate_after: int | None = None,
) -> list[TacticalMotif]:
    """Detect a sound sacrifice (>= 2 pawns offered) adjudicated by Stockfish PV/Win%.

    Requires engine soundness confirmation (mate_after > 0, or win_pct_after >= 48%
    without dropping > 5 Win%) so unsound material blunders are never labeled sacrifices.
    """
    if move not in board_before.legal_moves:
        raise ValueError(f"Illegal move {move.uci()} for position {board_before.fen()!r}")

    mover = board_before.turn
    enemy = not mover

    # Verify engine soundness first; without Stockfish evaluation we cannot certify soundness.
    is_forced_mate_win = mate_after is not None and mate_after > 0
    if not is_forced_mate_win:
        if win_pct_after is None:
            return []
        if win_pct_after < _SOUND_SAC_MIN_WIN_PCT:
            return []
        if win_pct_before is not None and (win_pct_before - win_pct_after) > _SOUND_SAC_MAX_WIN_DROP:
            return []

    pv_drop_pawns = 0
    is_pv_sac = False
    if pv_uci:
        pv_list = list(pv_uci)
        if pv_list[0] == move.uci():
            is_pv_sac = is_material_sacrifice_in_pv(
                board_before,
                mover,
                pv_list,
                max_plies=7,
                min_pawns=_SACRIFICE_MIN_PAWNS,
            )
            if is_pv_sac:
                sim = board_before.copy(stack=False)
                base_mat = material_balance_pawns(sim, mover)
                min_delta = 0
                for uci in pv_list[:7]:
                    try:
                        pv_move = chess.Move.from_uci(uci)
                    except ValueError:
                        break
                    if pv_move not in sim.legal_moves:
                        break
                    sim.push(pv_move)
                    min_delta = min(min_delta, material_balance_pawns(sim, mover) - base_mat)
                pv_drop_pawns = abs(min_delta)

    see_val = see_for_move(board_before, move)
    is_see_sac = see_val <= -_SACRIFICE_MIN_CP

    if not (is_pv_sac or is_see_sac):
        return []

    moved_piece = board_before.piece_at(move.from_square)
    moved_san = board_before.san(move)
    target_desc = (
        _piece_label(mover, moved_piece.piece_type, move.to_square)
        if moved_piece is not None
        else f"{_side_name(mover)} piece on {chess.square_name(move.to_square)}"
    )
    sac_amount_text = (
        f"~{pv_drop_pawns} pawn(s) along the PV"
        if is_pv_sac and pv_drop_pawns >= _SACRIFICE_MIN_PAWNS
        else f"~{abs(see_val)} cp on {chess.square_name(move.to_square)}"
    )
    outcome_text = (
        f"forcing mate in {mate_after}"
        if is_forced_mate_win
        else f"maintaining {win_pct_after:.1f}% Win%"
    )
    _ = enemy  # clarifies mover perspective above

    return [
        TacticalMotif(
            name="sacrifice",
            side=_side_name(mover),
            squares=[chess.square_name(move.from_square), chess.square_name(move.to_square)],
            target_pieces=[target_desc],
            description_fact=(
                f"Sound sacrifice: {moved_san} gives up {sac_amount_text} while {outcome_text}."
            ),
            severity=8,
        )
    ]


def detect_back_rank_mate(board_after: chess.Board) -> list[TacticalMotif]:
    """Detect checkmate delivered on the loser's back rank with escape squares blocked by own pieces."""
    if not board_after.is_checkmate():
        return []

    loser = board_after.turn
    winner = not loser
    king_sq = board_after.king(loser)
    if king_sq is None:
        return []

    back_rank = 7 if loser == chess.BLACK else 0
    if chess.square_rank(king_sq) != back_rank:
        return []

    checkers = [
        sq
        for sq in sorted(board_after.checkers())
        if chess.square_rank(sq) == back_rank
        and board_after.piece_at(sq) is not None
        and board_after.piece_at(sq).piece_type in (chess.ROOK, chess.QUEEN)  # type: ignore[union-attr]
    ]
    if not checkers:
        return []

    forward_rank = 6 if loser == chess.BLACK else 1
    king_file = chess.square_file(king_sq)
    blocker_squares: list[chess.Square] = []
    for f_idx in (king_file - 1, king_file, king_file + 1):
        if 0 <= f_idx <= 7:
            sq = chess.square(f_idx, forward_rank)
            piece = board_after.piece_at(sq)
            if piece is None or piece.color != loser:
                return []
            blocker_squares.append(sq)

    mate_sq = checkers[0]
    mate_piece = board_after.piece_at(mate_sq)
    if mate_piece is None:
        return []

    squares = [
        chess.square_name(mate_sq),
        chess.square_name(king_sq),
        *[chess.square_name(sq) for sq in blocker_squares],
    ]
    king_desc = _piece_label(loser, chess.KING, king_sq)
    mate_desc = _piece_label(winner, mate_piece.piece_type, mate_sq)

    return [
        TacticalMotif(
            name="back_rank_mate",
            side=_side_name(winner),
            squares=squares,
            target_pieces=[king_desc],
            description_fact=(
                f"Back-rank mate: {mate_desc} checkmates {king_desc}, trapped behind its own pieces on "
                f"{', '.join(chess.square_name(s) for s in blocker_squares)}."
            ),
            severity=10,
        )
    ]


def detect_smothered_mate(board_after: chess.Board) -> list[TacticalMotif]:
    """Detect checkmate by a knight where all adjacent squares around the king hold its own pieces."""
    if not board_after.is_checkmate():
        return []

    loser = board_after.turn
    winner = not loser
    king_sq = board_after.king(loser)
    if king_sq is None:
        return []

    knight_checkers = [
        sq
        for sq in sorted(board_after.checkers())
        if board_after.piece_at(sq) is not None
        and board_after.piece_at(sq).piece_type == chess.KNIGHT  # type: ignore[union-attr]
    ]
    if not knight_checkers:
        return []

    for adj_sq in board_after.attacks(king_sq):
        piece = board_after.piece_at(adj_sq)
        if piece is None or piece.color != loser:
            return []

    knight_sq = knight_checkers[0]
    knight_desc = _piece_label(winner, chess.KNIGHT, knight_sq)
    king_desc = _piece_label(loser, chess.KING, king_sq)

    return [
        TacticalMotif(
            name="smothered_mate",
            side=_side_name(winner),
            squares=[chess.square_name(knight_sq), chess.square_name(king_sq)],
            target_pieces=[king_desc],
            description_fact=(
                f"Smothered mate: {knight_desc} checkmates {king_desc}, completely hemmed in by its own pieces."
            ),
            severity=10,
        )
    ]


def detect_promotion(board_before: chess.Board, move: chess.Move) -> list[TacticalMotif]:
    """Detect pawn promotion (including underpromotion)."""
    if move not in board_before.legal_moves:
        raise ValueError(f"Illegal move {move.uci()} for position {board_before.fen()!r}")
    if move.promotion is None:
        return []

    mover = board_before.turn
    promo_name = chess.piece_name(move.promotion)
    to_name = chess.square_name(move.to_square)
    moved_san = board_before.san(move)

    return [
        TacticalMotif(
            name="promotion",
            side=_side_name(mover),
            squares=[chess.square_name(move.from_square), to_name],
            target_pieces=[f"{_side_name(mover)} {promo_name} on {to_name}"],
            description_fact=(
                f"Promotion: {moved_san} promotes the pawn on {to_name} to a {promo_name}."
            ),
            severity=8,
        )
    ]


def detect_en_passant(board_before: chess.Board, move: chess.Move) -> list[TacticalMotif]:
    """Detect en passant pawn captures."""
    if move not in board_before.legal_moves:
        raise ValueError(f"Illegal move {move.uci()} for position {board_before.fen()!r}")
    if not board_before.is_en_passant(move):
        return []

    mover = board_before.turn
    enemy = not mover
    captured_sq = chess.square(
        chess.square_file(move.to_square),
        chess.square_rank(move.from_square),
    )
    moved_san = board_before.san(move)
    captured_desc = _piece_label(enemy, chess.PAWN, captured_sq)

    return [
        TacticalMotif(
            name="en_passant",
            side=_side_name(mover),
            squares=[
                chess.square_name(move.from_square),
                chess.square_name(move.to_square),
                chess.square_name(captured_sq),
            ],
            target_pieces=[captured_desc],
            description_fact=f"En passant: {moved_san} captures {captured_desc}.",
            severity=4,
        )
    ]


def detect_advanced_pawns(
    board: chess.Board,
    *,
    side: chess.Color | None = None,
    only_square: chess.Square | None = None,
) -> list[TacticalMotif]:
    """Detect advanced dangerous pawns (any pawn on 7th/2nd rank, or passed pawn on 6th/3rd)."""
    colors = (side,) if side is not None else (chess.WHITE, chess.BLACK)
    motifs: list[TacticalMotif] = []

    for color in colors:
        seventh_rank = 6 if color == chess.WHITE else 1
        sixth_rank = 5 if color == chess.WHITE else 2
        if only_square is not None:
            piece = board.piece_at(only_square)
            pawn_sqs = (
                [only_square]
                if piece is not None and piece.color == color and piece.piece_type == chess.PAWN
                else []
            )
        else:
            pawn_sqs = sorted(board.pieces(chess.PAWN, color))

        for sq in pawn_sqs:
            rank_idx = chess.square_rank(sq)
            passed = is_passed_pawn(board, sq)
            if rank_idx == seventh_rank:
                severity = 7 if passed else 6
                distance = 1
            elif rank_idx == sixth_rank and passed:
                severity = 5
                distance = 2
            else:
                continue

            desc = _piece_label(color, chess.PAWN, sq)
            passed_note = "passed " if passed else ""
            motifs.append(
                TacticalMotif(
                    name="advanced_pawn",
                    side=_side_name(color),
                    squares=[chess.square_name(sq)],
                    target_pieces=[desc],
                    description_fact=(
                        f"Advanced pawn: {passed_note}{desc} is {distance} square(s) from promotion."
                    ),
                    severity=severity,
                )
            )

    return motifs


def detect_missed_mate(
    board_before: chess.Board,
    move: chess.Move,
    *,
    mate_before: int | None = None,
    mate_after: int | None = None,
) -> list[TacticalMotif]:
    """Detect when the mover had a forced mate before moving and lost it afterwards.

    Expects mate_before and mate_after normalized to the mover's perspective
    (positive = mover delivers mate in N, negative = mover gets mated in |N|,
    0 = checkmate already on board).
    """
    if move not in board_before.legal_moves:
        raise ValueError(f"Illegal move {move.uci()} for position {board_before.fen()!r}")
    if mate_before is None or mate_before <= 0:
        return []

    board_after = board_before.copy(stack=False)
    board_after.push(move)
    if board_after.is_checkmate():
        return []

    if mate_after is not None and mate_after > 0:
        return []

    mover = board_before.turn
    enemy = not mover
    enemy_king_sq = board_after.king(enemy)
    target_pieces = (
        [_piece_label(enemy, chess.KING, enemy_king_sq)] if enemy_king_sq is not None else []
    )
    played_san = board_before.san(move)
    if mate_after is not None and mate_after < 0:
        after_note = f"allowed forced mate in {abs(mate_after)}"
    else:
        after_note = "lost the forced mate"

    return [
        TacticalMotif(
            name="missed_mate",
            side=_side_name(mover),
            squares=[chess.square_name(move.from_square), chess.square_name(move.to_square)],
            target_pieces=target_pieces,
            description_fact=(
                f"Missed mate: {_side_name(mover)} had forced mate in {mate_before} "
                f"before {played_san}, but {after_note}."
            ),
            severity=9,
        )
    ]


def _dedupe_and_sort(motifs: Sequence[TacticalMotif]) -> list[TacticalMotif]:
    """Deduplicate identical motifs keeping highest severity and return deterministically sorted."""
    best_by_key: dict[tuple[str, str, tuple[str, ...]], TacticalMotif] = {}
    for motif in motifs:
        key = (motif.name, motif.side, tuple(sorted(motif.squares)))
        existing = best_by_key.get(key)
        if existing is None or motif.severity > existing.severity:
            best_by_key[key] = motif
    return sorted(
        best_by_key.values(),
        key=lambda m: (-m.severity, m.name, m.side, tuple(m.squares)),
    )


def detect_position_motifs(board: chess.Board) -> list[TacticalMotif]:
    """Run all static tactical motif detectors on a board position."""
    motifs: list[TacticalMotif] = []
    motifs.extend(detect_back_rank_mate(board))
    motifs.extend(detect_smothered_mate(board))
    motifs.extend(detect_double_check(board))
    motifs.extend(detect_pins(board))
    motifs.extend(detect_skewers(board))
    motifs.extend(detect_forks(board))
    motifs.extend(detect_hanging_pieces(board))
    motifs.extend(detect_advanced_pawns(board))
    return _dedupe_and_sort(motifs)


def detect_move_motifs(
    board_before: chess.Board,
    move: chess.Move,
    *,
    pv_uci: Sequence[str] | None = None,
    win_pct_before: float | None = None,
    win_pct_after: float | None = None,
    mate_before: int | None = None,
    mate_after: int | None = None,
) -> list[TacticalMotif]:
    """Run all move-triggered and resulting tactical motif detectors for a legal move."""
    if move not in board_before.legal_moves:
        raise ValueError(f"Illegal move {move.uci()} for position {board_before.fen()!r}")

    mover = board_before.turn
    enemy = not mover
    board_after = board_before.copy(stack=False)
    board_after.push(move)

    motifs: list[TacticalMotif] = []

    # Checkmate patterns & checks created by the move
    motifs.extend(detect_back_rank_mate(board_after))
    motifs.extend(detect_smothered_mate(board_after))
    motifs.extend(detect_double_check(board_after))

    # Special pawn moves
    motifs.extend(detect_promotion(board_before, move))
    motifs.extend(detect_en_passant(board_before, move))

    # Discovered attacks opened by vacating move.from_square (and ep pawn square)
    motifs.extend(detect_discovered_attacks(board_before, move))

    # Forks created by the moved piece
    motifs.extend(detect_forks(board_after, mover_square=move.to_square, side=mover))

    # Active pins and skewers on board_after
    motifs.extend(detect_pins(board_after, pinner_side=mover))
    motifs.extend(detect_skewers(board_after, attacker_side=mover))

    # Hanging target captured on this move (from board_before, respecting pinned defenders!)
    if board_before.is_capture(move) and not board_before.is_en_passant(move):
        motifs.extend(
            detect_hanging_pieces(
                board_before,
                vulnerable_side=enemy,
                only_square=move.to_square,
            )
        )

    # Pieces of mover left hanging after this move (if not already checkmate)
    if not board_after.is_checkmate():
        motifs.extend(detect_hanging_pieces(board_after, vulnerable_side=mover))

    # Sound sacrifice adjudicated by Stockfish PV / Win% / mate
    motifs.extend(
        detect_sacrifice(
            board_before,
            move,
            pv_uci=pv_uci,
            win_pct_before=win_pct_before,
            win_pct_after=win_pct_after,
            mate_after=mate_after,
        )
    )

    # Advanced pawn created by the move
    motifs.extend(detect_advanced_pawns(board_after, side=mover, only_square=move.to_square))

    # Missed forced mate
    motifs.extend(
        detect_missed_mate(
            board_before,
            move,
            mate_before=mate_before,
            mate_after=mate_after,
        )
    )

    return _dedupe_and_sort(motifs)
