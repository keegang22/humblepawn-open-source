"""12. Strategic plan modeling and candidate-restricted resource cost (REQ-016).

Implements Section 6G:
  Cost_C(G) = max_{m in C} Q_n(m) - max_{m in C_G} Q_n(m)
where C is the comparably evaluated candidate set and C_G = {m in C : G(m)} is the
qualifying subset for independently verifiable goal predicate G.

Rules enforced:
- Always report C, C_G, and metric_unit alongside Cost_C(G).
- Never describe Cost_C(G) as the intrinsic centipawn value of a chess concept.
- When C_G is empty, return cost_value=None and best_qualifying_value=None with
  explicit GOAL_NOT_WITNESSED_IN_CANDIDATES notice — NEVER claim global impossibility.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Literal

import chess

from chess_coach.contracts.chess_domain import PositionHistory, identity_digest
from chess_coach.contracts.epistemic import (
    EvidenceTag,
    ExplanatoryRelation,
    Quantifier,
    Scope,
    Source,
    Status,
)
from chess_coach.contracts.reasoning import ResourceCost, StrategicPlan
from chess_coach.positional import extract_positional_features
from chess_coach.state import board_from_history


def compute_resource_cost(
    decision_id: str,
    goal_predicate_id: str,
    candidate_values: Mapping[str, float],
    goal_predicate: Callable[[str], bool],
    *,
    metric_unit: Literal["EXPECTED_SCORE", "CENTIPAWNS"] = "EXPECTED_SCORE",
    source: Source = Source.STOCKFISH_SEARCH,
    total_legal_actions: int | None = None,
) -> ResourceCost:
    """Compute candidate-restricted Cost_C(G) per Section 6G (REQ-016).

    Raises ValueError if candidate_values is empty.
    """
    if not candidate_values:
        raise ValueError("candidate_values (C) must be nonempty to compute Cost_C(G)")

    candidate_ids = tuple(sorted(candidate_values.keys()))
    best_overall = max(float(candidate_values[m]) for m in candidate_ids)
    qualifying_ids = tuple(m for m in candidate_ids if bool(goal_predicate(m)))

    coverage_note = (
        f"evaluated {len(candidate_ids)} of {total_legal_actions} legal actions"
        if total_legal_actions is not None
        else f"evaluated {len(candidate_ids)} candidate actions"
    )

    if not qualifying_ids:
        notice = (
            f"GOAL_NOT_WITNESSED_IN_CANDIDATES: goal '{goal_predicate_id}' was not satisfied by "
            f"any candidate in C={list(candidate_ids)} ({coverage_note}, unit={metric_unit}). "
            f"This is a candidate-restricted observation only and does not prove global impossibility."
        )
        return ResourceCost(
            cost_id=identity_digest(
                "resource_cost",
                decision_id,
                goal_predicate_id,
                candidate_ids,
                (),
                metric_unit,
            ),
            decision_id=decision_id,
            goal_predicate_id=goal_predicate_id,
            candidate_set_ids=candidate_ids,
            qualifying_subset_ids=(),
            metric_unit=metric_unit,
            best_overall_value=best_overall,
            best_qualifying_value=None,
            cost_value=None,
            candidate_restricted_notice=notice,
            evidence_tag=EvidenceTag(
                source=source,
                scope=Scope.EXAMINED_CONTINUATIONS,
                status=Status.UNKNOWN,
                quantifier=Quantifier.SOME_EXAMINED,
                relation=ExplanatoryRelation.RESOURCE_COST_CHANGED,
                conditions=(
                    "GOAL_NOT_WITNESSED_IN_CANDIDATES",
                    f"candidate_count:{len(candidate_ids)}",
                    f"unit:{metric_unit}",
                ),
            ),
        )

    best_qualifying = max(float(candidate_values[m]) for m in qualifying_ids)
    cost_value = best_overall - best_qualifying
    if abs(cost_value) < 1e-12:
        cost_value = 0.0

    notice = (
        f"Candidate-restricted Cost_C(G) over C={list(candidate_ids)} with "
        f"C_G={list(qualifying_ids)} ({coverage_note}, unit={metric_unit}): "
        f"max(C)={best_overall:.6g} minus max(C_G)={best_qualifying:.6g} = {cost_value:.6g}. "
        f"Restricted to examined candidates; not an intrinsic concept value."
    )
    return ResourceCost(
        cost_id=identity_digest(
            "resource_cost",
            decision_id,
            goal_predicate_id,
            candidate_ids,
            qualifying_ids,
            metric_unit,
        ),
        decision_id=decision_id,
        goal_predicate_id=goal_predicate_id,
        candidate_set_ids=candidate_ids,
        qualifying_subset_ids=qualifying_ids,
        metric_unit=metric_unit,
        best_overall_value=best_overall,
        best_qualifying_value=best_qualifying,
        cost_value=cost_value,
        candidate_restricted_notice=notice,
        evidence_tag=EvidenceTag(
            source=source,
            scope=Scope.EXAMINED_CONTINUATIONS,
            status=Status.SEARCH_SUPPORTED
            if source == Source.STOCKFISH_SEARCH
            else Status.VERIFIED,
            quantifier=Quantifier.SOME_EXAMINED,
            relation=ExplanatoryRelation.RESOURCE_COST_CHANGED,
            conditions=(
                f"candidate_count:{len(candidate_ids)}",
                f"qualifying_count:{len(qualifying_ids)}",
                f"unit:{metric_unit}",
            ),
        ),
    )


def _validate_single_moves_on_root(board: chess.Board, moves_uci: Sequence[str]) -> tuple[str, ...]:
    valid: list[str] = []
    for uci in moves_uci:
        mv = chess.Move.from_uci(uci)
        if not board.is_legal(mv):
            raise ValueError(f"illegal plan preparation move {uci!r} at current board")
        valid.append(mv.uci())
    return tuple(valid)


def _validate_execution_sequence(board: chess.Board, moves_uci: Sequence[str]) -> tuple[str, ...]:
    sim = board.copy(stack=False)
    out: list[str] = []
    for uci in moves_uci:
        mv = chess.Move.from_uci(uci)
        if not sim.is_legal(mv):
            raise ValueError(f"illegal execution sequence move {uci!r}")
        sim.push(mv)
        out.append(mv.uci())
    return tuple(out)


def build_strategic_plan(
    history: PositionHistory,
    *,
    objective: str,
    enabling_conditions: Sequence[str] = (),
    missing_conditions: Sequence[str] = (),
    candidate_preparation_uci: Sequence[str] = (),
    alternative_preparation_uci: Sequence[str] = (),
    execution_sequence_uci: Sequence[str] = (),
    defensive_interruptions: Sequence[str] = (),
    recovery_options: Sequence[str] = (),
    supporting_variation_ids: Sequence[str] = (),
    evidence_limitations: Sequence[str] = (),
    source: Source = Source.SYMBOLIC_DETECTOR,
) -> StrategicPlan:
    """Construct a verified StrategicPlan contract after checking legal moves on a fresh board."""
    board = board_from_history(history)
    prep = _validate_single_moves_on_root(board, candidate_preparation_uci)
    alt_prep = _validate_single_moves_on_root(board, alternative_preparation_uci)
    exec_seq = _validate_execution_sequence(board, execution_sequence_uci)

    pid = identity_digest(
        "strategic_plan",
        history.history_id,
        objective,
        prep,
        alt_prep,
        exec_seq,
    )
    return StrategicPlan(
        plan_id=pid,
        objective=objective,
        enabling_conditions=tuple(enabling_conditions),
        missing_conditions=tuple(missing_conditions),
        candidate_preparation_uci=prep,
        alternative_preparation_uci=alt_prep,
        execution_sequence_uci=exec_seq,
        defensive_interruptions=tuple(defensive_interruptions),
        recovery_options=tuple(recovery_options),
        supporting_variation_ids=tuple(supporting_variation_ids),
        evidence_limitations=tuple(evidence_limitations)
        or ("Plan feasibility is verified from board legality; objective value requires search.",),
        evidence_tag=EvidenceTag(
            source=source,
            scope=Scope.CURRENT_POSITION,
            status=Status.VERIFIED if source in {Source.CHESS_RULES, Source.SYMBOLIC_DETECTOR} else Status.SEARCH_SUPPORTED,
            quantifier=Quantifier.EXISTS,
            relation=ExplanatoryRelation.RESOURCE_ENABLED,
        ),
    )


def discover_strategic_plans(history: PositionHistory) -> tuple[StrategicPlan, ...]:
    """Deterministically discover legal candidate strategic plans from current position rules/features."""
    board = board_from_history(history)
    color = board.turn
    side_str = "WHITE" if color == chess.WHITE else "BLACK"
    features = extract_positional_features(history)
    plans: list[StrategicPlan] = []

    # 1. Pawn-break preparation plans (e.g., f2-f3 supporting e3-e4, or c2-c4 / e2-e4)
    pawn_breaks = (
        (("e3", "e4", "f2", "f3"), ("c2", "c4", "b2", "b3"))
        if color == chess.WHITE
        else (("e6", "e5", "f7", "f6"), ("c7", "c5", "b7", "b6"))
    )
    for break_from, break_to, supp_from, supp_to in pawn_breaks:
        bf_sq = chess.parse_square(break_from)
        bt_sq = chess.parse_square(break_to)
        sf_sq = chess.parse_square(supp_from)
        st_sq = chess.parse_square(supp_to)
        bf_piece = board.piece_at(bf_sq)
        sf_piece = board.piece_at(sf_sq)
        if (
            bf_piece is not None
            and bf_piece.color == color
            and bf_piece.piece_type == chess.PAWN
            and sf_piece is not None
            and sf_piece.color == color
            and sf_piece.piece_type == chess.PAWN
        ):
            break_mv = chess.Move(bf_sq, bt_sq)
            supp_mv = chess.Move(sf_sq, st_sq)
            break_legal = board.is_legal(break_mv)
            supp_legal = board.is_legal(supp_mv)
            occupant = board.piece_at(st_sq)
            enabling: list[str] = [f"pawn_present:{break_from}", f"support_pawn_present:{supp_from}"]
            missing: list[str] = []
            prep_moves: list[str] = []
            alt_prep: list[str] = []
            if supp_legal:
                enabling.append(f"support_advance_legal:{supp_mv.uci()}")
                prep_moves.append(supp_mv.uci())
            elif occupant is not None and occupant.color == color:
                missing.append(f"support_square_occupied:{st_sq}:{occupant.symbol()}@{supp_to}")
                # Find legal moves vacating st_sq
                for mv in sorted(board.legal_moves, key=lambda m: m.uci()):
                    if mv.from_square == st_sq:
                        prep_moves.append(mv.uci())
                        if len(prep_moves) >= 3:
                            break
            if break_legal:
                enabling.append(f"direct_break_legal:{break_mv.uci()}")
                alt_prep.append(break_mv.uci())
            if prep_moves or alt_prep:
                plans.append(
                    build_strategic_plan(
                        history,
                        objective=f"central_pawn_break_{break_to}",
                        enabling_conditions=enabling,
                        missing_conditions=missing,
                        candidate_preparation_uci=prep_moves[:3],
                        alternative_preparation_uci=alt_prep[:2],
                        execution_sequence_uci=(break_mv.uci(),) if break_legal else (),
                        defensive_interruptions=(
                            f"opponent_controls_or_occupies_{break_to}",
                        ),
                        recovery_options=("maintain_piece_control_over_break_square",),
                        evidence_limitations=(
                            "Derived strictly from legal move structure without engine evaluation.",
                        ),
                        source=Source.CHESS_RULES,
                    )
                )

    # 2. Castling king-safety plan
    castling_moves = [
        mv.uci()
        for mv in sorted(board.legal_moves, key=lambda m: m.uci())
        if board.is_castling(mv)
    ]
    if castling_moves:
        plans.append(
            build_strategic_plan(
                history,
                objective=f"{side_str.lower()}_castling_king_safety",
                enabling_conditions=("castling_legally_available_now",),
                missing_conditions=(),
                candidate_preparation_uci=castling_moves[:1],
                alternative_preparation_uci=castling_moves[1:2],
                execution_sequence_uci=castling_moves[:1],
                defensive_interruptions=("opponent_check_or_castling_transit_attack",),
                recovery_options=("artificial_castling_or_king_shelter_maintenance",),
                evidence_limitations=(
                    "Castling availability is a rule fact; timing depends on tactical checks.",
                ),
                source=Source.CHESS_RULES,
            )
        )

    # 3. Passed-pawn advance plan
    for feat in features:
        if feat.concept_id == "passed_pawn" and feat.side == side_str:
            step = 1 if color == chess.WHITE else -1
            for sq_name in feat.squares:
                sq = chess.parse_square(sq_name)
                next_rank = chess.square_rank(sq) + step
                if 0 <= next_rank < 8:
                    target_sq = chess.square(chess.square_file(sq), next_rank)
                    promo = chess.QUEEN if next_rank in (0, 7) else None
                    mv = chess.Move(sq, target_sq, promotion=promo)
                    if board.is_legal(mv):
                        plans.append(
                            build_strategic_plan(
                                history,
                                objective=f"advance_passed_pawn_{sq_name}",
                                enabling_conditions=(f"passed_pawn:{sq_name}", f"advance_legal:{mv.uci()}"),
                                missing_conditions=(),
                                candidate_preparation_uci=(mv.uci(),),
                                execution_sequence_uci=(mv.uci(),),
                                defensive_interruptions=("opponent_blockade_or_capture_on_advance_square",),
                                recovery_options=("support_passed_pawn_with_rook_or_king",),
                                source=Source.SYMBOLIC_DETECTOR,
                            )
                        )

    # 4. Outpost occupation plan
    for feat in features:
        if feat.concept_id == "outpost_square" and feat.side == side_str:
            for sq_name in feat.squares:
                target_sq = chess.parse_square(sq_name)
                reachers = sorted(
                    mv.uci()
                    for mv in board.legal_moves
                    if mv.to_square == target_sq
                    and (p := board.piece_at(mv.from_square)) is not None
                    and p.piece_type in (chess.KNIGHT, chess.BISHOP)
                )
                if reachers:
                    plans.append(
                        build_strategic_plan(
                            history,
                            objective=f"occupy_outpost_{sq_name}",
                            enabling_conditions=(f"outpost_square:{sq_name}", f"direct_piece_access:{reachers[0]}"),
                            missing_conditions=(),
                            candidate_preparation_uci=reachers[:2],
                            execution_sequence_uci=reachers[:1],
                            defensive_interruptions=("opponent_minor_piece_exchange_on_outpost",),
                            recovery_options=("recapture_with_pawn_or_re_route_piece",),
                            source=Source.SYMBOLIC_DETECTOR,
                        )
                    )

    plans.sort(key=lambda p: (p.objective, p.plan_id))
    return tuple(plans)


__all__ = [
    "build_strategic_plan",
    "compute_resource_cost",
    "discover_strategic_plans",
]
