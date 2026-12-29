"""06. Multi-source candidate move discovery and deterministic deduplication (REQ-009)."""

from __future__ import annotations

from collections.abc import Sequence

import chess

from chess_coach.contracts.chess_domain import DecisionAction, PositionHistory
from chess_coach.contracts.epistemic import DecisionActionKind
from chess_coach.contracts.oracles import (
    CandidateMove,
    EvaluationScore,
    HumanPolicy,
    PrincipalVariation,
    SearchResult,
)
from chess_coach.state import board_from_history, enumerate_decision_actions
from chess_coach.tactics import (
    find_mate_in_one_moves,
    find_moves_preventing_opponent_mate_in_one,
    static_exchange_evaluation,
)

HUMAN_POLICY_SOURCE = "maia3_top"
CENTER_SQUARES = frozenset({chess.D4, chess.D5, chess.E4, chess.E5, chess.C4, chess.C5, chess.F4, chess.F5})


def discover_candidates(
    history: PositionHistory,
    *,
    legal_actions: Sequence[DecisionAction] | None = None,
    played_move_uci: str | None = None,
    baseline_search: SearchResult | None = None,
    maia_policy: HumanPolicy | None = None,
    player_proposed_uci: Sequence[str] = (),
    hypothesis_probes_uci: Sequence[str] = (),
    max_tactical: int = 8,
    max_quiet: int = 4,
    max_maia: int = 5,
) -> list[CandidateMove]:
    """Union played move, MultiPV, tactics, defenses, quiet moves, Maia-3, and probes deterministically."""
    actions = tuple(legal_actions) if legal_actions is not None else enumerate_decision_actions(history)
    board = board_from_history(history)

    play_actions_by_uci: dict[str, DecisionAction] = {
        a.move_uci: a
        for a in actions
        if a.kind == DecisionActionKind.PLAY_MOVE and a.move_uci is not None
    }
    claim_actions = [a for a in actions if a.kind != DecisionActionKind.PLAY_MOVE]

    sources_by_id: dict[str, set[str]] = {}
    action_by_id: dict[str, DecisionAction] = {}
    baseline_eval_by_id: dict[str, EvaluationScore] = {}
    baseline_pv_by_id: dict[str, PrincipalVariation] = {}

    def register(action: DecisionAction, source_name: str) -> None:
        action_by_id[action.action_id] = action
        sources_by_id.setdefault(action.action_id, set()).add(source_name)

    # 1. Played move (always retained if legal)
    if played_move_uci is not None and played_move_uci in play_actions_by_uci:
        register(play_actions_by_uci[played_move_uci], "played_move")

    # 2. MultiPV baseline lines
    if baseline_search is not None:
        for pv in baseline_search.lines:
            if pv.moves_uci:
                head = pv.moves_uci[0]
                if head in play_actions_by_uci:
                    act = play_actions_by_uci[head]
                    register(act, "multipv_baseline")
                    if act.action_id not in baseline_eval_by_id:
                        baseline_eval_by_id[act.action_id] = pv.evaluation
                        baseline_pv_by_id[act.action_id] = pv

    # 3. Forcing tactical moves (checks, promotions, captures sorted by SEE heuristic)
    tactical_scored: list[tuple[int, int, str]] = []
    for uci, act in sorted(play_actions_by_uci.items()):
        mv = chess.Move.from_uci(uci)
        gives_check = board.gives_check(mv)
        is_cap = board.is_capture(mv)
        is_promo = mv.promotion is not None
        if gives_check or is_cap or is_promo:
            see = static_exchange_evaluation(board, mv) if is_cap else 0
            priority = (3 if is_promo else 0) + (2 if gives_check else 0) + (1 if is_cap else 0)
            tactical_scored.append((-priority, -see, uci))
    tactical_scored.sort()
    for _, _, uci in tactical_scored[:max_tactical]:
        register(play_actions_by_uci[uci], "tactical_forcing")

    # 4. Defensive replies (evasions when in check, or moves stopping opponent mate-in-1)
    if board.is_check():
        for uci in sorted(play_actions_by_uci)[:max_tactical]:
            register(play_actions_by_uci[uci], "defensive_reply")
    else:
        # Check if opponent has a null-move mate threat
        null_board = board.copy(stack=False)
        null_board.push(chess.Move.null())
        if find_mate_in_one_moves(null_board):
            preventing = find_moves_preventing_opponent_mate_in_one(board)
            for uci in preventing[:max_tactical]:
                if uci in play_actions_by_uci:
                    register(play_actions_by_uci[uci], "defensive_reply")

    # 5. Quiet positional moves (castling, central moves, piece development)
    quiet_scored: list[tuple[int, str]] = []
    for uci in sorted(play_actions_by_uci):
        mv = chess.Move.from_uci(uci)
        if board.is_capture(mv) or board.gives_check(mv) or mv.promotion is not None:
            continue
        score = 0
        if board.is_castling(mv):
            score += 4
        if mv.to_square in CENTER_SQUARES:
            score += 2
        piece = board.piece_at(mv.from_square)
        if piece is not None and piece.piece_type in (chess.KNIGHT, chess.BISHOP):
            home_rank = 0 if board.turn == chess.WHITE else 7
            if chess.square_rank(mv.from_square) == home_rank:
                score += 2
        if score > 0:
            quiet_scored.append((-score, uci))
    quiet_scored.sort()
    for _, uci in quiet_scored[:max_quiet]:
        register(play_actions_by_uci[uci], "quiet_positional")

    # 6. Top Maia-3 human-likely moves (when available)
    if maia_policy is not None and maia_policy.status == "AVAILABLE":
        ranked_maia = sorted(
            maia_policy.raw_legal_probs.items(),
            key=lambda kv: (-kv[1], kv[0]),
        )
        for uci, _ in ranked_maia[:max_maia]:
            if uci in play_actions_by_uci:
                register(play_actions_by_uci[uci], HUMAN_POLICY_SOURCE)

    # 7. Player-proposed alternatives
    for uci in player_proposed_uci:
        if uci in play_actions_by_uci:
            register(play_actions_by_uci[uci], "player_proposed")

    # 8. Hypothesis probe moves
    for uci in hypothesis_probes_uci:
        if uci in play_actions_by_uci:
            register(play_actions_by_uci[uci], "hypothesis_probe")

    # 9. Legal draw claims (always retained so R_decision never drops draw claims)
    for claim_action in claim_actions:
        register(claim_action, "fide_draw_claim")

    # Fallback: if no board move was seeded (e.g. quiet endgame), include sorted legal moves up to max_quiet.
    # Human-likely moves do not count, so the searched set is the same with or without a policy.
    if not any(
        a.kind == DecisionActionKind.PLAY_MOVE and sources_by_id[aid] != {HUMAN_POLICY_SOURCE}
        for aid, a in action_by_id.items()
    ):
        for uci in sorted(play_actions_by_uci)[: max(1, max_quiet)]:
            register(play_actions_by_uci[uci], "legal_fallback")

    candidates: list[CandidateMove] = []
    for aid in sorted(action_by_id):
        act = action_by_id[aid]
        raw_prob: float | None = None
        cal_prob: float | None = None
        if (
            maia_policy is not None
            and maia_policy.status == "AVAILABLE"
            and act.kind == DecisionActionKind.PLAY_MOVE
            and act.move_uci is not None
        ):
            raw_prob = maia_policy.raw_legal_probs.get(act.move_uci)
            if maia_policy.calibrated_legal_probs is not None:
                cal_prob = maia_policy.calibrated_legal_probs.get(act.move_uci)

        candidates.append(
            CandidateMove(
                action=act,
                discovery_sources=tuple(sorted(sources_by_id[aid])),
                baseline_eval=baseline_eval_by_id.get(aid),
                confirmed_eval=None,
                confirmed_search_id=None,
                pv=baseline_pv_by_id.get(aid),
                human_prob_raw=raw_prob,
                human_prob_calibrated=cal_prob,
                is_played_move=(
                    act.kind == DecisionActionKind.PLAY_MOVE
                    and played_move_uci is not None
                    and act.move_uci == played_move_uci
                ),
            )
        )

    return candidates


def known_only_from_human_policy(candidate: CandidateMove) -> bool:
    """True when nothing but the human policy suggested this move, so it must not steer the search."""
    return candidate.discovery_sources == (HUMAN_POLICY_SOURCE,)


__all__ = ["HUMAN_POLICY_SOURCE", "discover_candidates", "known_only_from_human_policy"]
