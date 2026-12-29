"""Clean-room Layer 3 positional factor extractors with Win%-delta Sign-Agreement filtering."""

from __future__ import annotations

from dataclasses import dataclass

import chess

from backend.app.analysis.openings import classify_game_phase
from backend.app.analysis.tactics import (
    is_passed_pawn,
    legal_attackers,
    pinned_pseudo_attackers,
    static_exchange_evaluation,
)
from backend.app.schemas import (
    GamePhase,
    PositionalDeltaReport,
    PositionalFactor,
    Side,
    SquareTension,
)

POSITIONAL_PIECE_VALUES: dict[chess.PieceType, float] = {
    chess.PAWN: 1.0,
    chess.KNIGHT: 3.0,
    chess.BISHOP: 3.25,
    chess.ROOK: 5.0,
    chess.QUEEN: 9.0,
    chess.KING: 0.0,
}

_TROPISM_WEIGHTS: dict[chess.PieceType, float] = {
    chess.QUEEN: 4.0,
    chess.ROOK: 2.5,
    chess.BISHOP: 1.5,
    chess.KNIGHT: 1.5,
}

_HOME_MINOR_SQUARES: dict[chess.Color, frozenset[chess.Square]] = {
    chess.WHITE: frozenset({chess.B1, chess.C1, chess.F1, chess.G1}),
    chess.BLACK: frozenset({chess.B8, chess.C8, chess.F8, chess.G8}),
}

_CENTER_16_MASK: int = 0
for _f in (2, 3, 4, 5):  # files c, d, e, f
    for _r in (2, 3, 4, 5):  # ranks 3, 4, 5, 6
        _CENTER_16_MASK |= chess.BB_SQUARES[chess.square(_f, _r)]

_WHITE_OPP_HALF_MASK: int = (
    chess.BB_RANK_5 | chess.BB_RANK_6 | chess.BB_RANK_7 | chess.BB_RANK_8
)
_BLACK_OPP_HALF_MASK: int = (
    chess.BB_RANK_1 | chess.BB_RANK_2 | chess.BB_RANK_3 | chess.BB_RANK_4
)

SIGN_FILTER_THRESHOLD = 3.0


@dataclass(frozen=True, slots=True)
class PawnStructureStats:
    """Explicit pawn structure classification for one side."""

    isolated: tuple[str, ...]
    doubled: tuple[str, ...]
    doubled_excess: int
    backward: tuple[str, ...]
    passed: tuple[str, ...]
    score: float


@dataclass(frozen=True, slots=True)
class FileControlStats:
    """Rooks and queens occupying open and semi-open files for one side."""

    open_files: tuple[str, ...]
    semi_open_files: tuple[str, ...]
    score: float


@dataclass(frozen=True, slots=True)
class KingSafetyStats:
    """Pawn shield and Chebyshev king tropism metrics for one side."""

    pawn_shield_score: float
    tropism_danger: float
    score: float
    summary: str


def _side_name(color: chess.Color) -> Side:
    return "white" if color == chess.WHITE else "black"


def _piece_token(color: chess.Color, piece_type: chess.PieceType, sq: chess.Square) -> str:
    return f"{_side_name(color)} {chess.piece_name(piece_type)} on {chess.square_name(sq)}"


def _chebyshev_distance(sq_a: chess.Square, sq_b: chess.Square) -> int:
    return max(
        abs(chess.square_file(sq_a) - chess.square_file(sq_b)),
        abs(chess.square_rank(sq_a) - chess.square_rank(sq_b)),
    )


def material_balance(board: chess.Board, pov: chess.Color) -> float:
    """Compute material balance from pov using P=1, N=3, B=3.25, R=5, Q=9."""
    total = 0.0
    for piece_type, value in POSITIONAL_PIECE_VALUES.items():
        if value == 0.0:
            continue
        mine = chess.popcount(board.pieces_mask(piece_type, pov))
        theirs = chess.popcount(board.pieces_mask(piece_type, not pov))
        total += (mine - theirs) * value
    return round(total, 4)


def development_score(board: chess.Board, color: chess.Color) -> float:
    """Score minor-piece development off home squares plus castling status."""
    home_sqs = _HOME_MINOR_SQUARES[color]
    undeveloped = 0
    for sq in home_sqs:
        piece = board.piece_at(sq)
        if piece is not None and piece.color == color and piece.piece_type in (
            chess.KNIGHT,
            chess.BISHOP,
        ):
            undeveloped += 1

    king_sq = board.king(color)
    castled = False
    if king_sq is not None:
        home_rank = 0 if color == chess.WHITE else 7
        if chess.square_rank(king_sq) == home_rank:
            kf = chess.square_file(king_sq)
            if kf in (6, 7):
                # Kingside castled posture (king on g/h, rook inside on e/f/g)
                for rf in (5, 6):
                    rook_sq = chess.square(rf, home_rank)
                    rp = board.piece_at(rook_sq)
                    if rf != kf and rp is not None and rp.color == color and rp.piece_type == chess.ROOK:
                        castled = True
                        break
            elif kf in (1, 2):
                # Queenside castled posture (king on b/c, rook inside on c/d)
                for rf in (2, 3):
                    rook_sq = chess.square(rf, home_rank)
                    rp = board.piece_at(rook_sq)
                    if rf != kf and rp is not None and rp.color == color and rp.piece_type == chess.ROOK:
                        castled = True
                        break

    if castled:
        castling_bonus = 1.5
    elif board.has_castling_rights(color):
        castling_bonus = 0.5
    else:
        castling_bonus = 0.0

    return round((4 - undeveloped) + castling_bonus, 4)


def development_lead(board: chess.Board, pov: chess.Color) -> float:
    """Return pov's development advantage over the opponent."""
    return round(development_score(board, pov) - development_score(board, not pov), 4)


def legal_move_mobility(
    board: chess.Board,
    color: chess.Color,
    *,
    exclude_reverse_of: chess.Move | None = None,
) -> int:
    """Count legal moves for color, excluding trivial back-and-forth reversals."""
    sim = board.copy(stack=False)
    if sim.turn != color:
        # Clearing ep_square avoids illegal off-turn en passant artifacts during mobility probe.
        sim.turn = color
        sim.ep_square = None

    count = 0
    for move in sim.legal_moves:
        target = sim.piece_at(move.to_square)
        if target is not None and target.piece_type == chess.KING:
            continue
        if (
            exclude_reverse_of is not None
            and move.from_square == exclude_reverse_of.to_square
            and move.to_square == exclude_reverse_of.from_square
            and move.promotion is None
        ):
            continue
        count += 1
    return count


def controlled_squares_space(board: chess.Board, color: chess.Color) -> int:
    """Count unique central and opponent-half squares legally controlled by color."""
    opp_half = _WHITE_OPP_HALF_MASK if color == chess.WHITE else _BLACK_OPP_HALF_MASK
    space_mask = _CENTER_16_MASK | opp_half
    controlled = 0
    for sq in chess.SquareSet(space_mask):
        if legal_attackers(board, color, sq):
            controlled += 1
    return controlled


def analyze_piece_tension(board: chess.Board) -> list[SquareTension]:
    """Return explicit legal attackers, legal defenders, and SEE on every contested square."""
    tensions: list[SquareTension] = []
    for sq in sorted(chess.SquareSet(board.occupied)):
        piece = board.piece_at(sq)
        if piece is None or piece.piece_type == chess.KING:
            continue
        owner = piece.color
        attacker_color = not owner
        att_sqs = legal_attackers(board, attacker_color, sq)
        if not att_sqs:
            continue

        def_sqs = legal_attackers(board, owner, sq)
        pinned_defs = pinned_pseudo_attackers(board, owner, sq)
        pinned_atts = pinned_pseudo_attackers(board, attacker_color, sq)
        pinned_all = sorted(set(pinned_defs) | set(pinned_atts))
        see_cp = static_exchange_evaluation(board, sq, attacker_color=attacker_color)

        tensions.append(
            SquareTension(
                square=chess.square_name(sq),
                occupant=_piece_token(owner, piece.piece_type, sq),
                owner=_side_name(owner),
                attackers=[
                    _piece_token(attacker_color, board.piece_at(s).piece_type, s)  # type: ignore[union-attr]
                    for s in att_sqs
                ],
                defenders=[
                    _piece_token(owner, board.piece_at(s).piece_type, s)  # type: ignore[union-attr]
                    for s in def_sqs
                ],
                pinned_non_recapturers=[
                    _piece_token(board.piece_at(s).color, board.piece_at(s).piece_type, s)  # type: ignore[union-attr]
                    for s in pinned_all
                ],
                see_cp=see_cp,
                is_hanging=see_cp > 0,
            )
        )

    tensions.sort(key=lambda t: (not t.is_hanging, -t.see_cp, t.square))
    return tensions


def analyze_king_safety(board: chess.Board, color: chess.Color) -> KingSafetyStats:
    """Compute pawn shield quality on the king's wing and piece-weighted Chebyshev tropism."""
    king_sq = board.king(color)
    if king_sq is None:
        return KingSafetyStats(
            pawn_shield_score=0.0,
            tropism_danger=0.0,
            score=0.0,
            summary=f"{_side_name(color).capitalize()} king missing.",
        )

    enemy = not color
    direction = 1 if color == chess.WHITE else -1
    king_file = chess.square_file(king_sq)
    king_rank = chess.square_rank(king_sq)
    own_pawns = board.pieces_mask(chess.PAWN, color)

    shield_rank_1 = king_rank + direction
    shield_rank_2 = king_rank + 2 * direction
    shield_score = 0.0
    shield_count = 0

    for f_idx in (king_file - 1, king_file, king_file + 1):
        if not (0 <= f_idx <= 7):
            continue
        found = False
        if 0 <= shield_rank_1 <= 7 and (
            own_pawns & chess.BB_SQUARES[chess.square(f_idx, shield_rank_1)]
        ):
            shield_score += 1.0
            shield_count += 1
            found = True
        elif 0 <= shield_rank_2 <= 7 and (
            own_pawns & chess.BB_SQUARES[chess.square(f_idx, shield_rank_2)]
        ):
            shield_score += 0.75
            shield_count += 1
            found = True
        if not found:
            shield_score += 0.0

    # Penalize king exposed beyond the back two ranks
    home_distance = king_rank if color == chess.WHITE else (7 - king_rank)
    exposure_penalty = 1.5 if home_distance >= 2 else 0.0

    tropism_danger = 0.0
    for piece_type, weight in _TROPISM_WEIGHTS.items():
        for sq in board.pieces(piece_type, enemy):
            dist = _chebyshev_distance(sq, king_sq)
            proximity = (8 - dist) / 7.0
            tropism_danger += weight * proximity

    total = round(shield_score - exposure_penalty - tropism_danger, 4)
    summary = (
        f"{_side_name(color).capitalize()} king on {chess.square_name(king_sq)}: "
        f"pawn shield {shield_count}/3 ({shield_score:.2f}), "
        f"enemy tropism danger {tropism_danger:.2f}"
        + (f", exposed rank penalty -{exposure_penalty:.1f}" if exposure_penalty else "")
        + "."
    )
    return KingSafetyStats(
        pawn_shield_score=round(shield_score - exposure_penalty, 4),
        tropism_danger=round(tropism_danger, 4),
        score=total,
        summary=summary,
    )


def analyze_pawn_structure(board: chess.Board, color: chess.Color) -> PawnStructureStats:
    """Detect isolated, doubled, strictly backward, and passed pawns for one side."""
    enemy = not color
    direction = 1 if color == chess.WHITE else -1
    own_pawns_mask = board.pieces_mask(chess.PAWN, color)
    own_pawn_sqs = sorted(chess.SquareSet(own_pawns_mask))

    pawns_by_file: dict[int, list[chess.Square]] = {f: [] for f in range(8)}
    for sq in own_pawn_sqs:
        pawns_by_file[chess.square_file(sq)].append(sq)

    isolated: list[str] = []
    doubled: list[str] = []
    backward: list[str] = []
    passed: list[str] = []
    doubled_excess = 0

    for f_idx, sqs in pawns_by_file.items():
        if len(sqs) >= 2:
            doubled_excess += len(sqs) - 1
            doubled.extend(chess.square_name(s) for s in sqs)

    for sq in own_pawn_sqs:
        f_idx = chess.square_file(sq)
        r_idx = chess.square_rank(sq)
        sq_name = chess.square_name(sq)

        adj_pawns: list[chess.Square] = []
        for adj_f in (f_idx - 1, f_idx + 1):
            if 0 <= adj_f <= 7:
                adj_pawns.extend(pawns_by_file[adj_f])

        if not adj_pawns:
            isolated.append(sq_name)
        else:
            # Strict backward pawn check:
            # 1) No adjacent friendly pawn at the same rank or behind (cannot advance to defend)
            has_adjacent_support = any(
                (chess.square_rank(a) <= r_idx)
                if color == chess.WHITE
                else (chess.square_rank(a) >= r_idx)
                for a in adj_pawns
            )
            # 2) Stop square exists and is controlled by an enemy pawn
            stop_rank = r_idx + direction
            if not has_adjacent_support and 0 <= stop_rank <= 7:
                stop_sq = chess.square(f_idx, stop_rank)
                enemy_pawn_attackers = [
                    a_sq
                    for a_sq in board.attackers(enemy, stop_sq)
                    if board.piece_at(a_sq) is not None
                    and board.piece_at(a_sq).piece_type == chess.PAWN  # type: ignore[union-attr]
                ]
                if enemy_pawn_attackers:
                    backward.append(sq_name)

        if is_passed_pawn(board, sq):
            passed.append(sq_name)

    score = round(
        1.0 * len(passed)
        - 0.5 * len(isolated)
        - 0.5 * doubled_excess
        - 0.4 * len(backward),
        4,
    )
    return PawnStructureStats(
        isolated=tuple(isolated),
        doubled=tuple(doubled),
        doubled_excess=doubled_excess,
        backward=tuple(backward),
        passed=tuple(passed),
        score=score,
    )


def analyze_file_control(board: chess.Board, color: chess.Color) -> FileControlStats:
    """Detect rooks and queens occupying open and semi-open files for one side."""
    enemy = not color
    own_pawns = board.pieces_mask(chess.PAWN, color)
    opp_pawns = board.pieces_mask(chess.PAWN, enemy)
    own_rooks = board.pieces_mask(chess.ROOK, color)
    own_queens = board.pieces_mask(chess.QUEEN, color)

    open_files: list[str] = []
    semi_open_files: list[str] = []
    score = 0.0

    for f_idx in range(8):
        file_mask = chess.BB_FILES[f_idx]
        rook_count = chess.popcount(own_rooks & file_mask)
        queen_count = chess.popcount(own_queens & file_mask)
        if rook_count == 0 and queen_count == 0:
            continue

        file_name = chess.FILE_NAMES[f_idx]
        has_own_pawn = bool(own_pawns & file_mask)
        has_opp_pawn = bool(opp_pawns & file_mask)

        if not has_own_pawn and not has_opp_pawn:
            open_files.append(file_name)
            score += rook_count * 1.0 + queen_count * 0.75
        elif not has_own_pawn and has_opp_pawn:
            semi_open_files.append(file_name)
            score += rook_count * 0.5 + queen_count * 0.35

    return FileControlStats(
        open_files=tuple(open_files),
        semi_open_files=tuple(semi_open_files),
        score=round(score, 4),
    )


def find_knight_outposts(board: chess.Board, color: chess.Color) -> list[str]:
    """Find knight outposts on ranks 4-6 (White) or 3-5 (Black), pawn-supported and safe from enemy pawns."""
    enemy = not color
    valid_ranks = (3, 4, 5) if color == chess.WHITE else (2, 3, 4)
    enemy_pawns_mask = board.pieces_mask(chess.PAWN, enemy)
    outposts: list[str] = []

    for sq in sorted(board.pieces(chess.KNIGHT, color)):
        r_idx = chess.square_rank(sq)
        if r_idx not in valid_ranks:
            continue

        # Must be supported by at least one friendly pawn
        supported = any(
            board.piece_at(a_sq) is not None
            and board.piece_at(a_sq).piece_type == chess.PAWN  # type: ignore[union-attr]
            for a_sq in board.attackers(color, sq)
        )
        if not supported:
            continue

        # Must be unattackable by any enemy pawn (currently or by future advance)
        f_idx = chess.square_file(sq)
        attackable_mask = 0
        rank_range = range(r_idx + 1, 8) if color == chess.WHITE else range(0, r_idx)
        for adj_f in (f_idx - 1, f_idx + 1):
            if 0 <= adj_f <= 7:
                for check_r in rank_range:
                    attackable_mask |= chess.BB_SQUARES[chess.square(adj_f, check_r)]

        if enemy_pawns_mask & attackable_mask:
            continue

        outposts.append(chess.square_name(sq))

    return outposts


def _build_pawn_facts(stats: PawnStructureStats, color: chess.Color) -> list[str]:
    side = _side_name(color).capitalize()
    facts: list[str] = []
    if stats.isolated:
        facts.append(f"{side} isolated pawn(s): {', '.join(stats.isolated)}.")
    if stats.doubled:
        facts.append(f"{side} doubled pawn(s): {', '.join(stats.doubled)}.")
    if stats.backward:
        facts.append(f"{side} backward pawn(s): {', '.join(stats.backward)}.")
    if stats.passed:
        facts.append(f"{side} passed pawn(s): {', '.join(stats.passed)}.")
    return facts


def _build_file_facts(stats: FileControlStats, color: chess.Color) -> list[str]:
    side = _side_name(color).capitalize()
    facts: list[str] = []
    if stats.open_files:
        facts.append(f"{side} heavy piece(s) on open file(s): {', '.join(stats.open_files)}.")
    if stats.semi_open_files:
        facts.append(
            f"{side} heavy piece(s) on semi-open file(s): {', '.join(stats.semi_open_files)}."
        )
    return facts


def apply_sign_agreement_filter(
    factors: list[PositionalFactor],
    win_delta: float,
    *,
    threshold: float = SIGN_FILTER_THRESHOLD,
) -> tuple[list[PositionalFactor], list[PositionalFactor], bool]:
    """Filter out positional factors whose direction contradicts Stockfish's Win% swing.

    - If win_delta <= -threshold (played move lost Win%): suppress all factors with
      favors_mover == True (positive claims on a bad move).
    - If win_delta >= +threshold (played move clearly improved Win%): suppress all
      factors with favors_mover == False (negative claims contradicting a strong move).
    """
    if win_delta <= -threshold:
        kept = [f for f in factors if not f.favors_mover]
        suppressed = [f for f in factors if f.favors_mover]
        return kept, suppressed, True

    if win_delta >= threshold:
        kept = [f for f in factors if f.favors_mover]
        suppressed = [f for f in factors if not f.favors_mover]
        return kept, suppressed, True

    return list(factors), [], False


def _make_factor(
    name: str,
    mover: chess.Color,
    before_val: float,
    after_val: float,
    description_fact: str,
) -> PositionalFactor | None:
    delta = round(after_val - before_val, 4)
    if abs(delta) < 1e-6:
        return None
    return PositionalFactor(
        name=name,
        side=_side_name(mover),
        before_val=round(before_val, 4),
        after_val=round(after_val, 4),
        delta=delta,
        favors_mover=delta > 0,
        description_fact=description_fact,
    )


def compute_positional_deltas(
    board_before: chess.Board,
    played_move: chess.Move,
    *,
    best_move: chess.Move | None = None,
    game_phase: GamePhase | None = None,
    win_pct_before: float,
    win_pct_after: float,
    exclude_reverse_of: chess.Move | None = None,
) -> PositionalDeltaReport:
    """Compare board_before against board_after_played (and optionally best_move) and filter by Win% swing."""
    if played_move not in board_before.legal_moves:
        raise ValueError(
            f"Illegal played move {played_move.uci()} for FEN {board_before.fen()!r}"
        )
    if best_move is not None and best_move not in board_before.legal_moves:
        raise ValueError(
            f"Illegal best move {best_move.uci()} for FEN {board_before.fen()!r}"
        )

    mover = board_before.turn
    enemy = not mover
    phase = game_phase if game_phase is not None else classify_game_phase(board_before)

    board_after_played = board_before.copy(stack=False)
    board_after_played.push(played_move)
    played_san = board_before.san(played_move)

    board_after_best: chess.Board | None = None
    best_san: str | None = None
    if best_move is not None and best_move != played_move:
        board_after_best = board_before.copy(stack=False)
        board_after_best.push(best_move)
        best_san = board_before.san(best_move)

    raw_factors: list[PositionalFactor] = []

    # 1. Material balance (P=1, N=3, B=3.25, R=5, Q=9)
    mat_before = material_balance(board_before, mover)
    mat_after = material_balance(board_after_played, mover)
    mat_factor = _make_factor(
        "material_balance",
        mover,
        mat_before,
        mat_after,
        (
            f"Material balance shifted from {mat_before:+.2f} to {mat_after:+.2f} "
            f"({mat_after - mat_before:+.2f}) after {played_san}."
        ),
    )
    if mat_factor is not None:
        raw_factors.append(mat_factor)

    if board_after_best is not None and best_san is not None:
        mat_best = material_balance(board_after_best, mover)
        if abs(mat_after - mat_best) >= 1e-6:
            vs_best = _make_factor(
                "material_vs_best",
                mover,
                mat_best,
                mat_after,
                (
                    f"After {played_san} material is {mat_after:+.2f} vs "
                    f"{mat_best:+.2f} after {best_san} ({mat_after - mat_best:+.2f})."
                ),
            )
            if vs_best is not None:
                raw_factors.append(vs_best)

    # 2. Development lead (opening / middlegame only)
    if phase in ("opening", "middlegame"):
        dev_before = development_lead(board_before, mover)
        dev_after = development_lead(board_after_played, mover)
        dev_factor = _make_factor(
            "development_lead",
            mover,
            dev_before,
            dev_after,
            (
                f"Development lead changed from {dev_before:+.2f} to {dev_after:+.2f} "
                f"({dev_after - dev_before:+.2f}) after {played_san}."
            ),
        )
        if dev_factor is not None:
            raw_factors.append(dev_factor)

    # 3. Legal move mobility (balance vs opponent, excluding trivial reverse moves)
    mob_before = float(
        legal_move_mobility(board_before, mover, exclude_reverse_of=exclude_reverse_of)
        - legal_move_mobility(board_before, enemy)
    )
    mob_after = float(
        legal_move_mobility(board_after_played, mover, exclude_reverse_of=played_move)
        - legal_move_mobility(board_after_played, enemy)
    )
    mob_factor = _make_factor(
        "legal_move_mobility",
        mover,
        mob_before,
        mob_after,
        (
            f"Legal-move mobility balance changed from {mob_before:+.0f} to {mob_after:+.0f} "
            f"({mob_after - mob_before:+.0f}) after {played_san}."
        ),
    )
    if mob_factor is not None:
        raw_factors.append(mob_factor)

    # 4. Controlled squares space (central + opponent-half legally controlled squares)
    space_before = float(
        controlled_squares_space(board_before, mover)
        - controlled_squares_space(board_before, enemy)
    )
    space_after = float(
        controlled_squares_space(board_after_played, mover)
        - controlled_squares_space(board_after_played, enemy)
    )
    space_factor = _make_factor(
        "controlled_squares_space",
        mover,
        space_before,
        space_after,
        (
            f"Central/opponent-half square control shifted from {space_before:+.0f} to "
            f"{space_after:+.0f} ({space_after - space_before:+.0f}) after {played_san}."
        ),
    )
    if space_factor is not None:
        raw_factors.append(space_factor)

    # 5. Piece tension (explicit legal attackers/defenders on contested squares)
    tension_after = analyze_piece_tension(board_after_played)
    hanging_own_after = sum(
        t.see_cp for t in tension_after if t.owner == _side_name(mover) and t.is_hanging
    )
    hanging_opp_after = sum(
        t.see_cp for t in tension_after if t.owner == _side_name(enemy) and t.is_hanging
    )
    tension_before = analyze_piece_tension(board_before)
    hanging_own_before = sum(
        t.see_cp for t in tension_before if t.owner == _side_name(mover) and t.is_hanging
    )
    hanging_opp_before = sum(
        t.see_cp for t in tension_before if t.owner == _side_name(enemy) and t.is_hanging
    )
    tension_bal_before = float(hanging_opp_before - hanging_own_before)
    tension_bal_after = float(hanging_opp_after - hanging_own_after)
    tension_factor = _make_factor(
        "piece_tension",
        mover,
        tension_bal_before,
        tension_bal_after,
        (
            f"Net SEE hanging tension shifted from {tension_bal_before:+.0f} cp to "
            f"{tension_bal_after:+.0f} cp after {played_san}."
        ),
    )
    if tension_factor is not None:
        raw_factors.append(tension_factor)

    # 6. King safety (pawn shield + Chebyshev king tropism)
    ks_mover_before = analyze_king_safety(board_before, mover)
    ks_enemy_before = analyze_king_safety(board_before, enemy)
    ks_mover_after = analyze_king_safety(board_after_played, mover)
    ks_enemy_after = analyze_king_safety(board_after_played, enemy)
    ks_before = ks_mover_before.score - ks_enemy_before.score
    ks_after = ks_mover_after.score - ks_enemy_after.score
    ks_factor = _make_factor(
        "king_safety",
        mover,
        ks_before,
        ks_after,
        (
            f"King safety balance shifted from {ks_before:+.2f} to {ks_after:+.2f} "
            f"({ks_after - ks_before:+.2f}) after {played_san}."
        ),
    )
    if ks_factor is not None:
        raw_factors.append(ks_factor)

    # 7. Pawn structure (isolated, doubled, strict backward, passed)
    ps_mover_before = analyze_pawn_structure(board_before, mover)
    ps_enemy_before = analyze_pawn_structure(board_before, enemy)
    ps_mover_after = analyze_pawn_structure(board_after_played, mover)
    ps_enemy_after = analyze_pawn_structure(board_after_played, enemy)
    ps_before = ps_mover_before.score - ps_enemy_before.score
    ps_after = ps_mover_after.score - ps_enemy_after.score
    ps_factor = _make_factor(
        "pawn_structure",
        mover,
        ps_before,
        ps_after,
        (
            f"Pawn structure balance shifted from {ps_before:+.2f} to {ps_after:+.2f} "
            f"({ps_after - ps_before:+.2f}) after {played_san}."
        ),
    )
    if ps_factor is not None:
        raw_factors.append(ps_factor)

    # 8. Open & semi-open files (rooks and queens)
    fc_mover_before = analyze_file_control(board_before, mover)
    fc_enemy_before = analyze_file_control(board_before, enemy)
    fc_mover_after = analyze_file_control(board_after_played, mover)
    fc_enemy_after = analyze_file_control(board_after_played, enemy)
    fc_before = fc_mover_before.score - fc_enemy_before.score
    fc_after = fc_mover_after.score - fc_enemy_after.score
    fc_factor = _make_factor(
        "open_files",
        mover,
        fc_before,
        fc_after,
        (
            f"Open/semi-open file control shifted from {fc_before:+.2f} to {fc_after:+.2f} "
            f"({fc_after - fc_before:+.2f}) after {played_san}."
        ),
    )
    if fc_factor is not None:
        raw_factors.append(fc_factor)

    # 9. Knight outposts
    op_mover_before = find_knight_outposts(board_before, mover)
    op_enemy_before = find_knight_outposts(board_before, enemy)
    op_mover_after = find_knight_outposts(board_after_played, mover)
    op_enemy_after = find_knight_outposts(board_after_played, enemy)
    op_before = float(len(op_mover_before) - len(op_enemy_before))
    op_after = float(len(op_mover_after) - len(op_enemy_after))
    op_factor = _make_factor(
        "knight_outposts",
        mover,
        op_before,
        op_after,
        (
            f"Knight outpost balance shifted from {op_before:+.0f} to {op_after:+.0f} "
            f"({op_after - op_before:+.0f}) after {played_san}."
        ),
    )
    if op_factor is not None:
        raw_factors.append(op_factor)

    win_delta = round(win_pct_after - win_pct_before, 4)
    kept, suppressed, applied = apply_sign_agreement_filter(raw_factors, win_delta)

    pawn_facts = _build_pawn_facts(ps_mover_after, mover) + _build_pawn_facts(ps_enemy_after, enemy)
    file_facts = _build_file_facts(fc_mover_after, mover) + _build_file_facts(fc_enemy_after, enemy)
    outpost_facts: list[str] = []
    if op_mover_after:
        outpost_facts.append(
            f"{_side_name(mover).capitalize()} knight outpost(s): {', '.join(op_mover_after)}."
        )
    if op_enemy_after:
        outpost_facts.append(
            f"{_side_name(enemy).capitalize()} knight outpost(s): {', '.join(op_enemy_after)}."
        )
    king_safety_facts = [ks_mover_after.summary, ks_enemy_after.summary]

    return PositionalDeltaReport(
        win_delta=win_delta,
        sign_filter_applied=applied,
        factors=kept,
        suppressed_factors=suppressed,
        suppressed_factors_count=len(suppressed),
        piece_tension=tension_after,
        pawn_structure_facts=pawn_facts,
        file_control_facts=file_facts,
        outpost_facts=outpost_facts,
        king_safety_facts=king_safety_facts,
    )
