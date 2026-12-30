"""Run the validated tactical predicates on the lines a decision's isolated searches confirmed.

The detectors never see a score. Scores are read here only to leave a line out when the engine
already reports a mate that the line itself does not reach.
"""

from __future__ import annotations

from dataclasses import replace

import chess

from ..contracts.chess_domain import PositionHistory
from ..contracts.epistemic import EvalType
from ..contracts.oracles import EvaluationScore, SearchResult
from ..contracts.reasoning import TacticalEvidence
from ..state import advance_history, board_from_history
from ..stockfish import AdaptiveDecisionAnalysis
from ..tactics import (
    TacticalBoardFact,
    evaluate_compensated_material_concession,
    evaluate_persistent_material_advantage,
    evaluate_tactically_effective_defense,
    evaluate_tactically_sound_capture,
    find_mate_in_one_moves,
    opponent_threats,
    extract_tactical_evidence,
    settle_line,
    sound_capture_evidence,
)

_MATE_SCORES = frozenset({
    EvalType.TERMINAL_CHECKMATE, EvalType.PROVEN_BOUNDED_MATE, EvalType.ENGINE_MATE_ESTIMATE,
})
Line = tuple[tuple[str, ...], EvaluationScore]


def _confirmed_rounds(analysis: AdaptiveDecisionAnalysis) -> list[dict[str, Line]]:
    """The isolated rounds, first budget first, keyed by the move each search was restricted to."""
    rounds: list[dict[str, Line]] = []
    for phase in (3, 5):
        lines = {
            result.restricted_root_move: (result.lines[0].moves_uci, result.lines[0].evaluation)
            for result in analysis.search_results
            if result.phase == phase and result.restricted_root_move and result.status == "COMPLETE"
            and len(result.lines) == 1 and result.lines[0].evaluation.bound_type == "EXACT"
        }
        if lines:
            rounds.append(lines)
    return rounds


def _mate(score: EvaluationScore) -> bool | None:
    """True when the mover mates, False when the mover is mated, None without a mate score."""
    return score.mate_delivering if score.eval_type in _MATE_SCORES else None


def _reply_lines(
    analysis: AdaptiveDecisionAnalysis, child: PositionHistory, confirmed: tuple[str, ...],
) -> list[tuple[str, ...]]:
    """Opponent replies examined after one move: the reply search when it ran, and the main line."""
    lines = [confirmed[1:]] if len(confirmed) > 1 else []
    searches: list[SearchResult] = [
        r for r in analysis.search_results
        if r.phase == 4 and r.root_history_id == child.history_id and r.status == "COMPLETE"
    ]
    lines.extend(line.moves_uci for r in searches for line in r.lines if line.moves_uci)
    return list(dict.fromkeys(lines))


def _round_consequence(
    history: PositionHistory, reference: Line, played: Line, color: chess.Color,
) -> bool | None:
    """Does the played line lose material or the game where the reference line does not?"""
    (ref_moves, ref_score), (played_moves, played_score) = reference, played
    ref, own = settle_line(history, ref_moves, color), settle_line(history, played_moves, color)
    if own is not None and own.checkmated == color:
        return None if ref is None and _mate(ref_score) is False else ref is None or ref.checkmated != color
    if ref is not None and ref.checkmated == (not color):
        return _mate(played_score) is not True
    if ref is None or own is None or _mate(ref_score) is not None or _mate(played_score) is not None:
        return None
    return own.checkmated is None and ref.material_delta - own.material_delta >= 1


def tactical_consequence(
    history: PositionHistory, analysis: AdaptiveDecisionAnalysis, played: str | None, *, tolerance_e: float,
) -> bool | None:
    """Compare the confirmed lines of the played and reference moves. None means not established.

    Equal material on both lines rules a tactic out only when the search also sees no real loss.
    A loss beyond tolerance_e that these lines do not explain stays unresolved.
    """
    reference = analysis.reference_action_id.removeprefix("play:")
    rounds = _confirmed_rounds(analysis)
    if played is None or not rounds:
        return None
    color = board_from_history(history).turn
    if played == reference:
        return False if played in rounds[-1] and settle_line(history, rounds[-1][played][0], color) else None
    if reference not in history.current_position.legal_moves_uci:
        return None
    # A mating reply the reference does not allow is a rule fact and needs no second search.
    if (find_mate_in_one_moves(board_from_history(advance_history(history, played)))
            and not find_mate_in_one_moves(board_from_history(advance_history(history, reference)))):
        return True
    if len(rounds) < 2 or any(move not in lines for lines in rounds for move in (reference, played)):
        return None
    verdicts = {_round_consequence(history, lines[reference], lines[played], color) for lines in rounds}
    verdict = verdicts.pop() if len(verdicts) == 1 else None
    if verdict is False:
        regret = analysis.regret_decision
        if regret is None or regret.r_e_signed is None or regret.r_e_signed > tolerance_e:
            return None
    return verdict


def validated_tactics(
    history: PositionHistory, analysis: AdaptiveDecisionAnalysis, played: str | None,
) -> tuple[TacticalBoardFact, ...]:
    """Predicates 5, 6, 8 and 9 for the played and reference moves, keeping only those that hold."""
    rounds = _confirmed_rounds(analysis)
    if not rounds:
        return ()
    lines = rounds[-1]
    board = board_from_history(history)
    color = board.turn
    reference = analysis.reference_action_id.removeprefix("play:")
    moves = [move for move in dict.fromkeys((played, reference)) if move is not None and move in lines]
    facts: list[TacticalBoardFact] = []
    punished: dict[str, str] = {}
    for move in moves:
        line, score = lines[move]
        child = advance_history(history, move)
        after = board_from_history(child)
        if _mate(score) is not False:
            if board.is_capture(chess.Move.from_uci(move)):
                facts.append(evaluate_tactically_sound_capture(history, move, line))
            facts.append(evaluate_persistent_material_advantage(history, line, color))
            # The board names the compensation. The mover's own expected score says it is enough.
            enough = score.wdl is not None and score.expected_score is not None and score.expected_score >= 0.5
            if enough or _mate(score):
                facts.append(evaluate_compensated_material_concession(history, line, color))
        if len(line) > 1 and _mate(score) is not True and after.is_capture(chess.Move.from_uci(line[1])):
            answer = evaluate_tactically_sound_capture(child, line[1], line[1:])
            # The reply must leave the mover worse off than before the move, not just recapture.
            outcome = settle_line(history, line, color)
            if answer.fact_kind == "TACTICALLY_SOUND_CAPTURE" and outcome is not None and (
                    outcome.checkmated == color or outcome.material_delta < 0):
                facts.append(replace(answer, note=f"after {move}: {answer.note}"))
                punished[move] = line[1]
    mates, captures = opponent_threats(board)
    for move in moves:
        line, score = lines[move]
        child = advance_history(history, move)
        replies = _reply_lines(analysis, child, line)
        # A capture is a real threat only when the other move's confirmed line shows it winning.
        threat = next((reply for other, reply in punished.items() if other != move and reply in captures), None)
        if replies and _mate(score) is None and (mates or threat):
            facts.append(evaluate_tactically_effective_defense(history, move, replies, threatened_reply_uci=threat))
    holding = {
        "TACTICALLY_SOUND_CAPTURE", "TACTICALLY_EFFECTIVE_DEFENSE", "PERSISTENT_MATERIAL_ADVANTAGE",
        "COMPENSATED_MATERIAL_CONCESSION",
    }
    return tuple(fact for fact in facts if fact.fact_kind in holding)


def tactical_evidence(
    history: PositionHistory, analysis: AdaptiveDecisionAnalysis | None, facts: tuple[TacticalBoardFact, ...],
) -> tuple[TacticalEvidence, ...]:
    """Every active tactical concept on the board, then the captures a confirmed branch validated.

    The board part needs no engine. A validated capture may be the move itself or the reply to it,
    so its evidence names the position the capture is made from.
    """
    evidence = list(extract_tactical_evidence(history))
    for fact in facts:
        if analysis is None or fact.fact_kind != "TACTICALLY_SOUND_CAPTURE":
            continue
        for result in reversed(analysis.search_results):
            if result.phase not in (3, 5) or result.status != "COMPLETE" or len(result.lines) != 1:
                continue
            line = result.lines[0]
            offset = next((
                i for i in (0, 1) if line.moves_uci[i:i + len(fact.moves_uci)] == fact.moves_uci), None)
            if offset is None:
                continue
            origin = advance_history(history, line.moves_uci[0]) if offset else history
            evidence.extend(sound_capture_evidence(
                origin, fact.moves_uci[0], validated_branch_id=line.branch_id))
            break
    return tuple({item.evidence_id: item for item in evidence}.values())


__all__ = ["tactical_consequence", "tactical_evidence", "validated_tactics"]
