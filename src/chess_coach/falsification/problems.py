"""Turn a proposed mechanism into a board test that any legal move can be checked against."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

import chess

from chess_coach.config import Profile
from chess_coach.contracts.chess_domain import PositionHistory
from chess_coach.contracts.oracles import SearchResult
from chess_coach.contracts.reasoning import ExplanationHypothesis
from chess_coach.state import board_from_history
from chess_coach.stockfish import MIN_SEARCH_NODES, StockfishPool, search_stops_session
from chess_coach.tactics import (
    detect_double_attacks,
    find_mate_in_one_moves,
    immediate_material_change,
    legal_captures_on,
    material_balance,
    static_exchange_evaluation,
)

_UCI = r"[a-h][1-8][a-h][1-8][qrbn]?"
_MATE = re.compile(rf"prevents_mating_threat_({_UCI})")
_FORK = re.compile(rf"lost_control_of_[a-h][1-8]_enabling_({_UCI})_double_attack")
_MAX_ALTERNATIVES = 2


@dataclass(frozen=True)
class ClaimedProblem:
    """The trouble one candidate is said to run into and the other to avoid."""

    label: str
    reply_uci: str
    decisive: bool
    holds: Callable[[chess.Board], bool]

    def moves_with_it(self, root: chess.Board) -> tuple[str, ...]:
        found = []
        for move in sorted(root.legal_moves, key=lambda m: m.uci()):
            child = root.copy(stack=False)
            child.push(move)
            if self.holds(child):
                found.append(move.uci())
        return tuple(found)


def _after(board: chess.Board, reply: chess.Move) -> chess.Board | None:
    if not board.is_legal(reply):
        return None
    position = board.copy(stack=False)
    position.push(reply)
    return position


def claimed_problem(mechanism: str) -> ClaimedProblem | None:
    """Return None when the mechanism names no reply that other moves could be tested against."""
    if match := _MATE.fullmatch(mechanism):
        reply = chess.Move.from_uci(match[1])

        def mates(board: chess.Board) -> bool:
            position = _after(board, reply)
            return position is not None and position.is_checkmate()

        return ClaimedProblem(f"allows_mate_{reply.uci()}", reply.uci(), True, mates)
    if match := _FORK.fullmatch(mechanism):
        reply = chess.Move.from_uci(match[1])

        def forks(board: chess.Board) -> bool:
            position = _after(board, reply)
            return position is not None and any(
                fact.actor_square == chess.square_name(reply.to_square)
                for fact in detect_double_attacks(position, board.turn)
            ) and not any(
                static_exchange_evaluation(position, chess.Move.from_uci(capture)) >= 0
                for capture in legal_captures_on(position, reply.to_square)
            )

        return ClaimedProblem(f"allows_double_attack_{reply.uci()}", reply.uci(), False, forks)
    return None


def neutralizing_response(board: chess.Board, reply_uci: str) -> str | None:
    """Find an answer to the reply that loses nothing by static exchange, which is a hint and not proof."""
    position = _after(board, chess.Move.from_uci(reply_uci))
    if position is None:
        return None
    mover = position.turn
    before = material_balance(board, mover)
    for answer in sorted(position.legal_moves, key=lambda m: m.uci()):
        end = position.copy(stack=False)
        end.push(answer)
        if end.is_checkmate():
            return answer.uci()
        if material_balance(end, mover) < before or find_mate_in_one_moves(end):
            continue
        if all(static_exchange_evaluation(end, capture) <= 0
               for capture in end.legal_moves if end.is_capture(capture)):
            return answer.uci()
    return None


@dataclass(frozen=True)
class AlternativeSearch:
    """Engine scores for other legal moves that share a claimed problem."""

    expected_scores: Mapping[str, float]
    searches: tuple[SearchResult, ...] = ()
    complete: bool = True


def search_alternatives(
    hypotheses: Sequence[ExplanationHypothesis], history: PositionHistory, pair: tuple[str, str],
    *, pool: StockfishPool, profile: Profile, node_cap: int,
) -> AlternativeSearch:
    """Look for strong moves that share a claimed problem, using the pair's own final budget.

    A mate on the next move needs no search: no move that allows it can be better than another.
    """
    root = board_from_history(history)
    sharing: set[str] = set()
    for hypothesis in hypotheses:
        problem = claimed_problem(hypothesis.proposed_mechanism)
        if problem is not None and not problem.decisive:
            sharing.update(problem.moves_with_it(root))
    sharing -= set(pair)
    if not sharing:
        return AlternativeSearch({})

    searches: list[SearchResult] = []
    remaining = node_cap

    def search(budget: int, **options) -> SearchResult | None:
        nonlocal remaining
        if remaining < max(MIN_SEARCH_NODES, budget):
            return None
        result = pool.search_sync(
            history, node_budget=budget, clear_hash=True, phase=4,
            root_side=history.current_position.turn, **options,
        )
        searches.append(result)
        remaining = 0 if search_stops_session(result) else remaining - result.nodes_searched
        return result if result.status == "COMPLETE" else None

    # The engine's own favourites come first, then the moves that win the most material.
    overview = search(profile.baseline_nodes, multipv=profile.multipv)
    if overview is None:
        return AlternativeSearch({}, tuple(searches), complete=False)
    favourites = [line.moves_uci[0] for line in overview.lines if line.moves_uci]
    ordered = sorted(sharing, key=lambda uci: (
        favourites.index(uci) if uci in favourites else len(favourites),
        -immediate_material_change(root, chess.Move.from_uci(uci)), uci,
    ))
    scores = {}
    for uci in ordered[:_MAX_ALTERNATIVES]:
        result = search(profile.confirmation_nodes, multipv=1, restricted_root_move=uci)
        score = result.lines[0].evaluation.expected_score if result is not None and result.lines else None
        if score is None:
            return AlternativeSearch(scores, tuple(searches), complete=False)
        scores[uci] = score
    return AlternativeSearch(scores, tuple(searches))
