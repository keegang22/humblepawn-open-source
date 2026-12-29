"""11. Ranking-blind positional, structural, king-safety, endgame, and rules-only comparison module.

Architectural boundary (strictly ranking-blind):
- Function signatures MUST NOT accept EvaluationScore, RegretBounds, or move grades.
- MUST NOT import eval_norm, decision, stability, comm_plan, or LLM adapters.
- Emits PositionalFeature strictly for ACTIVE concepts in configs/concepts_registry.yaml.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import chess

from chess_coach.config import load_settings
from chess_coach.contracts.chess_domain import (
    DecisionAction,
    PositionHistory,
    PositionState,
    identity_digest,
)
from chess_coach.contracts.epistemic import (
    AttributionStatus,
    EvidenceTag,
    ExplanatoryRelation,
    MechanismStatus,
    Quantifier,
    RankingVerdict,
    Scope,
    Source,
    Status,
)
from chess_coach.contracts.reasoning import (
    FeatureDifference,
    PermittedClaimStrength,
    PositionalFeature,
)
from chess_coach.state import board_from_history

CENTER_SQUARES = (chess.D4, chess.D5, chess.E4, chess.E5)
FILE_MASKS = tuple(chess.BB_FILES[i] for i in range(8))


@dataclass(frozen=True)
class RulesOnlyComparison:
    """Rules-only comparison between two legal candidate moves/lines (no engine required)."""

    root_position_id: str
    root_history_id: str
    action_a_id: str
    action_b_id: str
    feature_differences: tuple[FeatureDifference, ...]
    legality_matrix: dict[str, dict[str, bool]]
    claim_strength: PermittedClaimStrength


def square_control_summary(board: chess.Board, color: chess.Color) -> dict[str, tuple[str, ...]]:
    """Map each square name to the sorted squares of `color`'s pieces geometrically controlling it."""
    summary: dict[str, tuple[str, ...]] = {}
    for sq in chess.SQUARES:
        atks = tuple(sorted(chess.square_name(a) for a in board.attackers(color, sq)))
        if atks:
            summary[chess.square_name(sq)] = atks
    return summary


def legal_move_set(board: chess.Board) -> frozenset[str]:
    """Return the exact set of legal UCI moves on `board`."""
    return frozenset(move.uci() for move in board.legal_moves)


def _side_label(color: chess.Color) -> Literal["WHITE", "BLACK"]:
    return "WHITE" if color == chess.WHITE else "BLACK"


def _is_light_square(sq: chess.Square) -> bool:
    return (chess.square_file(sq) + chess.square_rank(sq)) % 2 == 1


def _pawn_front_span(sq: chess.Square, color: chess.Color) -> int:
    f = chess.square_file(sq)
    r = chess.square_rank(sq)
    mask = 0
    ranks = range(r + 1, 8) if color == chess.WHITE else range(r - 1, -1, -1)
    for nr in ranks:
        for nf in range(max(0, f - 1), min(7, f + 1) + 1):
            mask |= chess.BB_SQUARES[chess.square(nf, nr)]
    return mask


def _adjacent_files_mask(file_idx: int) -> int:
    mask = 0
    if file_idx > 0:
        mask |= FILE_MASKS[file_idx - 1]
    if file_idx < 7:
        mask |= FILE_MASKS[file_idx + 1]
    return mask


def _extract_passed_pawns(board: chess.Board, color: chess.Color) -> tuple[chess.Square, ...]:
    enemy_pawns = int(board.pieces(chess.PAWN, not color))
    passed: list[chess.Square] = []
    for sq in sorted(board.pieces(chess.PAWN, color)):
        if (_pawn_front_span(sq, color) & enemy_pawns) == 0:
            passed.append(sq)
    return tuple(passed)


def extract_positional_features(
    state_or_history: PositionHistory | PositionState,
) -> tuple[PositionalFeature, ...]:
    """Extract strictly ranking-blind PositionalFeature contracts for all ACTIVE concepts.

    Never accepts scores, regrets, or move grades; returns an empty tuple if no active
    feature fires.
    """
    active = load_settings().concepts_registry.active_concept_ids()
    if isinstance(state_or_history, PositionHistory):
        board = board_from_history(state_or_history)
        pos_id = state_or_history.current_position.position_id
    else:
        board = chess.Board(state_or_history.fen_standard)
        pos_id = state_or_history.position_id

    features: list[PositionalFeature] = []

    def _emit(
        concept_id: str,
        color: chess.Color,
        squares: Sequence[str],
        pieces: Sequence[str],
        numeric_value: float | None,
        unit: str | None,
        *,
        source: Source = Source.SYMBOLIC_DETECTOR,
        relation: ExplanatoryRelation = ExplanatoryRelation.DIRECT_BOARD_CHANGE,
        conditions: tuple[str, ...] = (),
    ) -> None:
        if concept_id not in active:
            return
        sq_tuple = tuple(squares)
        pc_tuple = tuple(pieces)
        side = _side_label(color)
        fid = identity_digest(
            "positional_feature",
            concept_id,
            pos_id,
            side,
            sq_tuple,
            pc_tuple,
            numeric_value,
            unit,
        )
        features.append(
            PositionalFeature(
                feature_id=fid,
                concept_id=concept_id,
                position_id=pos_id,
                side=side,
                squares=sq_tuple,
                pieces=pc_tuple,
                numeric_value=numeric_value,
                unit=unit,
                ranking_blind=True,
                evidence_tag=EvidenceTag(
                    source=source,
                    scope=Scope.CURRENT_POSITION,
                    status=Status.VERIFIED,
                    quantifier=Quantifier.EXISTS,
                    relation=relation,
                    conditions=conditions,
                ),
            )
        )

    white_pawns_bb = int(board.pieces(chess.PAWN, chess.WHITE))
    black_pawns_bb = int(board.pieces(chess.PAWN, chess.BLACK))
    queenless = not board.pieces(chess.QUEEN, chess.WHITE) and not board.pieces(
        chess.QUEEN, chess.BLACK
    )

    for color in (chess.WHITE, chess.BLACK):
        opp = not color
        own_pawns = board.pieces(chess.PAWN, color)
        own_pawns_bb = int(own_pawns)
        opp_pawns_bb = int(board.pieces(chess.PAWN, opp))

        # --- POSITIONAL PLAY ---
        if "central_control" in active:
            controlled = tuple(
                chess.square_name(sq)
                for sq in CENTER_SQUARES
                if board.attackers(color, sq)
            )
            if controlled:
                _emit(
                    "central_control",
                    color,
                    controlled,
                    (),
                    float(len(controlled)),
                    "squares",
                )

        if "bishop_pair" in active:
            own_bishops = sorted(board.pieces(chess.BISHOP, color))
            opp_bishops = sorted(board.pieces(chess.BISHOP, opp))
            own_has_pair = (
                len(own_bishops) >= 2
                and any(_is_light_square(s) for s in own_bishops)
                and any(not _is_light_square(s) for s in own_bishops)
            )
            opp_has_pair = (
                len(opp_bishops) >= 2
                and any(_is_light_square(s) for s in opp_bishops)
                and any(not _is_light_square(s) for s in opp_bishops)
            )
            if own_has_pair and not opp_has_pair:
                _emit(
                    "bishop_pair",
                    color,
                    tuple(chess.square_name(s) for s in own_bishops),
                    tuple("B" if color == chess.WHITE else "b" for _ in own_bishops),
                    2.0,
                    "bishops",
                )

        if "open_file" in active and color == chess.WHITE:
            for file_idx in range(8):
                if ((white_pawns_bb | black_pawns_bb) & FILE_MASKS[file_idx]) == 0:
                    fname = chess.FILE_NAMES[file_idx]
                    _emit(
                        "open_file",
                        color,
                        (f"{fname}1", f"{fname}8"),
                        (),
                        1.0,
                        "files",
                        conditions=(f"file:{fname}",),
                    )

        if "semi_open_file" in active:
            for file_idx in range(8):
                if (own_pawns_bb & FILE_MASKS[file_idx]) == 0 and (
                    opp_pawns_bb & FILE_MASKS[file_idx]
                ) != 0:
                    fname = chess.FILE_NAMES[file_idx]
                    _emit(
                        "semi_open_file",
                        color,
                        (f"{fname}1", f"{fname}8"),
                        (),
                        1.0,
                        "files",
                        conditions=(f"file:{fname}",),
                    )

        if "effective_mobility" in active and board.turn == color:
            non_king_moves = [
                mv
                for mv in board.legal_moves
                if (p := board.piece_at(mv.from_square)) is not None
                and p.piece_type != chess.KING
            ]
            if non_king_moves:
                active_sqs = tuple(
                    sorted({chess.square_name(mv.from_square) for mv in non_king_moves})
                )
                _emit(
                    "effective_mobility",
                    color,
                    active_sqs,
                    (),
                    float(len(non_king_moves)),
                    "legal_moves",
                    source=Source.CHESS_RULES,
                )

        if "outpost_square" in active:
            target_ranks = (3, 4, 5) if color == chess.WHITE else (2, 3, 4)
            outposts: list[str] = []
            for rank in target_ranks:
                for file_idx in range(8):
                    sq = chess.square(file_idx, rank)
                    # Defended by a friendly pawn?
                    pawn_attackers = board.attackers(color, sq) & own_pawns
                    if not pawn_attackers:
                        continue
                    # No enemy pawn on adjacent files ahead (capable of attacking sq)
                    adj_mask = _adjacent_files_mask(file_idx)
                    ahead_ranks = (
                        range(rank + 1, 8)
                        if color == chess.WHITE
                        else range(rank - 1, -1, -1)
                    )
                    enemy_can_attack = False
                    for nr in ahead_ranks:
                        if opp_pawns_bb & adj_mask & chess.BB_RANKS[nr]:
                            enemy_can_attack = True
                            break
                    if not enemy_can_attack:
                        outposts.append(chess.square_name(sq))
            if outposts:
                _emit(
                    "outpost_square",
                    color,
                    tuple(sorted(outposts)),
                    (),
                    float(len(outposts)),
                    "squares",
                )

        if "piece_development" in active:
            home_rank = 0 if color == chess.WHITE else 7
            developed_sqs: list[str] = []
            developed_pcs: list[str] = []
            for pt in (chess.KNIGHT, chess.BISHOP):
                for sq in sorted(board.pieces(pt, color)):
                    if chess.square_rank(sq) != home_rank:
                        developed_sqs.append(chess.square_name(sq))
                        p = board.piece_at(sq)
                        if p is not None:
                            developed_pcs.append(p.symbol())
            if developed_sqs:
                _emit(
                    "piece_development",
                    color,
                    tuple(developed_sqs),
                    tuple(developed_pcs),
                    float(len(developed_sqs)),
                    "minor_pieces",
                )

        if "square_occupation_flexibility" in active:
            pairs = (
                ((chess.F2, chess.F3), (chess.C2, chess.C3))
                if color == chess.WHITE
                else ((chess.F7, chess.F6), (chess.C7, chess.C6))
            )
            for pawn_sq, adv_sq in pairs:
                pawn_piece = board.piece_at(pawn_sq)
                if pawn_piece is None or pawn_piece.color != color or pawn_piece.piece_type != chess.PAWN:
                    continue
                occupant = board.piece_at(adv_sq)
                if occupant is None:
                    _emit(
                        "square_occupation_flexibility",
                        color,
                        (chess.square_name(pawn_sq), chess.square_name(adv_sq)),
                        (pawn_piece.symbol(),),
                        1.0,
                        "vacant_advance_square",
                        source=Source.CHESS_RULES,
                        relation=ExplanatoryRelation.LEGALITY_CHANGE,
                        conditions=(f"advance_unobstructed:{chess.square_name(adv_sq)}",),
                    )
                else:
                    _emit(
                        "square_occupation_flexibility",
                        color,
                        (chess.square_name(pawn_sq), chess.square_name(adv_sq)),
                        (pawn_piece.symbol(), occupant.symbol()),
                        0.0,
                        "occupied_advance_square",
                        source=Source.CHESS_RULES,
                        relation=ExplanatoryRelation.LEGALITY_CHANGE,
                        conditions=(
                            f"advance_blocked_by:{occupant.symbol()}@{chess.square_name(adv_sq)}",
                        ),
                    )

        # --- PAWN STRUCTURE ---
        if "isolated_pawn" in active:
            iso = [
                chess.square_name(sq)
                for sq in sorted(own_pawns)
                if (own_pawns_bb & _adjacent_files_mask(chess.square_file(sq))) == 0
            ]
            if iso:
                _emit(
                    "isolated_pawn",
                    color,
                    tuple(iso),
                    tuple("P" if color == chess.WHITE else "p" for _ in iso),
                    float(len(iso)),
                    "pawns",
                )

        if "doubled_pawns" in active:
            for file_idx in range(8):
                file_pawns = sorted(
                    sq for sq in own_pawns if chess.square_file(sq) == file_idx
                )
                if len(file_pawns) >= 2:
                    _emit(
                        "doubled_pawns",
                        color,
                        tuple(chess.square_name(s) for s in file_pawns),
                        tuple("P" if color == chess.WHITE else "p" for _ in file_pawns),
                        float(len(file_pawns)),
                        "pawns",
                    )

        passed_sqs = _extract_passed_pawns(board, color)
        if "passed_pawn" in active and passed_sqs:
            _emit(
                "passed_pawn",
                color,
                tuple(chess.square_name(s) for s in passed_sqs),
                tuple("P" if color == chess.WHITE else "p" for _ in passed_sqs),
                float(len(passed_sqs)),
                "pawns",
            )

        if "connected_pawns" in active:
            conn: list[str] = []
            for sq in sorted(own_pawns):
                f = chess.square_file(sq)
                r = chess.square_rank(sq)
                adj_ok = False
                for nf in (f - 1, f + 1):
                    if 0 <= nf < 8:
                        for nr in (r - 1, r, r + 1):
                            if 0 <= nr < 8 and (
                                own_pawns_bb & chess.BB_SQUARES[chess.square(nf, nr)]
                            ):
                                adj_ok = True
                                break
                    if adj_ok:
                        break
                if adj_ok:
                    conn.append(chess.square_name(sq))
            if conn:
                _emit(
                    "connected_pawns",
                    color,
                    tuple(conn),
                    tuple("P" if color == chess.WHITE else "p" for _ in conn),
                    float(len(conn)),
                    "pawns",
                )

        if "pawn_islands" in active and own_pawns_bb:
            islands = 0
            in_island = False
            for file_idx in range(8):
                has_p = bool(own_pawns_bb & FILE_MASKS[file_idx])
                if has_p and not in_island:
                    islands += 1
                    in_island = True
                elif not has_p:
                    in_island = False
            _emit(
                "pawn_islands",
                color,
                tuple(chess.square_name(s) for s in sorted(own_pawns)),
                (),
                float(islands),
                "islands",
            )

        if "backward_pawn" in active:
            backward: list[str] = []
            step = 1 if color == chess.WHITE else -1
            for sq in sorted(own_pawns):
                f = chess.square_file(sq)
                r = chess.square_rank(sq)
                stop_r = r + step
                if not (0 <= stop_r < 8):
                    continue
                stop_sq = chess.square(f, stop_r)
                # No friendly pawn on adjacent files on or behind rank r
                adj_mask = _adjacent_files_mask(f)
                behind_ranks = range(0, r + 1) if color == chess.WHITE else range(r, 8)
                has_support_behind = any(
                    bool(own_pawns_bb & adj_mask & chess.BB_RANKS[br])
                    for br in behind_ranks
                )
                if has_support_behind:
                    continue
                # Must have at least one friendly pawn on adjacent files strictly ahead (else isolated)
                if (own_pawns_bb & adj_mask) == 0:
                    continue
                # Stop square controlled by enemy pawn
                enemy_pawn_attackers = board.attackers(opp, stop_sq) & board.pieces(
                    chess.PAWN, opp
                )
                if enemy_pawn_attackers:
                    backward.append(chess.square_name(sq))
            if backward:
                _emit(
                    "backward_pawn",
                    color,
                    tuple(backward),
                    tuple("P" if color == chess.WHITE else "p" for _ in backward),
                    float(len(backward)),
                    "pawns",
                )

        # --- KING SAFETY ---
        king_sq = board.king(color)
        if king_sq is not None:
            kf = chess.square_file(king_sq)
            kr = chess.square_rank(king_sq)

            if "castling_rights" in active:
                rights: list[str] = []
                if board.has_kingside_castling_rights(color):
                    rights.append("K" if color == chess.WHITE else "k")
                if board.has_queenside_castling_rights(color):
                    rights.append("Q" if color == chess.WHITE else "q")
                if rights:
                    _emit(
                        "castling_rights",
                        color,
                        (chess.square_name(king_sq),),
                        tuple(rights),
                        float(len(rights)),
                        "rights",
                        source=Source.CHESS_RULES,
                    )

            if "king_pawn_shelter" in active:
                shelter_ranks = (
                    (kr + 1, kr + 2) if color == chess.WHITE else (kr - 1, kr - 2)
                )
                shelter_sqs: list[str] = []
                for sr in shelter_ranks:
                    if not (0 <= sr < 8):
                        continue
                    for sf in range(max(0, kf - 1), min(7, kf + 1) + 1):
                        sq = chess.square(sf, sr)
                        if sq in own_pawns:
                            shelter_sqs.append(chess.square_name(sq))
                if shelter_sqs:
                    _emit(
                        "king_pawn_shelter",
                        color,
                        tuple(sorted(shelter_sqs)),
                        tuple("P" if color == chess.WHITE else "p" for _ in shelter_sqs),
                        float(len(shelter_sqs)),
                        "pawns",
                    )

            if "king_escape_squares" in active:
                escapes: list[str] = []
                for adj in sorted(board.attacks(king_sq)):
                    occ = board.piece_at(adj)
                    if occ is not None and occ.color == color:
                        continue
                    if not board.attackers(opp, adj):
                        escapes.append(chess.square_name(adj))
                _emit(
                    "king_escape_squares",
                    color,
                    tuple(escapes) if escapes else (chess.square_name(king_sq),),
                    ("K" if color == chess.WHITE else "k",),
                    float(len(escapes)),
                    "squares",
                    source=Source.CHESS_RULES,
                )

            if "open_lines_near_king" in active:
                open_king_files: list[str] = []
                for sf in range(max(0, kf - 1), min(7, kf + 1) + 1):
                    if (own_pawns_bb & FILE_MASKS[sf]) == 0:
                        open_king_files.append(f"{chess.FILE_NAMES[sf]}{kr + 1}")
                if open_king_files:
                    _emit(
                        "open_lines_near_king",
                        color,
                        tuple(sorted(open_king_files)),
                        (),
                        float(len(open_king_files)),
                        "files",
                    )

            # --- ENDGAMES ---
            if queenless and "king_activity" in active:
                dist = min(
                    max(
                        abs(kf - chess.square_file(c)),
                        abs(kr - chess.square_rank(c)),
                    )
                    for c in CENTER_SQUARES
                )
                centrality = float(3 - dist)
                _emit(
                    "king_activity",
                    color,
                    (chess.square_name(king_sq),),
                    ("K" if color == chess.WHITE else "k",),
                    centrality,
                    "center_proximity",
                )

        if "rook_behind_passed_pawn" in active:
            all_passed = [
                (sq, chess.WHITE) for sq in _extract_passed_pawns(board, chess.WHITE)
            ] + [(sq, chess.BLACK) for sq in _extract_passed_pawns(board, chess.BLACK)]
            for rsq in sorted(board.pieces(chess.ROOK, color)):
                rf = chess.square_file(rsq)
                rr = chess.square_rank(rsq)
                for psq, pcolor in all_passed:
                    if chess.square_file(psq) != rf:
                        continue
                    pr = chess.square_rank(psq)
                    is_behind = (pcolor == chess.WHITE and rr < pr) or (
                        pcolor == chess.BLACK and rr > pr
                    )
                    if is_behind:
                        _emit(
                            "rook_behind_passed_pawn",
                            color,
                            (chess.square_name(rsq), chess.square_name(psq)),
                            ("R" if color == chess.WHITE else "r",),
                            1.0,
                            "rooks",
                        )

    # Direct king opposition (queenless endgame)
    if queenless and "king_opposition" in active:
        wk = board.king(chess.WHITE)
        bk = board.king(chess.BLACK)
        if wk is not None and bk is not None:
            df = abs(chess.square_file(wk) - chess.square_file(bk))
            dr = abs(chess.square_rank(wk) - chess.square_rank(bk))
            if (df == 2 and dr == 0) or (df == 0 and dr == 2):
                holder = not board.turn
                _emit(
                    "king_opposition",
                    holder,
                    (chess.square_name(wk), chess.square_name(bk)),
                    ("K", "k"),
                    1.0,
                    "direct_opposition",
                    source=Source.CHESS_RULES,
                )

    features.sort(
        key=lambda f: (f.concept_id, f.side, f.squares, f.feature_id)
    )
    return tuple(features)


def _san_to_uci_if_legal(board: chess.Board, move_token: str) -> tuple[str | None, bool]:
    """Check whether a UCI or SAN probe move is legal on `board`."""
    try:
        mv = chess.Move.from_uci(move_token)
        if board.is_legal(mv):
            return mv.uci(), True
    except ValueError:
        pass
    try:
        mv = board.parse_san(move_token)
        if board.is_legal(mv):
            return mv.uci(), True
    except ValueError:
        pass
    return None, False


def _replay_branch(
    history: PositionHistory,
    first_move_uci: str,
    follow_up_moves: Sequence[str],
) -> chess.Board:
    board = board_from_history(history)
    for token in (first_move_uci, *follow_up_moves):
        try:
            mv = chess.Move.from_uci(token)
            if not board.is_legal(mv):
                raise ValueError(f"illegal UCI move {token!r}")
        except ValueError:
            mv = board.parse_san(token)
            if not board.is_legal(mv):
                raise ValueError(f"illegal SAN move {token!r}")
        board.push(mv)
    return board


def _board_descriptors(board: chess.Board, side: chess.Color) -> set[str]:
    """Generate deterministic ranking-blind board descriptors for `side`."""
    descriptors: set[str] = set()
    if board.turn == side:
        for mv in board.legal_moves:
            descriptors.add(f"legal_move:{mv.uci()}")
            descriptors.add(f"legal_san:{board.san(mv)}")
    for sq in chess.SQUARES:
        piece = board.piece_at(sq)
        if piece is not None and piece.color == side:
            descriptors.add(f"piece:{piece.symbol()}@{chess.square_name(sq)}")
    for sq_name in ("c4", "c5", "d4", "d5", "e4", "e5", "f3", "f6", "f7", "f2"):
        sq = chess.parse_square(sq_name)
        if board.attackers(side, sq):
            descriptors.add(f"controls:{sq_name}")
    for sq in board.pieces(chess.PAWN, side):
        descriptors.add(f"pawn_on:{chess.square_name(sq)}")
    return descriptors


def _feature_descriptors(features: Sequence[PositionalFeature]) -> set[str]:
    out: set[str] = set()
    for feat in features:
        sq_str = ",".join(feat.squares)
        cond = f"|{','.join(feat.evidence_tag.conditions)}" if feat.evidence_tag.conditions else ""
        val = f"={feat.numeric_value:g}" if feat.numeric_value is not None else ""
        out.add(f"feature:{feat.side}:{feat.concept_id}[{sq_str}]{val}{cond}")
    return out


def diff_positional_features(
    history: PositionHistory,
    action_a: DecisionAction,
    action_b: DecisionAction,
    *,
    follow_up_a: Sequence[str] = (),
    follow_up_b: Sequence[str] = (),
) -> FeatureDifference:
    """Compute strictly ranking-blind symmetric PositionalFeature diff between two legal branches."""
    if action_a.move_uci is None or action_b.move_uci is None:
        raise ValueError("positional diff requires PLAY_MOVE actions with move_uci")
    board_a = _replay_branch(history, action_a.move_uci, follow_up_a)
    board_b = _replay_branch(history, action_b.move_uci, follow_up_b)
    from chess_coach.state import build_position_state

    feats_a = extract_positional_features(build_position_state(board_a))
    feats_b = extract_positional_features(build_position_state(board_b))
    desc_a = _feature_descriptors(feats_a)
    desc_b = _feature_descriptors(feats_b)
    return FeatureDifference(
        diff_id=identity_digest(
            "positional_diff",
            history.history_id,
            action_a.action_id,
            action_b.action_id,
            tuple(follow_up_a),
            tuple(follow_up_b),
        ),
        root_position_id=history.current_position.position_id,
        action_a_id=action_a.action_id,
        action_b_id=action_b.action_id,
        feature_kind="POSITIONAL_FEATURE_DIFF",
        a_preserves_b_loses=tuple(sorted(desc_a - desc_b)),
        b_preserves_a_loses=tuple(sorted(desc_b - desc_a)),
        legality_matrix={},
        ranking_blind=True,
        evidence_tag=EvidenceTag(
            source=Source.SYMBOLIC_DETECTOR,
            scope=Scope.SPECIFIC_CONTINUATION
            if (follow_up_a or follow_up_b)
            else Scope.SPECIFIC_ACTION,
            status=Status.VERIFIED,
            quantifier=Quantifier.EXISTS,
            relation=ExplanatoryRelation.DIRECT_BOARD_CHANGE,
        ),
    )


def compare_board_moves_rules_only(
    history: PositionHistory,
    action_a: DecisionAction,
    action_b: DecisionAction,
    *,
    follow_up_a: Sequence[str] = (),
    follow_up_b: Sequence[str] = (),
    probe_moves: Sequence[str] = (),
) -> RulesOnlyComparison:
    """Compare two legal board actions (and optional verified follow-up lines) strictly by chess rules.

    Always emits RankingVerdict.UNAVAILABLE because no objective engine is consulted here.
    """
    if action_a.move_uci is None or action_b.move_uci is None:
        raise ValueError("rules-only board comparison requires PLAY_MOVE actions with move_uci")

    root_board = board_from_history(history)
    moving_color = root_board.turn

    board_a = _replay_branch(history, action_a.move_uci, follow_up_a)
    board_b = _replay_branch(history, action_b.move_uci, follow_up_b)

    desc_a = _board_descriptors(board_a, moving_color)
    desc_b = _board_descriptors(board_b, moving_color)
    a_only = tuple(sorted(desc_a - desc_b))
    b_only = tuple(sorted(desc_b - desc_a))

    probes = list(probe_moves)
    if not probes and board_a.turn == board_b.turn:
        union_moves = sorted(legal_move_set(board_a) | legal_move_set(board_b))
        probes = union_moves

    legality_matrix: dict[str, dict[str, bool]] = {
        action_a.action_id: {},
        action_b.action_id: {},
    }
    for token in probes:
        _, legal_a = _san_to_uci_if_legal(board_a, token)
        _, legal_b = _san_to_uci_if_legal(board_b, token)
        legality_matrix[action_a.action_id][token] = legal_a
        legality_matrix[action_b.action_id][token] = legal_b

    has_legality_diff = any(
        legality_matrix[action_a.action_id][tok] != legality_matrix[action_b.action_id][tok]
        for tok in probes
    )
    relation = (
        ExplanatoryRelation.LEGALITY_CHANGE
        if has_legality_diff
        else ExplanatoryRelation.DIRECT_BOARD_CHANGE
    )
    tag = EvidenceTag(
        source=Source.CHESS_RULES,
        scope=Scope.SPECIFIC_CONTINUATION
        if (follow_up_a or follow_up_b)
        else Scope.SPECIFIC_ACTION,
        status=Status.VERIFIED,
        quantifier=Quantifier.EXISTS,
        relation=relation,
    )
    diff = FeatureDifference(
        diff_id=identity_digest(
            history.history_id,
            action_a.action_id,
            action_b.action_id,
            tuple(follow_up_a),
            tuple(follow_up_b),
            tuple(probes),
        ),
        root_position_id=history.current_position.position_id,
        action_a_id=action_a.action_id,
        action_b_id=action_b.action_id,
        feature_kind="RULES_BOARD_AND_LEGALITY_DIFF",
        a_preserves_b_loses=a_only,
        b_preserves_a_loses=b_only,
        legality_matrix=legality_matrix,
        ranking_blind=True,
        evidence_tag=tag,
    )

    mechanism_status = (
        MechanismStatus.VERIFIED_BOARD_DIFFERENCE
        if (a_only or b_only or has_legality_diff)
        else MechanismStatus.UNESTABLISHED
    )
    claim_strength = PermittedClaimStrength(
        ranking_verdict=RankingVerdict.UNAVAILABLE,
        mechanism_status=mechanism_status,
        attribution_status=AttributionStatus.ILLUSTRATIVE_DIFFERENCE
        if mechanism_status == MechanismStatus.VERIFIED_BOARD_DIFFERENCE
        else AttributionStatus.UNESTABLISHED,
    )

    return RulesOnlyComparison(
        root_position_id=history.current_position.position_id,
        root_history_id=history.history_id,
        action_a_id=action_a.action_id,
        action_b_id=action_b.action_id,
        feature_differences=(diff,),
        legality_matrix=legality_matrix,
        claim_strength=claim_strength,
    )


__all__ = [
    "RulesOnlyComparison",
    "compare_board_moves_rules_only",
    "diff_positional_features",
    "extract_positional_features",
    "legal_move_set",
    "square_control_summary",
]
