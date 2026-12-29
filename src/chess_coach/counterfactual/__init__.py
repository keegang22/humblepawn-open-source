"""13. Counterfactual comparison engine (Algorithm 5, REQ-017).

Discovers position-specific, contrastive mechanisms distinguishing candidate pair (A, B)
in both VERIFICATION MODE (variations supplied) and DISCOVERY MODE (only root history
and candidate actions supplied), without rationalizing engine rankings and with zero
hardcoded fixture shortcuts.

Enforces:
- Shared root_history_id precondition.
- Strictly ranking-blind feature extraction via 10_tactics and 11_positional.
- Bidirectional diff (A preserves / B loses and B preserves / A loses).
- Same-response test (including functional equivalent search when a reply becomes illegal).
- Alternative-response test (checking if preventing one threat leaves another refutation).
- Complete 8-state ResourceAccessState classification.
- Strictly LEGAL minimal counterfactual controls (NEVER illegal piece deletion).
- Nearby negative continuations sharing a prefix before diverging via a later mistake.
- Defensive and compensation search.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import chess

from chess_coach.config import Profile, load_settings
from chess_coach.contracts.chess_domain import (
    DecisionAction,
    PositionHistory,
    RuleConfiguration,
    identity_digest,
)
from chess_coach.contracts.epistemic import (
    DecisionActionKind,
    EvidenceTag,
    ExplanatoryRelation,
    Quantifier,
    ResourceAccessState,
    Scope,
    Source,
    Status,
)
from chess_coach.contracts.oracles import HumanPolicy, SearchResult
from chess_coach.contracts.reasoning import (
    CounterfactualComparison,
    FeatureDifference,
    ResourceAccess,
    ThreatEvidence,
)
from chess_coach.exact import SyzygyProber
from chess_coach.plans import discover_strategic_plans
from chess_coach.positional import (
    compare_board_moves_rules_only,
    diff_positional_features,
    extract_positional_features,
    square_control_summary,
)
from chess_coach.state import (
    DEFAULT_RULE_CONFIGURATION,
    adjudicate_terminal,
    advance_history,
    board_from_history,
    build_position_state,
)
from chess_coach.stockfish import StockfishPool
from chess_coach.tactics import (
    detect_checking_moves,
    detect_double_attacks,
    find_mate_in_one_moves,
    find_moves_preventing_opponent_mate_in_one,
    immediate_material_change,
    legal_captures_on,
    legal_recaptures_after,
    material_balance,
    static_exchange_evaluation,
)

from .search import BranchProbe, BranchSearch, comparable_scores


@dataclass(frozen=True)
class CounterfactualBundle:
    """Rich structured return combining CounterfactualComparison with ResourceAccess and ThreatEvidence."""

    comparison: CounterfactualComparison
    resource_accesses: tuple[ResourceAccess, ...]
    threats: tuple[ThreatEvidence, ...]
    searches: tuple[SearchResult, ...] = ()
    control_probes: tuple[BranchProbe, ...] = ()
    probe_observations: tuple[BranchProbe, ...] = ()
    search_node_cap: int | None = None
    tablebase_manifest_digest: str | None = None
    legality_paths: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = ()


def _parse_move_token(board: chess.Board, token: str) -> chess.Move:
    try:
        mv = chess.Move.from_uci(token)
        if board.is_legal(mv):
            return mv
    except ValueError:
        pass
    mv = board.parse_san(token)
    if not board.is_legal(mv):
        raise ValueError(f"illegal move {token!r}")
    return mv


def _replay_from_history(history: PositionHistory, moves: Sequence[str]) -> chess.Board:
    board = board_from_history(history)
    for tok in moves:
        board.push(_parse_move_token(board, tok))
    return board


def _pick_quiet_neutral_reply(
    board_a: chess.Board, board_b: chess.Board
) -> str | None:
    """Find a deterministic quiet legal opponent move valid in BOTH branches for structural probing."""
    common_uci = sorted(
        {m.uci() for m in board_a.legal_moves} & {m.uci() for m in board_b.legal_moves}
    )
    if not common_uci:
        return None

    def _quiet_rank(uci: str) -> tuple[int, int, int, str]:
        ma = chess.Move.from_uci(uci)
        mb = chess.Move.from_uci(uci)
        noisy = int(
            board_a.is_capture(ma)
            or board_b.is_capture(mb)
            or board_a.gives_check(ma)
            or board_b.gives_check(mb)
            or ma.promotion is not None
        )
        # Prefer quiet minor-piece developing moves or quiet rook/pawn moves
        pa = board_a.piece_at(ma.from_square)
        is_minor = 0 if (pa is not None and pa.piece_type in (chess.KNIGHT, chess.BISHOP)) else 1
        is_castle = 0 if board_a.is_castling(ma) else 1
        return (noisy, is_minor, is_castle, uci)

    common_uci.sort(key=_quiet_rank)
    return common_uci[0]


def classify_resource_access(
    history: PositionHistory,
    branch_moves_uci: Sequence[str],
    target_move_uci: str,
    *,
    branch_id: str,
    eval_penalty_if_played: float | None = None,
    strategic_preconditions_met: bool = True,
) -> ResourceAccess:
    """Classify a follow-up move across all 8 ResourceAccessState categories deterministically."""
    board = _replay_from_history(history, branch_moves_uci)
    mv = chess.Move.from_uci(target_move_uci)
    moving_color = board.turn
    piece = board.piece_at(mv.from_square)
    dest_piece = board.piece_at(mv.to_square)

    enabling: list[str] = []
    blocking: list[str] = []

    if board.is_legal(mv):
        enabling.append(f"move_legal:{mv.uci()}")
        sim = board.copy(stack=False)
        sim.push(mv)

        # Check immediate tactical refutation: opponent mate-in-1 or large uncompensated material loss
        opp_mates = find_mate_in_one_moves(sim)
        if opp_mates:
            blocking.append(f"allows_opponent_mate_in_1:{opp_mates[0]}")
            state = ResourceAccessState.TACTICALLY_UNSOUND
        else:
            recaps = legal_recaptures_after(board, mv)
            see_val = static_exchange_evaluation(board, mv) if board.is_capture(mv) else 0
            # Check if moving a non-pawn onto an attacked square with negative static safety
            dest_attackers = list(sim.attackers(not moving_color, mv.to_square))
            dest_defenders = list(sim.attackers(moving_color, mv.to_square))
            moved_piece_val = (
                immediate_material_change(board, mv) if board.is_capture(mv) else 0
            )
            loses_piece_immediately = (
                not board.is_capture(mv)
                and piece is not None
                and piece.piece_type != chess.PAWN
                and bool(dest_attackers)
                and not dest_defenders
            )
            if (board.is_capture(mv) and recaps and see_val < 0) or loses_piece_immediately:
                blocking.append(
                    f"tactical_loss_after_move:see={see_val},attackers={len(dest_attackers)}"
                )
                state = ResourceAccessState.TACTICALLY_UNSOUND
            elif eval_penalty_if_played is not None and eval_penalty_if_played > 0.05:
                blocking.append(f"concession_or_premature_delta:{eval_penalty_if_played:.3f}")
                # Check if playing another preparatory move first makes this move safer or better
                if not strategic_preconditions_met:
                    state = ResourceAccessState.STRATEGICALLY_PREMATURE
                else:
                    state = ResourceAccessState.CONCESSION_REQUIRED
            elif not strategic_preconditions_met:
                blocking.append("strategic_enabling_condition_not_yet_met")
                state = ResourceAccessState.STRATEGICALLY_PREMATURE
            else:
                # Check whether moving drops castling rights or creates an immediate concession
                lost_castling = (
                    piece is not None
                    and piece.piece_type in (chess.KING, chess.ROOK)
                    and not board.is_castling(mv)
                    and board.has_castling_rights(moving_color)
                    and not sim.has_castling_rights(moving_color)
                )
                if lost_castling and moved_piece_val == 0 and eval_penalty_if_played is not None and eval_penalty_if_played > 0.0:
                    blocking.append("forfeits_castling_rights")
                    state = ResourceAccessState.CONCESSION_REQUIRED
                else:
                    state = ResourceAccessState.IMMEDIATELY_LEGAL
    else:
        # Move is currently illegal: classify WHY and whether 1-step preparation / exchange / move-order enables it
        if piece is None or piece.color != moving_color:
            blocking.append(f"no_friendly_piece_on:{chess.square_name(mv.from_square)}")
            # Check if a 1-move friendly piece relocation puts a piece onto from_square (move-order alternative)
            move_order_prep: list[str] = []
            for prep_mv in sorted(board.legal_moves, key=lambda m: m.uci()):
                if prep_mv.to_square == mv.from_square:
                    move_order_prep.append(prep_mv.uci())
            if move_order_prep:
                enabling.append(f"reachable_via_relocation:{move_order_prep[0]}")
                state = ResourceAccessState.MOVE_ORDER_ALTERNATIVE
            else:
                state = ResourceAccessState.IMMEDIATELY_ILLEGAL
        elif dest_piece is not None and dest_piece.color == moving_color:
            blocking.append(
                f"own_piece_occupies:{dest_piece.symbol()}@{chess.square_name(mv.to_square)}"
            )
            vacators = [
                m.uci()
                for m in sorted(board.legal_moves, key=lambda x: x.uci())
                if m.from_square == mv.to_square
            ]
            if vacators:
                enabling.append(f"vacate_via:{vacators[0]}")
                state = ResourceAccessState.PREPARATION_REQUIRED
            else:
                state = ResourceAccessState.IMMEDIATELY_ILLEGAL
        elif dest_piece is not None and dest_piece.color != moving_color and piece.piece_type == chess.PAWN and chess.square_file(mv.from_square) == chess.square_file(mv.to_square):
            blocking.append(
                f"enemy_piece_blocks_pawn:{dest_piece.symbol()}@{chess.square_name(mv.to_square)}"
            )
            captures = legal_captures_on(board, mv.to_square)
            if captures:
                enabling.append(f"exchange_via:{captures[0]}")
                state = ResourceAccessState.EXCHANGE_REQUIRED
            else:
                state = ResourceAccessState.IMMEDIATELY_ILLEGAL
        else:
            # Check intervening ray blockers for sliders / double pawn pushes / pins
            between = chess.SquareSet.between(mv.from_square, mv.to_square)
            enemy_blockers = [
                sq for sq in between if (p := board.piece_at(sq)) is not None and p.color != moving_color
            ]
            own_blockers = [
                sq for sq in between if (p := board.piece_at(sq)) is not None and p.color == moving_color
            ]
            if enemy_blockers:
                bsq = enemy_blockers[0]
                blocking.append(f"enemy_ray_blocker:{chess.square_name(bsq)}")
                caps = legal_captures_on(board, bsq)
                if caps:
                    enabling.append(f"exchange_blocker_via:{caps[0]}")
                    state = ResourceAccessState.EXCHANGE_REQUIRED
                else:
                    state = ResourceAccessState.IMMEDIATELY_ILLEGAL
            elif own_blockers:
                bsq = own_blockers[0]
                blocking.append(f"own_ray_blocker:{chess.square_name(bsq)}")
                vacators = [
                    m.uci()
                    for m in sorted(board.legal_moves, key=lambda x: x.uci())
                    if m.from_square == bsq
                ]
                if vacators:
                    enabling.append(f"clear_ray_via:{vacators[0]}")
                    state = ResourceAccessState.PREPARATION_REQUIRED
                else:
                    state = ResourceAccessState.IMMEDIATELY_ILLEGAL
            elif board.is_pinned(moving_color, mv.from_square):
                blocking.append(f"piece_pinned_to_king:{chess.square_name(mv.from_square)}")
                # Moving the king off the pin line can unpin it (move-order alternative)
                king_sq = board.king(moving_color)
                unpin_moves = [
                    m.uci()
                    for m in sorted(board.legal_moves, key=lambda x: x.uci())
                    if m.from_square == king_sq
                ]
                if unpin_moves:
                    enabling.append(f"unpin_via:{unpin_moves[0]}")
                    state = ResourceAccessState.MOVE_ORDER_ALTERNATIVE
                else:
                    state = ResourceAccessState.IMMEDIATELY_ILLEGAL
            elif board.is_check():
                blocking.append("king_in_check")
                state = ResourceAccessState.IMMEDIATELY_ILLEGAL
            else:
                blocking.append("not_in_legal_moves")
                state = ResourceAccessState.IMMEDIATELY_ILLEGAL

    rid = identity_digest("resource_access", branch_id, target_move_uci, state.value)
    return ResourceAccess(
        resource_id=rid,
        branch_id=branch_id,
        target_move_uci=mv.uci(),
        access_state=state,
        enabling_conditions=tuple(enabling),
        blocking_factors=tuple(blocking),
        evidence_tag=EvidenceTag(
            source=Source.CHESS_RULES,
            scope=Scope.SPECIFIC_ACTION,
            status=Status.VERIFIED,
            quantifier=Quantifier.EXISTS,
            relation=ExplanatoryRelation.LEGALITY_CHANGE
            if state != ResourceAccessState.IMMEDIATELY_LEGAL
            else ExplanatoryRelation.RESOURCE_ENABLED,
        ),
    )


def _discover_critical_opponent_replies(
    board_after_a: chess.Board,
    board_after_b: chess.Board,
    *,
    finished_a: bool,
    finished_b: bool,
    supplied_replies: Sequence[str] = (),
    max_discovered: int = 4,
) -> tuple[str, ...]:
    """Autonomously discover salient opponent replies via pure rules/tactics (no hardcoding).

    Priority order:
    1. Explicitly supplied replies (verification mode / external engine replies).
    2. Immediate checkmate-in-1 replies in either branch.
    3. Replies that create a double attack (especially targeting >= 2 undefended/non-pawn pieces)
       where the opponent's reply piece cannot be cleanly captured without loss.
    4. High-SEE legal captures or checking captures.
    """
    ordered: list[str] = []
    seen: set[str] = set()
    live_branches = tuple(board for board, finished in (
        (board_after_a, finished_a), (board_after_b, finished_b),
    ) if not finished)

    def _add(uci: str) -> None:
        if uci not in seen:
            seen.add(uci)
            ordered.append(uci)

    for tok in supplied_replies:
        for b in live_branches:
            try:
                mv = _parse_move_token(b, tok)
                _add(mv.uci())
                break
            except ValueError:
                continue

    # Scan both boards for immediate mate-in-1 replies
    for b in live_branches:
        for mate_uci in find_mate_in_one_moves(b):
            _add(mate_uci)
    mandatory_replies = len(ordered)

    # Scan for forcing double-attack replies (e.g. a queen sortie attacking two targets simultaneously
    # where the reply is safe in one branch and capturable in the other!)
    double_attack_candidates: list[tuple[int, int, str]] = []
    for branch_idx, b in enumerate(live_branches):
        other_b = next((other for other in live_branches if other is not b), None)
        opp_color = b.turn
        for mv in sorted(b.legal_moves, key=lambda m: m.uci()):
            # Push move and check if moving piece creates a double attack
            sim = b.copy(stack=False)
            sim.push(mv)
            # Can the mover be immediately captured back cleanly on mv.to_square?
            caps_in_this = legal_captures_on(sim, mv.to_square)
            dattacks = [
                f
                for f in detect_double_attacks(sim, opp_color)
                if f.actor_square == chess.square_name(mv.to_square)
            ]
            if not dattacks:
                continue
            # Score higher if safe in this branch (no legal capture of actor) AND capturable/illegal in other branch!
            safe_here = len(caps_in_this) == 0
            other_has_capture = False
            if other_b is not None and other_b.is_legal(mv):
                sim_other = other_b.copy(stack=False)
                sim_other.push(mv)
                other_has_capture = bool(legal_captures_on(sim_other, mv.to_square))
            else:
                other_has_capture = True
            # Check if reply also gives check or attacks >= 2 targets
            score = (
                (4 if (safe_here and other_has_capture) else 0)
                + (2 if safe_here else 0)
                + len(dattacks[0].target_squares)
                + (1 if b.gives_check(mv) else 0)
            )
            if safe_here:
                double_attack_candidates.append((-score, branch_idx, mv.uci()))

    double_attack_candidates.sort()
    for _, _, uci in double_attack_candidates[:max_discovered]:
        _add(uci)

    # Also include the best winning captures, then checking captures
    tactical_caps: list[tuple[int, str]] = []
    for b in live_branches:
        for mv in sorted(b.legal_moves, key=lambda m: m.uci()):
            if b.is_capture(mv):
                see = static_exchange_evaluation(b, mv)
                # A checking capture is forcing even when it loses material.
                if see > 0 or b.gives_check(mv):
                    tactical_caps.append((-see, mv.uci()))
    tactical_caps.sort()
    for _, uci in tactical_caps[:2]:
        _add(uci)

    return tuple(ordered[: max(mandatory_replies, len(supplied_replies), max_discovered) + 2])


def _forcing_defenses(board: chess.Board, reply: chess.Move) -> dict[str, list[str]]:
    """Identify legal resources without inferring their soundness from availability."""
    checks, captures, exchanges, interpositions = [], [], [], []
    king = board.king(board.turn)
    blocking_squares = 0
    if king is not None:
        for checker in board.checkers():
            blocking_squares |= chess.between(king, checker)
    for move in sorted(board.legal_moves, key=chess.Move.uci):
        uci = move.uci()
        capture = board.is_capture(move)
        if board.gives_check(move):
            checks.append(uci)
        if capture and move.to_square != reply.to_square:
            captures.append(uci)
        if capture and legal_recaptures_after(board, move):
            exchanges.append(uci)
        if (blocking_squares & chess.BB_SQUARES[move.to_square]
                and board.piece_type_at(move.from_square) != chess.KING):
            interpositions.append(uci)
    return {
        "checking_defenses": checks, "alternative_captures": captures,
        "exchange_candidates": exchanges, "legal_interpositions": interpositions,
    }


def _equivalent_replies(source: chess.Board, alternate: chess.Board, reply: chess.Move) -> list[str]:
    """Match the actual tactical objective, including mates on different squares."""
    if not source.is_legal(reply):
        return []
    after = source.copy(stack=False)
    after.push(reply)
    if after.is_checkmate():
        return sorted(find_mate_in_one_moves(alternate))
    targets = {
        sq for fork in detect_double_attacks(after, source.turn)
        if fork.actor_square == chess.square_name(reply.to_square) for sq in fork.target_squares
    }
    matches = []
    for move in alternate.legal_moves:
        if source.gives_check(reply) and not alternate.gives_check(move):
            continue
        if source.is_capture(reply) and (
            move.to_square != reply.to_square or not alternate.is_capture(move)
            or source.piece_at(reply.to_square) != alternate.piece_at(move.to_square)
        ):
            continue
        if targets:
            sim = alternate.copy(stack=False)
            sim.push(move)
            if not any(fork.actor_square == chess.square_name(move.to_square)
                       and targets.issubset(fork.target_squares)
                       for fork in detect_double_attacks(sim, alternate.turn)):
                continue
        elif not source.is_capture(reply) and not source.gives_check(reply):
            continue
        matches.append(move.uci())
    return sorted(matches)


def _captured_piece(board: chess.Board, reply: chess.Move) -> str | None:
    if board.is_en_passant(reply):
        return chess.Piece(chess.PAWN, not board.turn).symbol()
    victim = board.piece_at(reply.to_square)
    return victim.symbol() if victim else None


def _inspect_reply(
    child: PositionHistory, board: chess.Board, reply: chess.Move, rule_config: RuleConfiguration,
) -> dict:
    after = advance_history(child, reply.uci())
    terminal = adjudicate_terminal(after, rule_config)
    info = {
        "legal": True,
        "gives_check": board.gives_check(reply),
        "captured_piece": _captured_piece(board, reply),
    }
    if terminal is not None and terminal.kind != "CHECKMATE":
        return {
            **info, "terminal_after_reply": terminal.kind, "is_checkmate": False,
            "double_attack_targets": [], "legal_captures_of_reply_piece": [],
            "checking_defenses": [], "alternative_captures": [], "exchange_candidates": [],
            "legal_interpositions": [],
        }
    position = board.copy(stack=False)
    position.push(reply)
    targets = next((list(fork.target_squares) for fork in detect_double_attacks(position, board.turn)
                    if fork.actor_square == chess.square_name(reply.to_square)), [])
    return {
        **info, "double_attack_targets": targets,
        **_best_tactical_continuation_after_reply(position, reply, position.turn),
        **_forcing_defenses(position, reply),
    }


def _best_tactical_continuation_after_reply(
    board_after_reply: chess.Board,
    reply_move: chess.Move,
    mover_color: chess.Color,
) -> dict:
    """Inspect defensive options for `mover_color` after opponent plays `reply_move`."""
    if board_after_reply.is_checkmate():
        return {
            "is_checkmate": True,
            "legal_captures_of_reply_piece": [],
            "safe_escape_and_opponent_followup": None,
            "material_delta_after_best_defense": None,
        }
    caps_of_actor = list(legal_captures_on(board_after_reply, reply_move.to_square))
    if caps_of_actor:
        return {
            "is_checkmate": False,
            "legal_captures_of_reply_piece": caps_of_actor,
            "nonnegative_see_captures_of_reply_piece": [
                move for move in caps_of_actor
                if static_exchange_evaluation(board_after_reply, chess.Move.from_uci(move)) >= 0
            ],
            "safe_escape_and_opponent_followup": None,
            "material_delta_after_best_defense": None,
        }

    # Check if opponent's reply piece double-attacks targets: test saving the highest-value target
    dattacks = [
        f
        for f in detect_double_attacks(board_after_reply, not mover_color)
        if f.actor_square == chess.square_name(reply_move.to_square)
    ]
    followup_note = None
    if dattacks:
        targets = dattacks[0].target_squares
        # Try moving the most valuable attacked piece to safety and see if opponent captures another target
        target_squares = [chess.parse_square(sq) for sq in targets]
        target_squares.sort(
            key=lambda s: (
                0 if (p := board_after_reply.piece_at(s)) is None else -p.piece_type,
                s,
            )
        )
        primary_sq = target_squares[0]
        escape_moves = sorted(
            (
                m
                for m in board_after_reply.legal_moves
                if m.from_square == primary_sq
            ),
            key=lambda m: (
                1 if board_after_reply.attackers(not mover_color, m.to_square) else 0,
                m.uci(),
            ),
        )
        for esc in escape_moves[:3]:
            after_esc = board_after_reply.copy(stack=False)
            after_esc.push(esc)
            # Can opponent capture one of the other attacked targets with check or positive SEE?
            for other_sq in target_squares[1:]:
                opp_caps = legal_captures_on(after_esc, other_sq)
                if opp_caps:
                    cap_mv = chess.Move.from_uci(opp_caps[0])
                    gives_chk = after_esc.gives_check(cap_mv)
                    if not gives_chk and static_exchange_evaluation(after_esc, cap_mv) <= 0:
                        continue
                    after_cap = after_esc.copy(stack=False)
                    after_cap.push(cap_mv)
                    followup_note = {
                        "defense_move_uci": esc.uci(),
                        "opponent_followup_uci": cap_mv.uci(),
                        "opponent_followup_gives_check": gives_chk,
                        "resulting_material_balance": material_balance(after_cap, mover_color),
                    }
                    break
            if followup_note is not None:
                break

    return {
        "is_checkmate": False,
        "legal_captures_of_reply_piece": caps_of_actor,
        "safe_escape_and_opponent_followup": followup_note,
        "material_delta_after_best_defense": None,
    }


def _find_minimal_legal_controls(
    root_board: chess.Board,
    action_a_uci: str,
    action_b_uci: str,
    same_response_tests: Sequence[dict],
) -> tuple[str, ...]:
    """Search strictly LEGAL root alternatives isolating the causal mechanism (NEVER delete pieces!).

    Completely general across positions:
    1. If a critical reply is checkmate-in-1 after A and prevented by B:
       find legal moves m != A, B that prevent mate-in-1 WITHOUT making the mating move illegal
       (i.e. defending the mating square so the opponent's capture is non-mating and recapturable!).
       Also record the exhaustive count of mate-preventing legal moves.
    2. If a critical reply is capturable on destination sq after B (via piece P on sq_ctrl)
       and NOT capturable after A (because A vacated sq_ctrl):
       find minimal quiet non-castling legal root moves m != A, B that keep P on sq_ctrl and
       preserve the exact same recapture move against the same opponent reply!
    3. If A and B differ in occupying a pawn-advance square (e.g. f3/c3):
       find minimal legal controls illustrating vacancy vs occupation.
    """
    controls: list[str] = []
    seen: set[str] = set()

    def _add_ctrl(entry: str) -> None:
        if entry not in seen:
            seen.add(entry)
            controls.append(entry)

    for test in same_response_tests:
        reply_uci = test["reply_uci"]
        reply_mv = chess.Move.from_uci(reply_uci)
        a_is_mate = test["after_a"]["is_checkmate"]
        b_is_mate = test["after_b"]["is_checkmate"]

        # Pattern 1: Mate-in-1 allowed by A, prevented by B
        if a_is_mate != b_is_mate:
            safe_moves = find_moves_preventing_opponent_mate_in_one(root_board)
            _add_ctrl(
                f"exhaustive_mate_preventing_moves:count={len(safe_moves)}:"
                f"{','.join(safe_moves)}"
            )
            # Find minimal legal controls where reply_uci REMAINS LEGAL (ray unobstructed) yet is NOT mate
            # because the control defends the mating target square and allows a legal recapture!
            # Prefer a control moving the SAME piece as action_a (minimal perturbation!) without attacking
            # the threatening piece.
            mv_a_from = chess.Move.from_uci(action_a_uci).from_square
            defending_controls: list[tuple[int, int, int, str, str, int]] = []
            for m_uci in safe_moves:
                if m_uci in (action_a_uci, action_b_uci):
                    continue
                m = chess.Move.from_uci(m_uci)
                sim = root_board.copy(stack=False)
                sim.push(m)
                if not sim.is_legal(reply_mv):
                    continue
                sim_after_reply = sim.copy(stack=False)
                sim_after_reply.push(reply_mv)
                if sim_after_reply.is_checkmate():
                    continue
                recaps = legal_captures_on(sim_after_reply, reply_mv.to_square)
                if not recaps:
                    continue
                same_piece_as_a = 0 if m.from_square == mv_a_from else 1
                # Prefer controls where the moved piece itself directly recaptures on target_sq
                moved_piece_recaptures = (
                    0
                    if any(chess.Move.from_uci(rc).from_square == m.to_square for rc in recaps)
                    else 1
                )
                attacks_attacker = 1 if reply_mv.from_square in sim.attacks(m.to_square) else 0
                sim_recap = sim_after_reply.copy(stack=False)
                sim_recap.push(chess.Move.from_uci(recaps[0]))
                opp_mat_delta = material_balance(sim_recap, not root_board.turn) - material_balance(
                    root_board, not root_board.turn
                )
                defending_controls.append(
                    (same_piece_as_a, attacks_attacker, moved_piece_recaptures, m_uci, recaps[0], opp_mat_delta)
                )
            defending_controls.sort()
            for _, _, _, m_uci, recap_uci, opp_delta in defending_controls[:3]:
                _add_ctrl(
                    f"legal_control:{m_uci}|allows_non_mating:{reply_uci}|recapture:{recap_uci}|"
                    f"opponent_material_delta:{opp_delta}"
                )

        # Pattern 2: Opponent reply piece capturable after one branch (e.g. f3d4) and UNCAPTURABLE in the other
        caps_a = set(test["after_a"]["legal_captures_of_reply_piece"])
        caps_b = set(test["after_b"]["legal_captures_of_reply_piece"])
        if bool(caps_a) != bool(caps_b):
            winning_caps = sorted(caps_b - caps_a) if len(caps_b) > len(caps_a) else sorted(caps_a - caps_b)
            if winning_caps:
                key_cap_uci = winning_caps[0]
                key_cap_mv = chess.Move.from_uci(key_cap_uci)
                # Search for minimal quiet non-castling non-capture legal root moves preserving key_cap_uci
                quiet_controls: list[tuple[int, int, int, str]] = []
                for mv in sorted(root_board.legal_moves, key=lambda m: m.uci()):
                    uci = mv.uci()
                    if uci in (action_a_uci, action_b_uci):
                        continue
                    if root_board.is_castling(mv) or root_board.is_capture(mv):
                        continue
                    sim = root_board.copy(stack=False)
                    sim.push(mv)
                    if not sim.is_legal(reply_mv):
                        continue
                    sim.push(reply_mv)
                    if sim.is_legal(key_cap_mv):
                        p = root_board.piece_at(mv.from_square)
                        is_pawn = 0 if (p is not None and p.piece_type == chess.PAWN) else 1
                        is_single_step = (
                            0
                            if abs(
                                chess.square_rank(mv.to_square) - chess.square_rank(mv.from_square)
                            )
                            == 1
                            else 1
                        )
                        # Prefer flank single-step pawn moves (h3 / a3) as cleanest minimal non-central controls
                        flank_priority = (
                            0
                            if chess.square_file(mv.from_square) == 7
                            else (1 if chess.square_file(mv.from_square) == 0 else 2)
                        )
                        quiet_controls.append((is_pawn, is_single_step, flank_priority, uci))
                quiet_controls.sort()
                for _, _, _, ctrl_uci in quiet_controls[:3]:
                    _add_ctrl(
                        f"legal_control:{ctrl_uci}|after_reply:{reply_uci}|"
                        f"preserves_capture:{key_cap_uci}|non_castling_control:true"
                    )

    # For a structural perturbation, prefer an alternative with the same
    # moving piece and immediate material change as the candidate.
    if not controls:
        candidate = chess.Move.from_uci(action_a_uci)
        delta = immediate_material_change(root_board, candidate)
        alternatives = [move for move in root_board.legal_moves if move.uci() not in (action_a_uci, action_b_uci)]
        if alternatives:
            control = min(alternatives, key=lambda move: (
                immediate_material_change(root_board, move) != delta,
                move.from_square != candidate.from_square,
                root_board.piece_type_at(move.from_square) != root_board.piece_type_at(candidate.from_square),
                root_board.gives_check(move) != root_board.gives_check(candidate),
                move.uci(),
            ))
            _add_ctrl(f"legal_control:{control.uci()}|perturbs:{action_a_uci}")

    return tuple(controls)


def _build_nearby_negative_examples(
    root_board: chess.Board,
    action_a_uci: str,
    action_b_uci: str,
    same_response_tests: Sequence[dict],
) -> tuple[str, ...]:
    """Construct legal continuations sharing a prefix with the safer branch before diverging via a mistake."""
    negatives: list[str] = []
    for test in same_response_tests:
        reply_uci = test["reply_uci"]
        reply_mv = chess.Move.from_uci(reply_uci)
        # If B prevented A's mate-in-1, try playing a neutral reply after B then allowing mate on the next turn
        if test["after_a"]["is_checkmate"] and not test["after_b"]["is_checkmate"]:
            sim_b = root_board.copy(stack=False)
            sim_b.push(chess.Move.from_uci(action_b_uci))
            # Pick a legal non-capturing opponent move, then see if the defender has a legal move that re-allows mate
            for opp_mv in sorted(sim_b.legal_moves, key=lambda m: m.uci()):
                if sim_b.is_capture(opp_mv) or sim_b.gives_check(opp_mv):
                    continue
                sim2 = sim_b.copy(stack=False)
                sim2.push(opp_mv)
                for bad_def in sorted(sim2.legal_moves, key=lambda m: m.uci()):
                    sim3 = sim2.copy(stack=False)
                    sim3.push(bad_def)
                    later_mates = find_mate_in_one_moves(sim3)
                    if later_mates:
                        negatives.append(
                            f"nearby_negative:{action_b_uci} {opp_mv.uci()} {bad_def.uci()} "
                            f"-> allows_later_mate:{later_mates[0]}"
                        )
                        break
                if negatives:
                    break
        # If B refuted reply_mv via a legal capture (e.g. f3d4), show that declining the capture after B + reply_mv
        # forfeits the refutation (nearby negative sharing prefix [B, reply_mv])
        caps_b = test["after_b"]["legal_captures_of_reply_piece"]
        if caps_b and not test["after_a"]["legal_captures_of_reply_piece"]:
            sim_b = root_board.copy(stack=False)
            sim_b.push(chess.Move.from_uci(action_b_uci))
            if sim_b.is_legal(reply_mv):
                sim_b.push(reply_mv)
                for non_cap in sorted(sim_b.legal_moves, key=lambda m: m.uci()):
                    if non_cap.uci() not in caps_b and not sim_b.is_capture(non_cap):
                        negatives.append(
                            f"nearby_negative:{action_b_uci} {reply_uci} {non_cap.uci()} "
                            f"-> omits_refutation:{caps_b[0]}"
                        )
                        break
    return tuple(dict.fromkeys(negatives))[:4]


def _search_defensive_and_compensation(
    history: PositionHistory,
    board_a: chess.Board,
    board_b: chess.Board,
    action_a_uci: str,
    action_b_uci: str,
) -> tuple[str, ...]:
    """Explicitly search counterchecks, intermediate forcing replies, alternative recaptures, and structural compensation."""
    root_board = board_from_history(history)
    mover_color = root_board.turn
    items: list[str] = []

    # Material delta comparison immediately after A vs B
    mat_root = material_balance(root_board, mover_color)
    mat_a = material_balance(board_a, mover_color) - mat_root
    mat_b = material_balance(board_b, mover_color) - mat_root
    if mat_a != mat_b:
        items.append(
            f"immediate_material_difference:{action_a_uci}={mat_a:+d}_pawns_vs_{action_b_uci}={mat_b:+d}_pawns"
        )

    # Check counterchecks and captures available to opponent after A vs B
    checks_a = detect_checking_moves(board_a)
    checks_b = detect_checking_moves(board_b)
    if len(checks_a) != len(checks_b):
        items.append(
            f"opponent_checking_resources:{action_a_uci}={len(checks_a)}_vs_{action_b_uci}={len(checks_b)}"
        )

    # Check structural / positional compensation (bishop pair, central control, passed pawns, plans)
    feats_a = extract_positional_features(build_position_state(board_a))
    feats_b = extract_positional_features(build_position_state(board_b))
    side_str = "WHITE" if mover_color == chess.WHITE else "BLACK"
    for concept in ("bishop_pair", "passed_pawn", "central_control", "king_pawn_shelter"):
        va = [f.numeric_value for f in feats_a if f.concept_id == concept and f.side == side_str]
        vb = [f.numeric_value for f in feats_b if f.concept_id == concept and f.side == side_str]
        if va != vb:
            items.append(
                f"structural_factor:{concept}:{action_a_uci}={va}_vs_{action_b_uci}={vb}"
            )

    # Include alternative strategic plans discovered at root
    plans = discover_strategic_plans(history)
    if plans:
        items.append(f"root_strategic_plans:{','.join(p.objective for p in plans[:3])}")

    return tuple(items)


def _reply_probes(
    session: BranchSearch,
    branch_probes: Sequence[BranchProbe],
    tests: Sequence[dict],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Probe the same reply in both branches and examine later defensive choices."""
    leading = {probe.replies[0][0] for probe in branch_probes if probe.replies}
    priority = sorted(tests, key=lambda test: (
        not any(info["is_checkmate"] for info in (test["after_a"], test["after_b"])),
        test["reply_uci"] not in leading,
        not any(info["double_attack_targets"] for info in (test["after_a"], test["after_b"])),
        test["reply_uci"],
    ))
    negatives: list[str] = []
    resources: list[str] = []
    tolerance = load_settings().thresholds.practical_tolerance_e
    # A bounded sample of fixed replies. Preserve the remaining legal tests as rules evidence.
    for test in priority[:3]:
        reply = test["reply_uci"]
        labels = [label for label in ("after_a", "after_b") if test[label]["legal"]]
        paths = [probe.moves_uci + (reply,) for label, probe in zip(
            ("after_a", "after_b"), branch_probes, strict=True,
        ) if label in labels]
        probes = session.probe(*paths, multipv=3)
        for label, probe in zip(labels, probes, strict=True):
            test[label]["fixed_reply_probe"] = probe.evidence()
            if not probe.replies or probe.search is None:
                continue
            board = board_from_history(session.history(probe.moves_uci))
            best = probe.search.lines[0]
            best_move = chess.Move.from_uci(best.moves_uci[0])
            best_score = best.evaluation.expected_score
            if best_score is None:
                continue
            for alternative in probe.search.lines[1:]:
                score = alternative.evaluation.expected_score
                if score is None or best_score - score < tolerance:
                    continue
                prefix = " ".join(probe.moves_uci)
                # This is a measured, same-prefix alternative from the same coherent UCI iteration.
                negatives.append(
                    f"nearby_negative:{prefix} {alternative.moves_uci[0]} -> "
                    f"engine_estimated_drop:{best_score-score:.6f}|"
                    f"preferred:{best_move.uci()}|search:{probe.search.search_id}"
                )
                break

            kinds = []
            if board.gives_check(best_move):
                kinds.append("countercheck" if board.is_check() else "checking_counterplay")
            if board.is_capture(best_move):
                kinds.append("recapture" if best_move.to_square == chess.Move.from_uci(reply).to_square else "countercapture")
            if best_score >= 0.5 and material_balance(board, board.turn) < 0:
                kinds.append("material_deficit_with_nondisadvantaged_estimate")
            if kinds:
                test[label]["searched_resource"] = {
                    "move_uci": best_move.uci(), "kinds": kinds, "expected_score": best_score,
                    "search_id": probe.search.search_id,
                }
                resources.append(
                    f"engine_supported_resource:{' '.join(probe.moves_uci)} {best_move.uci()}|"
                    f"{','.join(kinds)}|expected_score:{best_score:.6f}|search:{probe.search.search_id}"
                )
        if len(probes) == 2 and (scores := comparable_scores(*probes)) is not None:
            test["fixed_reply_a_minus_b_expected_score"] = scores[0] - scores[1]
    return tuple(negatives), tuple(resources)


def compare_counterfactual(
    history: PositionHistory,
    action_a: DecisionAction,
    action_b: DecisionAction,
    *,
    decision_id: str | None = None,
    follow_up_a: Sequence[str] = (),
    follow_up_b: Sequence[str] = (),
    probe_moves: Sequence[str] = (),
    critical_opponent_replies: Sequence[str] = (),
    objective_engine_available: bool = False,
    stockfish_pool: StockfishPool | None = None,
    syzygy: SyzygyProber | None = None,
    profile: Profile | None = None,
    node_cap: int | None = None,
    rule_config: RuleConfiguration = DEFAULT_RULE_CONFIGURATION,
    reply_policies: Sequence[HumanPolicy] = (),
) -> CounterfactualBundle:
    """Execute Algorithm 5 counterfactual comparison between candidate pair (A, B).

    Works identically in VERIFICATION MODE (follow-ups / replies supplied) and DISCOVERY MODE
    (only root history + action_a + action_b supplied), including with Stockfish disabled.
    Supply a local pool or an open, checksum-verified Syzygy prober to enable objective probes.
    """
    if action_a.kind != DecisionActionKind.PLAY_MOVE or action_b.kind != DecisionActionKind.PLAY_MOVE:
        raise ValueError("Draw claims are not board moves")
    if action_a.move_uci is None or action_b.move_uci is None:
        raise ValueError("counterfactual board comparison requires PLAY_MOVE actions with move_uci")

    root_board = board_from_history(history)
    if adjudicate_terminal(history, rule_config) is not None:
        raise ValueError("Counterfactual comparison requires a nonterminal root history")
    mover_color = root_board.turn
    mv_a = chess.Move.from_uci(action_a.move_uci)
    mv_b = chess.Move.from_uci(action_b.move_uci)
    if not root_board.is_legal(mv_a):
        raise ValueError(f"action_a move {action_a.move_uci!r} is illegal in root history")
    if not root_board.is_legal(mv_b):
        raise ValueError(f"action_b move {action_b.move_uci!r} is illegal in root history")

    dec_id = decision_id or identity_digest(
        "decision", history.history_id, action_a.action_id, action_b.action_id
    )

    board_after_a = root_board.copy(stack=False)
    board_after_a.push(mv_a)
    board_after_b = root_board.copy(stack=False)
    board_after_b.push(mv_b)
    child_a = advance_history(history, mv_a.uci())
    child_b = advance_history(history, mv_b.uci())
    terminal_a = adjudicate_terminal(child_a, rule_config)
    terminal_b = adjudicate_terminal(child_b, rule_config)

    # 1. Ranking-blind immediate + follow-up bidirectional diffs
    effective_follow_a = tuple(follow_up_a)
    effective_follow_b = tuple(follow_up_b)
    # In DISCOVERY MODE when no follow-up is supplied, also construct a shared quiet opponent reply
    # probe so next-turn legal-move availability for the moving side (e.g., f3 vs e4 vs Ne5) is discovered!
    neutral_reply: str | None = None
    if (terminal_a and effective_follow_a) or (terminal_b and effective_follow_b):
        raise ValueError("Follow-up supplied after a terminal candidate move")
    if not effective_follow_a and not effective_follow_b and not (terminal_a or terminal_b):
        neutral_reply = _pick_quiet_neutral_reply(board_after_a, board_after_b)

    rules_cmp_immediate = compare_board_moves_rules_only(
        history,
        action_a,
        action_b,
        follow_up_a=effective_follow_a,
        follow_up_b=effective_follow_b,
        probe_moves=probe_moves,
    )
    pos_diff = diff_positional_features(
        history,
        action_a,
        action_b,
        follow_up_a=effective_follow_a,
        follow_up_b=effective_follow_b,
    )

    immediate_diffs: list[FeatureDifference] = [
        *rules_cmp_immediate.feature_differences,
        pos_diff,
    ]
    def replay_path(first: str, follow_up: Sequence[str]) -> tuple[str, ...]:
        replayed = _replay_from_history(history, (first, *follow_up))
        return tuple(move.uci() for move in replayed.move_stack[-(len(follow_up) + 1):])

    legality_paths = [
        (diff.diff_id, replay_path(mv_a.uci(), effective_follow_a), replay_path(mv_b.uci(), effective_follow_b))
        for diff in rules_cmp_immediate.feature_differences if diff.legality_matrix
    ]

    # Add square-control loss/gain diff (explicitly tracks vacated square control like f3 -> d4!)
    root_ctrl = square_control_summary(root_board, mover_color)
    ctrl_a = square_control_summary(board_after_a, mover_color)
    ctrl_b = square_control_summary(board_after_b, mover_color)
    a_ctrl_only = tuple(
        sorted(
            f"square_control:{sq}:by={','.join(ctrl_a[sq])}"
            for sq in ctrl_a
            if sq not in ctrl_b
        )
    )
    b_ctrl_only = tuple(
        sorted(
            f"square_control:{sq}:by={','.join(ctrl_b[sq])}"
            for sq in ctrl_b
            if sq not in ctrl_a
        )
    )
    # Also note squares controlled at root that A vacated while B preserved (and vice versa)
    a_vacated_b_kept = tuple(
        sorted(
            f"vacated_root_control:{sq}:root={','.join(root_ctrl[sq])}|preserved_by_b={','.join(ctrl_b[sq])}"
            for sq in root_ctrl
            if sq not in ctrl_a and sq in ctrl_b
        )
    )
    b_vacated_a_kept = tuple(
        sorted(
            f"vacated_root_control:{sq}:root={','.join(root_ctrl[sq])}|preserved_by_a={','.join(ctrl_a[sq])}"
            for sq in root_ctrl
            if sq not in ctrl_b and sq in ctrl_a
        )
    )
    immediate_diffs.append(
        FeatureDifference(
            diff_id=identity_digest(
                "square_control_diff", history.history_id, action_a.action_id, action_b.action_id
            ),
            root_position_id=history.current_position.position_id,
            action_a_id=action_a.action_id,
            action_b_id=action_b.action_id,
            feature_kind="SQUARE_CONTROL_DIFF",
            a_preserves_b_loses=a_ctrl_only + b_vacated_a_kept,
            b_preserves_a_loses=b_ctrl_only + a_vacated_b_kept,
            legality_matrix={},
            ranking_blind=True,
            evidence_tag=EvidenceTag(
                source=Source.CHESS_RULES,
                scope=Scope.SPECIFIC_ACTION,
                status=Status.VERIFIED,
                quantifier=Quantifier.EXISTS,
                relation=ExplanatoryRelation.DIRECT_BOARD_CHANGE,
            ),
        )
    )

    # If DISCOVERY MODE found a common quiet opponent reply, compute mover's next-turn legality diff!
    if neutral_reply is not None:
        rules_cmp_next_turn = compare_board_moves_rules_only(
            history,
            action_a,
            action_b,
            follow_up_a=(neutral_reply,),
            follow_up_b=(neutral_reply,),
            probe_moves=probe_moves,
        )
        immediate_diffs.extend(rules_cmp_next_turn.feature_differences)
        legality_paths.extend(
            (diff.diff_id, (mv_a.uci(), neutral_reply), (mv_b.uci(), neutral_reply))
            for diff in rules_cmp_next_turn.feature_differences if diff.legality_matrix
        )

    # 2. Same-Response Test (discovering or verifying critical opponent replies)
    session = None
    branch_probes: tuple[BranchProbe, ...] = ()
    policy_replies: list[str] = []
    engine_replies: list[str] = []
    if stockfish_pool is not None or syzygy is not None:
        session = BranchSearch(
            history, stockfish_pool, syzygy if syzygy is not None else SyzygyProber(),
            profile if profile is not None else load_settings().profiles.profiles["fast"],
            rule_config, node_cap,
        )
        branch_probes = session.probe((mv_a.uci(),), (mv_b.uci(),))
        engine_replies = [probe.replies[0][0] for probe in branch_probes if probe.replies]
    child_histories = {child_a.history_id: board_after_a, child_b.history_id: board_after_b}
    unavailable_policies = 0
    for policy in reply_policies:
        board = child_histories.get(policy.history_id)
        if board is None:
            raise ValueError("Reply policy must belong to a candidate's child history")
        probs = policy.calibrated_legal_probs or policy.raw_legal_probs
        if policy.status == "AVAILABLE" and probs:
            if probs.keys() != {move.uci() for move in board.legal_moves}:
                raise ValueError("Reply policy must cover exactly the legal child moves")
            policy_replies.append(min(probs, key=lambda move: (-probs[move], move)))
        else:
            unavailable_policies += 1

    discovered_replies = _discover_critical_opponent_replies(
        board_after_a,
        board_after_b,
        finished_a=terminal_a is not None,
        finished_b=terminal_b is not None,
        supplied_replies=tuple(dict.fromkeys((*critical_opponent_replies, *engine_replies, *policy_replies))),
    )
    same_response_tests: list[dict] = []
    threats: list[ThreatEvidence] = []

    for reply_uci in discovered_replies:
        reply_mv = chess.Move.from_uci(reply_uci)
        legal_a = terminal_a is None and board_after_a.is_legal(reply_mv)
        legal_b = terminal_b is None and board_after_b.is_legal(reply_mv)

        info_a: dict
        if legal_a:
            info_a = _inspect_reply(child_a, board_after_a, reply_mv, rule_config)
        else:
            equiv_a = _equivalent_replies(board_after_b, board_after_a, reply_mv) if terminal_a is None else []
            info_a = {
                "legal": False,
                "gives_check": False,
                "is_checkmate": False,
                "double_attack_targets": [],
                "legal_captures_of_reply_piece": [],
                "functional_equivalents": equiv_a,
            }

        info_b: dict
        if legal_b:
            info_b = _inspect_reply(child_b, board_after_b, reply_mv, rule_config)
        else:
            equiv_b = _equivalent_replies(board_after_a, board_after_b, reply_mv) if terminal_b is None else []
            info_b = {
                "legal": False,
                "gives_check": False,
                "is_checkmate": False,
                "double_attack_targets": [],
                "legal_captures_of_reply_piece": [],
                "functional_equivalents": equiv_b,
            }

        same_response_tests.append(
            {
                "reply_uci": reply_uci,
                "target_square": chess.square_name(reply_mv.to_square),
                "shared_double_attack_targets": sorted(set(info_a["double_attack_targets"]) & set(info_b["double_attack_targets"])),
                "reply_sources": [source for source, replies in (
                    ("supplied", critical_opponent_replies), ("stockfish", engine_replies), ("maia", policy_replies),
                ) if reply_uci in replies] or ["board_discovery"],
                "after_a": info_a,
                "after_b": info_b,
            }
        )

        # Build ThreatEvidence when reply represents checkmate or double attack
        if info_a["is_checkmate"] or info_b["is_checkmate"] or info_a["double_attack_targets"] or info_b["double_attack_targets"]:
            mate_threat = info_a["is_checkmate"] or info_b["is_checkmate"]
            addressed: list[str] = []
            unaddressed: list[str] = []
            mechanisms: dict[str, str] = {}
            for aid, info in ((action_a.action_id, info_a), (action_b.action_id, info_b)):
                if info["is_checkmate"]:
                    unaddressed.append(aid)
                    mechanisms[aid] = "allows_checkmate"
                elif not info["legal"]:
                    addressed.append(aid)
                    mechanisms[aid] = "prevents_reply_legality"
                elif mate_threat:
                    addressed.append(aid)
                    mechanisms[aid] = "reply_is_not_checkmate"
                elif info.get("nonnegative_see_captures_of_reply_piece"):
                    addressed.append(aid)
                    mechanisms[aid] = f"allows_capture_of_threatening_piece:{info['nonnegative_see_captures_of_reply_piece'][0]}"
                elif info["double_attack_targets"]:
                    unaddressed.append(aid)
                    mechanisms[aid] = f"allows_double_attack:{','.join(info['double_attack_targets'])}"
                else:
                    addressed.append(aid)
                    mechanisms[aid] = "neutralizes_threat"

            threat_kind = (
                "MATE_IN_ONE"
                if mate_threat
                else "DOUBLE_ATTACK_FORK"
            )
            threats.append(
                ThreatEvidence(
                    threat_id=identity_digest(
                        "threat", history.history_id, reply_uci, threat_kind
                    ),
                    position_id=history.current_position.position_id,
                    threatening_side="WHITE" if (not mover_color) == chess.WHITE else "BLACK",
                    threat_move_uci=reply_uci,
                    threat_kind=threat_kind,
                    addressed_by_action_ids=tuple(addressed),
                    unaddressed_by_action_ids=tuple(unaddressed),
                    defensive_mechanisms=mechanisms,
                    evidence_tag=EvidenceTag(
                        source=Source.CHESS_RULES,
                        scope=Scope.SPECIFIC_ACTION,
                        status=Status.VERIFIED,
                        quantifier=Quantifier.EXISTS,
                        relation=ExplanatoryRelation.EXACT_OUTCOME_DIFFERENCE
                        if threat_kind == "MATE_IN_ONE"
                        else ExplanatoryRelation.RESOURCE_PREVENTED,
                    ),
                )
            )

    # 3. Alternative-response probes start at each child, with no fixed reply.
    alt_response_tests: list[dict] = []
    for label, aid, b_after, terminal in (
        ("A", action_a.action_id, board_after_a, terminal_a),
        ("B", action_b.action_id, board_after_b, terminal_b),
    ):
        alt_mates = find_mate_in_one_moves(b_after) if terminal is None else ()
        alt_pos_see = sorted(
            (
                (static_exchange_evaluation(b_after, m), m.uci())
                for m in (b_after.legal_moves if terminal is None else ())
                if b_after.is_capture(m) and static_exchange_evaluation(b_after, m) >= 2
            ),
            reverse=True,
        )
        alt_response_tests.append(
            {
                "branch": label,
                "action_id": aid,
                "other_mate_in_one_replies": list(alt_mates),
                "high_see_captures": [
                    {"move_uci": uci, "see_heuristic": see} for see, uci in alt_pos_see[:3]
                ],
                "leaves_alternative_mate": bool(alt_mates),
                "terminal_after_candidate": terminal.kind if terminal is not None else None,
            }
        )
    if branch_probes:
        for test, probe in zip(alt_response_tests, branch_probes, strict=True):
            test["best_reply_probe"] = probe.evidence()

    # 4. Resource-Access Analysis on key follow-up moves (probe_moves + discovered next-turn differences)
    resource_accesses: list[ResourceAccess] = []
    probe_branch_a = (action_a.move_uci, *effective_follow_a)
    probe_branch_b = (action_b.move_uci, *effective_follow_b)
    if not effective_follow_a and not effective_follow_b and neutral_reply is not None:
        probe_branch_a = (action_a.move_uci, neutral_reply)
        probe_branch_b = (action_b.move_uci, neutral_reply)

    board_probe_a = _replay_from_history(history, probe_branch_a)
    board_probe_b = _replay_from_history(history, probe_branch_b)
    target_ucis: list[str] = []
    seen_targets: set[str] = set()
    for tok in probe_moves:
        for pb in (board_probe_a, board_probe_b):
            try:
                mv = _parse_move_token(pb, tok)
                if mv.uci() not in seen_targets:
                    seen_targets.add(mv.uci())
                    target_ucis.append(mv.uci())
                break
            except ValueError:
                continue
    if not target_ucis and board_probe_a.turn == mover_color and board_probe_b.turn == mover_color:
        sym_diff = sorted(
            {m.uci() for m in board_probe_a.legal_moves}
            ^ {m.uci() for m in board_probe_b.legal_moves}
        )
        target_ucis.extend(sym_diff[:6])

    for uci in target_ucis if not (terminal_a or terminal_b) else ():
        resource_accesses.append(
            classify_resource_access(
                history, probe_branch_a, uci, branch_id=f"branch_{action_a.action_id}"
            )
        )
        resource_accesses.append(
            classify_resource_access(
                history, probe_branch_b, uci, branch_id=f"branch_{action_b.action_id}"
            )
        )

    # 5. Minimal LEGAL Counterfactual Controls
    minimal_controls = _find_minimal_legal_controls(
        root_board, action_a.move_uci, action_b.move_uci, same_response_tests
    )
    reverse_tests = [
        dict(test, after_a=test["after_b"], after_b=test["after_a"]) for test in same_response_tests
    ]
    minimal_controls = tuple(dict.fromkeys((*minimal_controls, *_find_minimal_legal_controls(
        root_board, action_b.move_uci, action_a.move_uci, reverse_tests,
    ))))

    # 6. Nearby Negative Examples
    nearby_negatives = _build_nearby_negative_examples(
        root_board, action_a.move_uci, action_b.move_uci, same_response_tests
    )

    reverse_negatives = _build_nearby_negative_examples(
        root_board, action_b.move_uci, action_a.move_uci, reverse_tests
    )
    nearby_negatives = tuple(dict.fromkeys(nearby_negatives + reverse_negatives))

    # 7. Defensive & Compensation Search
    compensation_items = _search_defensive_and_compensation(
        history, board_after_a, board_after_b, action_a.move_uci, action_b.move_uci
    )

    # Every recorded resource shares the actual two-ply prefix of its branch.
    resources = []
    for test in same_response_tests:
        for action, info in ((action_a, test["after_a"]), (action_b, test["after_b"])):
            if not info["legal"]:
                continue
            for kind in ("checking_defenses", "alternative_captures", "exchange_candidates",
                         "legal_interpositions", "legal_captures_of_reply_piece"):
                if info[kind]:
                    resources.append(
                        f"candidate_resource:{action.move_uci} {test['reply_uci']}|{kind}:{','.join(info[kind])}"
                    )
    compensation_items += tuple(resources)

    control_probes: tuple[BranchProbe, ...] = ()
    if session is not None:
        evaluated_negatives, evaluated_resources = _reply_probes(session, branch_probes, same_response_tests)
        nearby_negatives += evaluated_negatives
        compensation_items += evaluated_resources
        control_moves = tuple(dict.fromkeys(
            entry.removeprefix("legal_control:").split("|", 1)[0]
            for entry in minimal_controls if entry.startswith("legal_control:")
        ))[:2]
        if control_moves:
            control_probes = session.probe(*((move,) for move in control_moves))

    # 8. Explicit Uncertainty Notes
    uncertainty_notes: list[str] = []
    if resources:
        uncertainty_notes.append("LEGAL_RESOURCES_ONLY: availability does not establish sufficient compensation.")
    if session is None and not objective_engine_available:
        uncertainty_notes.append(
            "OBJECTIVE_ENGINE_UNAVAILABLE: comparison executed strictly in rules/symbolic mode; "
            "no objective move ranking or superiority grade is claimed."
        )
    if session is not None:
        statuses = {probe.status for probe in (*branch_probes, *control_probes)}
        statuses.update(result.status for result in session.results)
        for status in sorted(statuses):
            if status not in {"COMPLETE", "EXACT"}:
                uncertainty_notes.append(f"COUNTERFACTUAL_PROBE_{status}")
        if session.stop_reason is not None:
            uncertainty_notes.append(f"COUNTERFACTUAL_SEARCH_STOPPED: {session.stop_reason}")
        if stockfish_pool is None:
            uncertainty_notes.append("STOCKFISH_UNAVAILABLE: only exact and symbolic evidence is available.")
    if unavailable_policies:
        uncertainty_notes.append("MAIA_REPLY_POLICY_UNAVAILABLE: no reply was inferred from unavailable policies.")
    if neutral_reply is not None:
        uncertainty_notes.append(
            f"DISCOVERY_NEUTRAL_PROBE: next-turn legality comparison probed via common quiet reply {neutral_reply}."
        )
    if not same_response_tests:
        uncertainty_notes.append(
            "NO_FORCING_IMMEDIATE_REPLY_DIVERGENCE: no 1-ply mate or immediate double-attack divergence detected."
        )

    comparison_keys = (
        "counterfactual_comparison", history.history_id, action_a.action_id, action_b.action_id,
        effective_follow_a, effective_follow_b, discovered_replies, tuple(probe_moves),
    )
    if session is not None:
        comparison_keys += (
            tuple(probe.evidence() for probe in branch_probes),
            tuple(result.search_id for result in session.results),
        )
    comp = CounterfactualComparison(
        comparison_id=identity_digest(*comparison_keys),
        root_position_id=history.current_position.position_id,
        root_history_id=history.history_id,
        decision_id=dec_id,
        candidate_a_id=action_a.action_id,
        candidate_b_id=action_b.action_id,
        immediate_diffs=tuple(immediate_diffs),
        same_response_tests=tuple(same_response_tests),
        alt_response_tests=tuple(alt_response_tests),
        minimal_controls=minimal_controls,
        nearby_negative_examples=nearby_negatives,
        compensation_items=compensation_items,
        uncertainty_notes=tuple(uncertainty_notes),
    )

    return CounterfactualBundle(
        comparison=comp,
        resource_accesses=tuple(resource_accesses),
        threats=tuple(threats),
        searches=tuple(session.results) if session is not None else (),
        control_probes=control_probes,
        probe_observations=tuple(session.observations) if session is not None else (),
        search_node_cap=session.node_cap if session is not None else None,
        tablebase_manifest_digest=session.syzygy.manifest_digest if session is not None and session.syzygy.available else None,
        legality_paths=tuple(legality_paths),
    )


__all__ = [
    "CounterfactualBundle",
    "classify_resource_access",
    "compare_counterfactual",
]
