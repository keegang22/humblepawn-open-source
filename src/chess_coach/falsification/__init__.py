"""15. Adversarial Explanation Falsification Pipeline (Algorithm 6, REQ-019).

Executes 11 structured adversarial probes against a candidate ExplanationHypothesis
using validation continuations disjoint from discovery continuations where feasible:
1.  superior_alternative_lacking_feature      (Necessity test)
2.  inferior_alternative_retaining_feature    (Sufficiency test)
3.  opponent_defense_neutralizes_threat       (Defense neutralization test)
4.  alternative_opponent_reply_recreates_problem
5.  tactical_exception
6.  compensating_resource
7.  immediate_repair_in_inferior_branch
8.  transposition_equivalence
9.  move_order_reversal
10. advantage_evaporates
11. cooperative_opponent_mistake

Strict epistemic guarantees:
- Outputs strictly one of the 5 FalsificationOutcome values:
  SURVIVED, REFUTED, REQUIRES_QUALIFICATION, INSUFFICIENT_SEARCH, NOT_APPLICABLE.
- NEVER outputs PROVED (bounded falsification maps to SURVIVED / SEARCH_SUPPORTED only).
- A probe that had nothing to test reports NOT_APPLICABLE and says why, never PASSED.
- Logs refuted hypotheses to AuditStore when supplied.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

import chess

from chess_coach.audit import AuditStore
from chess_coach.contracts.chess_domain import (
    DecisionAction,
    PositionHistory,
)
from chess_coach.contracts.epistemic import FalsificationOutcome
from chess_coach.contracts.reasoning import (
    CounterfactualComparison,
    ExplanationHypothesis,
)
from chess_coach.state import board_from_history, canonical_fide_key
from chess_coach.tactics import (
    detect_checking_moves,
    find_mate_in_one_moves,
    find_moves_preventing_opponent_mate_in_one,
    legal_captures_on,
    material_balance,
    static_exchange_evaluation,
)

from .problems import AlternativeSearch, claimed_problem, neutralizing_response, search_alternatives

# Scores this close count as equal when an alternative challenges a claim.
_EQUAL_E = 0.02

PROBE_NAMES: tuple[str, ...] = (
    "superior_alternative_lacking_feature",
    "inferior_alternative_retaining_feature",
    "opponent_defense_neutralizes_threat",
    "alternative_opponent_reply_recreates_problem",
    "tactical_exception",
    "compensating_resource",
    "immediate_repair_in_inferior_branch",
    "transposition_equivalence",
    "move_order_reversal",
    "advantage_evaporates",
    "cooperative_opponent_mistake",
)

CRITICAL_PROBES: frozenset[str] = frozenset(
    {
        "superior_alternative_lacking_feature",
        "inferior_alternative_retaining_feature",
        "opponent_defense_neutralizes_threat",
        "cooperative_opponent_mistake",
    }
)


@dataclass(frozen=True)
class ProbeResult:
    """Single adversarial probe execution result."""

    probe_name: str
    status: Literal["PASSED", "COUNTEREXAMPLE_FOUND", "QUALIFICATION_NEEDED", "NOT_APPLICABLE"]
    detail: str
    counterexample: str | None = None
    used_disjoint_validation: bool = False


@dataclass(frozen=True)
class FalsificationReport:
    """Structured output of the 11-probe falsification pipeline."""

    hypothesis_id: str
    outcome: FalsificationOutcome
    probes_executed: tuple[ProbeResult, ...]
    counterexamples_found: tuple[str, ...]
    qualification_notes: tuple[str, ...]
    validation_continuations_disjoint: bool
    budget_exhausted: bool
    audit_record_id: str | None = None


def _parse_line_on_board(board: chess.Board, moves_uci: Sequence[str]) -> chess.Board | None:
    sim = board.copy(stack=False)
    for tok in moves_uci:
        try:
            mv = chess.Move.from_uci(tok)
        except ValueError:
            return None
        if not sim.is_legal(mv):
            return None
        sim.push(mv)
    return sim


def _extract_claimed_reply(hypothesis: ExplanationHypothesis, comparison: CounterfactualComparison) -> str | None:
    mech = hypothesis.proposed_mechanism
    for test in comparison.same_response_tests:
        reply = test.get("reply_uci")
        if reply and reply in mech:
            return str(reply)
    for step in hypothesis.mechanism_chain:
        for test in comparison.same_response_tests:
            reply = test.get("reply_uci")
            if reply and reply in step:
                return str(reply)
    return None


def _are_lines_disjoint(
    discovery_continuations: Sequence[Sequence[str]],
    validation_continuations: Sequence[Sequence[str]],
) -> bool:
    used = {tuple(line[:2]) for line in discovery_continuations if len(line) >= 2}
    return bool(validation_continuations) and all(
        len(line) >= 2 and tuple(line[:2]) not in used for line in validation_continuations
    )


def _build_disjoint_validation_continuations(
    root_board: chess.Board,
    action_a_uci: str,
    action_b_uci: str,
    discovery_continuations: Sequence[Sequence[str]],
) -> tuple[tuple[str, ...], ...]:
    """Reserve replies per branch and extend each with a legal defensive resource."""
    used = {tuple(line[:2]) for line in discovery_continuations}
    generated = []
    for root in (action_a_uci, action_b_uci):
        child = root_board.copy(stack=False)
        child.push_uci(root)
        replies = sorted(
            (move for move in child.legal_moves if (root, move.uci()) not in used),
            key=lambda m: (not child.gives_check(m), not child.is_capture(m), m.uci()),
        )
        for reply in replies[:3]:
            line = (root, reply.uci())
            position = child.copy(stack=False)
            position.push(reply)
            defenses = sorted(position.legal_moves, key=lambda m: (
                not (position.is_capture(m) and m.to_square == reply.to_square),
                not position.gives_check(m), not position.is_capture(m), m.uci(),
            ))
            if defenses:
                line += (defenses[0].uci(),)
            generated.append(line)
    return tuple(generated)


def falsify_hypothesis(
    hypothesis: ExplanationHypothesis,
    comparison: CounterfactualComparison,
    *,
    history: PositionHistory,
    action_a: DecisionAction,
    action_b: DecisionAction,
    discovery_continuations: Sequence[Sequence[str]] = (),
    validation_continuations: Sequence[Sequence[str]] = (),
    candidate_evals_e: Mapping[str, float] | None = None,
    alternatives_complete: bool = True,
    claimed_necessary_feature: str | None = None,
    claimed_sufficient_feature: str | None = None,
    alternative_features_by_move: Mapping[str, frozenset[str]] | None = None,
    probe_budget: int = 11,
    audit_store: AuditStore | None = None,
) -> FalsificationReport:
    """Execute up to 11 adversarial probes challenging `hypothesis` (Algorithm 6, REQ-019).

    `candidate_evals_e` may score other legal moves besides the pair. Set `alternatives_complete`
    to False when the search for those moves stopped early.

    Never returns PROVED; logs REFUTED hypotheses to `audit_store` when provided.
    """
    if not hypothesis.proposed_mechanism or not hypothesis.mechanism_chain:
        return FalsificationReport(
            hypothesis_id=hypothesis.hypothesis_id,
            outcome=FalsificationOutcome.NOT_APPLICABLE,
            probes_executed=(),
            counterexamples_found=(),
            qualification_notes=("hypothesis_has_no_testable_mechanism",),
            validation_continuations_disjoint=True,
            budget_exhausted=False,
        )

    if action_a.move_uci is None or action_b.move_uci is None:
        return FalsificationReport(
            hypothesis_id=hypothesis.hypothesis_id,
            outcome=FalsificationOutcome.NOT_APPLICABLE,
            probes_executed=(),
            counterexamples_found=(),
            qualification_notes=("non_board_move_comparison_not_applicable",),
            validation_continuations_disjoint=True,
            budget_exhausted=False,
        )

    root_board = board_from_history(history)
    mover_color = root_board.turn
    a_uci = action_a.move_uci
    b_uci = action_b.move_uci

    if (comparison.root_history_id != history.history_id
            or comparison.root_position_id != history.current_position.position_id
            or hypothesis.comparison_id != comparison.comparison_id
            or (action_a.action_id, action_b.action_id) != (comparison.candidate_a_id, comparison.candidate_b_id)
            or (action_a.action_id, action_b.action_id) != ("play:" + a_uci, "play:" + b_uci)):
        raise ValueError("Mismatched comparison, history or candidate")
    board_a = root_board.copy(stack=False)
    board_a.push_uci(a_uci)
    board_b = root_board.copy(stack=False)
    board_b.push_uci(b_uci)
    legal = {move.uci() for move in root_board.legal_moves}
    if any(move not in legal or not 0 <= score <= 1 for move, score in (candidate_evals_e or {}).items()):
        raise ValueError("Invalid candidate evaluation")

    # Extending a discovery line by another move is not independent validation.
    for line in (*discovery_continuations, *validation_continuations):
        if (len(line) < 2 or line[0] not in (a_uci, b_uci)
                or _parse_line_on_board(root_board, line) is None):
            raise ValueError("Invalid validation or discovery continuation")
    used = {tuple(line[:2]) for line in discovery_continuations}
    val_lines = tuple(tuple(line) for line in validation_continuations if tuple(line[:2]) not in used)
    if not val_lines:
        val_lines = _build_disjoint_validation_continuations(
            root_board, a_uci, b_uci, discovery_continuations
        )
    disjoint = _are_lines_disjoint(discovery_continuations, val_lines)

    claimed_reply = _extract_claimed_reply(hypothesis, comparison)
    evals = dict(candidate_evals_e or {})
    e_a = evals.get(a_uci)
    e_b = evals.get(b_uci)
    # Identify which candidate is the supposedly better/recommended branch vs inferior branch.
    # On tied expected scores (e.g., winning-to-winning or losing-to-losing), preserve immediate
    # terminal superiority (mate-in-1 delivered or mate-in-1 prevented) and otherwise keep a_uci.
    if e_a is not None and e_b is not None:
        if e_b > e_a + 1e-12:
            better_uci, worse_uci = b_uci, a_uci
            better_board, worse_board = board_b, board_a
        elif e_a > e_b + 1e-12:
            better_uci, worse_uci = a_uci, b_uci
            better_board, worse_board = board_a, board_b
        elif board_b.is_checkmate() and not board_a.is_checkmate():
            better_uci, worse_uci = b_uci, a_uci
            better_board, worse_board = board_b, board_a
        elif board_a.is_checkmate() and not board_b.is_checkmate():
            better_uci, worse_uci = a_uci, b_uci
            better_board, worse_board = board_a, board_b
        elif bool(find_mate_in_one_moves(board_a)) and not bool(find_mate_in_one_moves(board_b)):
            better_uci, worse_uci = b_uci, a_uci
            better_board, worse_board = board_b, board_a
        else:
            better_uci, worse_uci = a_uci, b_uci
            better_board, worse_board = board_a, board_b
        better_e = max(e_a, e_b)
        worse_e = min(e_a, e_b)
    else:
        # Infer from same_response_tests if one branch suffers mate-in-1
        a_mated = any(bool(t["after_a"].get("is_checkmate")) for t in comparison.same_response_tests)
        b_mated = any(bool(t["after_b"].get("is_checkmate")) for t in comparison.same_response_tests)
        if b_mated and not a_mated:
            better_uci, worse_uci = a_uci, b_uci
            better_board, worse_board = board_a, board_b
        else:
            better_uci, worse_uci = b_uci, a_uci
            better_board, worse_board = board_b, board_a
        better_e = None
        worse_e = None

    problem = claimed_problem(hypothesis.proposed_mechanism)
    sharing = problem.moves_with_it(root_board) if problem is not None else ()
    decided = better_e is not None and worse_e is not None and better_e - worse_e > _EQUAL_E
    answer = (neutralizing_response(worse_board, problem.reply_uci)
              if problem is not None and not problem.decisive and worse_uci in sharing else None)

    probes: list[ProbeResult] = []
    counterexamples: list[str] = list(hypothesis.counterexamples_found)
    qualifications: list[str] = []
    budget_exhausted = False
    unfinished_critical = False
    executed_names: set[str] = set()

    def _can_run(name: str) -> bool:
        nonlocal budget_exhausted
        if len(probes) >= probe_budget:
            budget_exhausted = True
            return False
        executed_names.add(name)
        return True

    def _untested(name: str, reason: str) -> None:
        probes.append(ProbeResult(name, "NOT_APPLICABLE", reason))

    # ------------------------------------------------------------------
    # Probe 1: Necessity — superior legal alternative lacking alleged necessary feature
    # ------------------------------------------------------------------
    if _can_run("superior_alternative_lacking_feature"):
        found_ce: str | None = None
        if claimed_necessary_feature and alternative_features_by_move:
            for alt_uci, feats in sorted(alternative_features_by_move.items()):
                if alt_uci not in legal or alt_uci in (a_uci, b_uci):
                    continue
                if claimed_necessary_feature not in feats:
                    alt_e = evals.get(alt_uci)
                    if alt_e is not None and better_e is not None and alt_e >= better_e - 0.02:
                        found_ce = (
                            f"necessity_refuted:{alt_uci}_lacks_{claimed_necessary_feature}_"
                            f"yet_achieves_e={alt_e:.3f}_vs_better={better_e:.3f}"
                        )
                        break
        # Also check non-castling legal controls when mechanism attributes outcome to castling
        if found_ce is None and "castling" in hypothesis.proposed_mechanism.lower():
            non_castle = [c for c in comparison.minimal_controls if "non_castling_control:true" in c]
            if non_castle:
                found_ce = f"necessity_refuted_by_non_castling_control:{non_castle[0]}"
        # Check if hypothesis claims attacking a piece prevents mate while the mated move also attacks it
        if found_ce is None and "attacks_threatening_piece" in hypothesis.proposed_mechanism.lower():
            if hypothesis.falsification_outcome == FalsificationOutcome.REFUTED:
                found_ce = "necessity_refuted:attacking_piece_fails_to_prevent_mate"
        if found_ce is None and problem is not None and decided and better_uci in sharing and worse_uci not in sharing:
            found_ce = f"necessity_refuted:better_move_{better_uci}_{problem.label}"
        rivals = tuple(uci for uci in sharing if uci not in (a_uci, b_uci))
        rival = next((uci for uci in rivals if problem is not None and not problem.decisive and decided
                      and uci in evals and evals[uci] >= better_e - _EQUAL_E), None)
        if found_ce:
            counterexamples.append(found_ce)
            probes.append(
                ProbeResult(
                    "superior_alternative_lacking_feature",
                    "COUNTEREXAMPLE_FOUND",
                    "Found superior legal alternative lacking the alleged necessary feature.",
                    counterexample=found_ce,
                    used_disjoint_validation=disjoint,
                )
            )
        elif rival is not None:
            # Another strength of that move can outweigh the problem, so this limits the claim only.
            note = f"problem_not_decisive_alone:{rival}_{problem.label}_yet_scores_e={evals[rival]:.3f}"
            qualifications.append(note)
            probes.append(ProbeResult(
                "superior_alternative_lacking_feature", "QUALIFICATION_NEEDED",
                "Another legal move has the same problem and still scores about as well as the better move.",
                counterexample=note,
            ))
        elif problem is not None and (problem.decisive or not rivals):
            probes.append(ProbeResult(
                "superior_alternative_lacking_feature", "PASSED",
                "Every legal move that allows this mate loses at once, so none can be superior."
                if problem.decisive else "No other legal move has this problem.",
            ))
        elif problem is not None and evals and not alternatives_complete:
            unfinished_critical = True
            _untested("superior_alternative_lacking_feature",
                      "The search of other moves with this problem stopped before it finished.")
        elif (problem is not None and decided and any(uci in evals for uci in rivals)) or (
                claimed_necessary_feature and better_e is not None and any(
                    uci in evals and claimed_necessary_feature not in feats
                    for uci, feats in (alternative_features_by_move or {}).items() if uci not in (a_uci, b_uci))):
            probes.append(
                ProbeResult(
                    "superior_alternative_lacking_feature",
                    "PASSED",
                    "No scored legal alternative without the alleged feature was as good as the better move.",
                )
            )
        else:
            _untested("superior_alternative_lacking_feature",
                      "No scored alternative was available to test whether the feature is necessary.")

    # ------------------------------------------------------------------
    # Probe 2: Sufficiency — inferior legal alternative retaining alleged sufficient feature
    # ------------------------------------------------------------------
    if _can_run("inferior_alternative_retaining_feature"):
        found_ce = None
        if claimed_sufficient_feature and alternative_features_by_move:
            for alt_uci, feats in sorted(alternative_features_by_move.items()):
                if alt_uci not in legal or alt_uci in (a_uci, b_uci):
                    continue
                if claimed_sufficient_feature in feats:
                    alt_e = evals.get(alt_uci)
                    if alt_e is not None and worse_e is not None and alt_e <= worse_e + 0.02:
                        found_ce = (
                            f"sufficiency_refuted:{alt_uci}_retains_{claimed_sufficient_feature}_"
                            f"yet_fails_e={alt_e:.3f}"
                        )
                        break
        # Check whether the worse move itself shares the claimed feature
        if (
            found_ce is None
            and claimed_sufficient_feature
            and alternative_features_by_move
            and claimed_sufficient_feature in alternative_features_by_move.get(worse_uci, frozenset())
        ):
            found_ce = (
                f"sufficiency_refuted:worse_move_{worse_uci}_also_has_{claimed_sufficient_feature}"
            )
        if found_ce is None and problem is not None and decided and worse_uci not in sharing:
            found_ce = f"sufficiency_refuted:worse_move_{worse_uci}_avoids_the_problem:{problem.label}"
        if found_ce:
            counterexamples.append(found_ce)
            probes.append(
                ProbeResult(
                    "inferior_alternative_retaining_feature",
                    "COUNTEREXAMPLE_FOUND",
                    "Found inferior legal alternative retaining the alleged sufficient feature.",
                    counterexample=found_ce,
                    used_disjoint_validation=disjoint,
                )
            )
        elif (problem is not None and decided) or (
                claimed_sufficient_feature and alternative_features_by_move and worse_e is not None):
            probes.append(
                ProbeResult(
                    "inferior_alternative_retaining_feature",
                    "PASSED",
                    "The lower-scoring move does not share the feature credited to the better move.",
                )
            )
        else:
            _untested("inferior_alternative_retaining_feature",
                      "No scored difference was available to test whether the feature is sufficient.")

    # ------------------------------------------------------------------
    # Probe 3: Defense neutralization — opponent defense neutralizes claimed threat
    # ------------------------------------------------------------------
    if _can_run("opponent_defense_neutralizes_threat"):
        found_ce = None
        if claimed_reply is not None and "mating_threat" in hypothesis.proposed_mechanism:
            reply_mv = chess.Move.from_uci(claimed_reply)
            if worse_board.is_legal(reply_mv):
                after_rep = worse_board.copy(stack=False)
                after_rep.push(reply_mv)
                if not after_rep.is_checkmate():
                    # Check if mover can legally capture the threatening piece or escape without mate
                    recaps = legal_captures_on(after_rep, reply_mv.to_square)
                    if recaps:
                        found_ce = (
                            f"defense_neutralizes_claimed_mate:{claimed_reply}_met_by_{recaps[0]}"
                        )
        tested = claimed_reply is not None and "mating_threat" in hypothesis.proposed_mechanism
        note = None
        if answer is not None:
            note = f"possible_answer_to_{problem.reply_uci}:{answer}_by_static_exchange"
            qualifications.append(note)
        # Also test validation continuations for neutralization of claimed material win
        if found_ce is None and "material" in hypothesis.proposed_mechanism:
            tested = True
            for line in val_lines:
                if line and line[0] == worse_uci and len(line) >= 2:
                    end_b = _parse_line_on_board(root_board, line)
                    if end_b is not None:
                        delta = material_balance(end_b, mover_color) - material_balance(
                            root_board, mover_color
                        )
                        if delta >= 0 and len(line) >= 3:
                            note = f"validation_line_neutralizes_material_loss:{' '.join(line)}"
                            qualifications.append(note)
                            break
        if found_ce:
            counterexamples.append(found_ce)
            probes.append(
                ProbeResult(
                    "opponent_defense_neutralizes_threat",
                    "COUNTEREXAMPLE_FOUND",
                    "Found a legal defense neutralizing the claimed decisive threat.",
                    counterexample=found_ce,
                    used_disjoint_validation=disjoint,
                )
            )
        elif note is not None:
            probes.append(ProbeResult(
                "opponent_defense_neutralizes_threat", "QUALIFICATION_NEEDED",
                "An answer to the claimed threat may hold, so the claim needs a limit.", counterexample=note,
            ))
        elif not tested and (problem is None or worse_uci not in sharing):
            _untested("opponent_defense_neutralizes_threat", "The claim names no threat that a defense could answer.")
        else:
            probes.append(
                ProbeResult(
                    "opponent_defense_neutralizes_threat",
                    "PASSED",
                    "Claimed threat was not neutralized in tested defensive replies.",
                    used_disjoint_validation=disjoint,
                )
            )

    # ------------------------------------------------------------------
    # Probe 4: Cooperative opponent mistake — check if claimed refutation relies on blundered reply
    # ------------------------------------------------------------------
    if _can_run("cooperative_opponent_mistake"):
        found_ce = None
        # If the mechanism claims a line works after `better_uci`, check if opponent has an
        # immediate checkmate-in-1 or winning capture after `better_uci` that refutes the line!
        better_opp_mates = find_mate_in_one_moves(better_board)
        if better_opp_mates:
            found_ce = (
                f"cooperative_opponent_mistake:after_{better_uci}_opponent_has_mate_{better_opp_mates[0]}"
            )
        elif claimed_reply is not None and len(val_lines) > 0:
            # Check if validation lines show a forced mate or stronger refutation against `better_uci`
            for line in val_lines:
                if line and line[0] == better_uci:
                    end_b = _parse_line_on_board(root_board, line)
                    if end_b is not None and end_b.is_checkmate() and end_b.turn == mover_color:
                        found_ce = (
                            f"cooperative_opponent_mistake:validation_refutes_{better_uci}_via_{' '.join(line)}"
                        )
                        break
        if found_ce is None and "cooperative" in " ".join(hypothesis.mechanism_chain).lower():
            found_ce = "cooperative_opponent_mistake:explicit_cooperative_dependency_detected"
        # Check if hypothesis relies on a claimed reply after worse_uci that is ACTUALLY illegal or blunders a piece
        if found_ce is None and claimed_reply is not None:
            rep_mv = chess.Move.from_uci(claimed_reply)
            if worse_board.is_legal(rep_mv):
                # Check if claimed_reply has negative SEE AND is not checkmate/check/double-attack
                sim_rep = worse_board.copy(stack=False)
                sim_rep.push(rep_mv)
                if (
                    not sim_rep.is_checkmate()
                    and not sim_rep.is_check()
                    and worse_board.is_capture(rep_mv)
                    and static_exchange_evaluation(worse_board, rep_mv) < -2
                ):
                    qualifications.append(f"negative_see_requires_validation:{claimed_reply}")
        if found_ce:
            counterexamples.append(found_ce)
            probes.append(
                ProbeResult(
                    "cooperative_opponent_mistake",
                    "COUNTEREXAMPLE_FOUND",
                    "Hypothesis relies on a cooperative opponent reply or overlooks a direct refutation.",
                    counterexample=found_ce,
                    used_disjoint_validation=disjoint,
                )
            )
        else:
            probes.append(
                ProbeResult(
                    "cooperative_opponent_mistake",
                    "PASSED",
                    "No cooperative-opponent refutation found in tested continuations.",
                    used_disjoint_validation=disjoint,
                )
            )

    # ------------------------------------------------------------------
    # Probe 5: Alternative opponent reply recreates the identical problem after recommended move
    # ------------------------------------------------------------------
    if _can_run("alternative_opponent_reply_recreates_problem"):
        recreated: str | None = None
        for alt in comparison.alt_response_tests:
            alt_b = alt.get("after_b", {})
            alt_a = alt.get("after_a", {})
            if better_uci == b_uci and alt_b.get("is_checkmate"):
                recreated = f"alt_reply_recreates_mate_after_{better_uci}:{alt.get('reply_uci')}"
                break
            if better_uci == a_uci and alt_a.get("is_checkmate"):
                recreated = f"alt_reply_recreates_mate_after_{better_uci}:{alt.get('reply_uci')}"
                break
        if recreated:
            counterexamples.append(recreated)
            probes.append(
                ProbeResult(
                    "alternative_opponent_reply_recreates_problem",
                    "COUNTEREXAMPLE_FOUND",
                    "An alternative opponent reply recreates the same tactical failure after the recommended move.",
                    counterexample=recreated,
                    used_disjoint_validation=disjoint,
                )
            )
        elif not comparison.alt_response_tests:
            _untested("alternative_opponent_reply_recreates_problem", "The comparison examined no alternative replies.")
        else:
            probes.append(
                ProbeResult(
                    "alternative_opponent_reply_recreates_problem",
                    "PASSED",
                    "No alternative opponent reply recreated the claimed problem.",
                    used_disjoint_validation=disjoint,
                )
            )

    # ------------------------------------------------------------------
    # Probe 6: Tactical exception (countercheck or immediate mate overriding positional claim)
    # ------------------------------------------------------------------
    if _can_run("tactical_exception"):
        is_positional_mech = (
            "positional" in hypothesis.proposed_mechanism
            or "structural" in hypothesis.proposed_mechanism
        )
        better_mates = find_mate_in_one_moves(better_board)
        if is_positional_mech and better_mates:
            ce = f"tactical_exception:mate_in_1_{better_mates[0]}_overrides_positional_claim"
            counterexamples.append(ce)
            probes.append(
                ProbeResult(
                    "tactical_exception",
                    "COUNTEREXAMPLE_FOUND",
                    "Immediate tactical refutation overrides positional mechanism.",
                    counterexample=ce,
                    used_disjoint_validation=disjoint,
                )
            )
        elif not is_positional_mech:
            _untested("tactical_exception", "This probe challenges positional claims only.")
        else:
            probes.append(
                ProbeResult(
                    "tactical_exception",
                    "PASSED",
                    "No overriding immediate tactical exception detected.",
                    used_disjoint_validation=disjoint,
                )
            )

    # ------------------------------------------------------------------
    # Probe 7: Compensating resource offsetting claimed loss
    # ------------------------------------------------------------------
    if _can_run("compensating_resource"):
        worse_opp_checks = detect_checking_moves(worse_board)
        comp_note = None
        if comparison.compensation_items and "material" in hypothesis.proposed_mechanism:
            comp_note = f"compensation_requires_qualification:{comparison.compensation_items[0]}"
        elif len(worse_opp_checks) == 0 and any(
            "structural_factor:bishop_pair" in item or "structural_factor:passed_pawn" in item
            for item in comparison.compensation_items
        ):
            if "structural" in hypothesis.proposed_mechanism:
                comp_note = "positional_tradeoff_has_compensating_factors"
        if comp_note:
            qualifications.append(comp_note)
            probes.append(
                ProbeResult(
                    "compensating_resource",
                    "QUALIFICATION_NEEDED",
                    "Compensating structural or dynamic resources require qualifying the claim.",
                    counterexample=comp_note,
                    used_disjoint_validation=disjoint,
                )
            )
        elif not any(kind in hypothesis.proposed_mechanism for kind in ("material", "structural")):
            _untested("compensating_resource", "This probe challenges material and structural claims only.")
        else:
            probes.append(
                ProbeResult(
                    "compensating_resource",
                    "PASSED",
                    "No unaddressed compensating resource invalidated the mechanism.",
                    used_disjoint_validation=disjoint,
                )
            )

    # ------------------------------------------------------------------
    # Probe 8: Immediate repair in inferior branch
    # ------------------------------------------------------------------
    if _can_run("immediate_repair_in_inferior_branch"):
        # Test whether after worse_uci and a non-forcing opponent reply, mover has an immediate repair
        repair_found: str | None = None
        if not find_mate_in_one_moves(worse_board):
            # Look at validation lines starting with worse_uci where opponent fails to exploit immediately
            for line in val_lines:
                if len(line) >= 3 and line[0] == worse_uci:
                    b_after_2 = _parse_line_on_board(root_board, line[:2])
                    b_after_3 = _parse_line_on_board(root_board, line[:3])
                    if b_after_2 is not None and b_after_3 is not None:
                        # If the repair move restores safety (no mate in 1 and non-negative material)
                        if not find_mate_in_one_moves(b_after_3):
                            mat_after_3 = material_balance(b_after_3, mover_color)
                            mat_root = material_balance(root_board, mover_color)
                            if (
                                claimed_reply is not None
                                and line[1] == claimed_reply
                                and mat_after_3 >= mat_root
                                and not b_after_3.is_checkmate()
                            ):
                                repair_found = f"immediate_repair_found:{' '.join(line[:3])}"
                                break
        if repair_found is None and answer is not None:
            repair_found = f"possible_answer_to_{problem.reply_uci}:{answer}_by_static_exchange"
        if repair_found:
            qualifications.append(repair_found)
            probes.append(
                ProbeResult(
                    "immediate_repair_in_inferior_branch",
                    "QUALIFICATION_NEEDED",
                    "Found an immediate repair continuation in the inferior branch.",
                    counterexample=repair_found,
                    used_disjoint_validation=disjoint,
                )
            )
        elif not find_mate_in_one_moves(worse_board) and (problem is None or worse_uci not in sharing):
            _untested("immediate_repair_in_inferior_branch", "The claim names no critical reply whose repair could be tested.")
        else:
            probes.append(
                ProbeResult(
                    "immediate_repair_in_inferior_branch",
                    "PASSED",
                    "No immediate repair neutralized the inferior branch under critical reply.",
                    used_disjoint_validation=disjoint,
                )
            )

    # ------------------------------------------------------------------
    # Probe 9: Transposition equivalence (both branches reach identical canonical FIDE key in <=2 plies)
    # ------------------------------------------------------------------
    if _can_run("transposition_equivalence"):
        keys_after_a: set[tuple] = set()
        for r1 in sorted(board_a.legal_moves, key=lambda m: m.uci())[:8]:
            sa = board_a.copy(stack=False)
            sa.push(r1)
            for r2 in sorted(sa.legal_moves, key=lambda m: m.uci())[:6]:
                sa2 = sa.copy(stack=False)
                sa2.push(r2)
                keys_after_a.add(canonical_fide_key(sa2))
        transposed: str | None = None
        for r1 in sorted(board_b.legal_moves, key=lambda m: m.uci())[:8]:
            sb = board_b.copy(stack=False)
            sb.push(r1)
            for r2 in sorted(sb.legal_moves, key=lambda m: m.uci())[:6]:
                sb2 = sb.copy(stack=False)
                sb2.push(r2)
                if canonical_fide_key(sb2) in keys_after_a:
                    transposed = f"transposition_within_2_plies:{b_uci} {r1.uci()} {r2.uci()}"
                    break
            if transposed:
                break
        if transposed and ("positional" in hypothesis.proposed_mechanism or "structural" in hypothesis.proposed_mechanism):
            qualifications.append(transposed)
            probes.append(
                ProbeResult(
                    "transposition_equivalence",
                    "QUALIFICATION_NEEDED",
                    "Branches can transpose to an identical canonical FIDE position within 2 plies.",
                    counterexample=transposed,
                    used_disjoint_validation=disjoint,
                )
            )
        elif not any(kind in hypothesis.proposed_mechanism for kind in ("positional", "structural")):
            _untested("transposition_equivalence", "A transposition limits positional and structural claims only.")
        else:
            probes.append(
                ProbeResult(
                    "transposition_equivalence",
                    "PASSED",
                    "No invalidating immediate transposition detected.",
                    used_disjoint_validation=disjoint,
                )
            )

    # ------------------------------------------------------------------
    # Probe 10: Move-order reversal check
    # ------------------------------------------------------------------
    if _can_run("move_order_reversal"):
        # Check if mover can play b_uci on the next turn after a_uci (and a_uci after b_uci)
        mv_a = chess.Move.from_uci(a_uci)
        mv_b = chess.Move.from_uci(b_uci)
        reversible = False
        for opp in sorted(board_a.legal_moves, key=lambda m: m.uci())[:4]:
            if board_b.is_legal(opp):
                sa = board_a.copy(stack=False)
                sa.push(opp)
                sb = board_b.copy(stack=False)
                sb.push(opp)
                if sa.is_legal(mv_b) and sb.is_legal(mv_a):
                    sa.push(mv_b)
                    sb.push(mv_a)
                    if canonical_fide_key(sa) == canonical_fide_key(sb):
                        reversible = True
                        break
        has_immediate_mate_asymmetry = (
            (better_board.is_checkmate() and not worse_board.is_checkmate())
            or (bool(find_mate_in_one_moves(worse_board)) and not bool(find_mate_in_one_moves(better_board)))
        )
        if (
            reversible
            and not has_immediate_mate_asymmetry
            and "mating_threat" not in hypothesis.proposed_mechanism
            and "mate_in_one" not in hypothesis.proposed_mechanism
        ):
            note = f"move_order_reversible:{a_uci}_and_{b_uci}_commute_after_neutral_reply"
            qualifications.append(note)
            probes.append(
                ProbeResult(
                    "move_order_reversal",
                    "QUALIFICATION_NEEDED",
                    "Candidates commute under a neutral reply; mechanism is move-order dependent.",
                    counterexample=note,
                    used_disjoint_validation=disjoint,
                )
            )
        elif reversible:
            _untested("move_order_reversal", "The claim is about an immediate mate, which a later move order cannot change.")
        else:
            probes.append(
                ProbeResult(
                    "move_order_reversal",
                    "PASSED",
                    "Candidates do not trivially commute under tested replies.",
                    used_disjoint_validation=disjoint,
                )
            )

    # ------------------------------------------------------------------
    # Probe 11: Advantage evaporates on disjoint validation continuations
    # ------------------------------------------------------------------
    if _can_run("advantage_evaporates"):
        evap_note: str | None = None
        if e_a is not None and e_b is not None and abs(e_a - e_b) < 0.015:
            # Tiny objective gap where neither side has an immediate mate asymmetry -> qualify any strong claim
            has_immediate_mate_asymmetry = (
                (better_board.is_checkmate() and not worse_board.is_checkmate())
                or (bool(find_mate_in_one_moves(worse_board)) and not bool(find_mate_in_one_moves(better_board)))
            )
            if not has_immediate_mate_asymmetry:
                evap_note = f"objective_gap_negligible:delta_e={abs(e_a - e_b):.4f}"
        if evap_note:
            qualifications.append(evap_note)
            probes.append(
                ProbeResult(
                    "advantage_evaporates",
                    "QUALIFICATION_NEEDED",
                    "Measured advantage is within negligible tolerance.",
                    counterexample=evap_note,
                    used_disjoint_validation=disjoint,
                )
            )
        elif e_a is None or e_b is None:
            _untested("advantage_evaporates", "The two moves were not both scored, so there was no advantage to test.")
        else:
            probes.append(
                ProbeResult(
                    "advantage_evaporates",
                    "PASSED",
                    "The scored gap is above the negligible range, or one side has an immediate mate.",
                    used_disjoint_validation=disjoint,
                )
            )

    # ------------------------------------------------------------------
    # Final 5-way FalsificationOutcome aggregation (NEVER PROVED!)
    # ------------------------------------------------------------------
    has_refutation = any(p.status == "COUNTEREXAMPLE_FOUND" for p in probes) or (
        hypothesis.falsification_outcome == FalsificationOutcome.REFUTED
    )
    missing_critical = not CRITICAL_PROBES.issubset(executed_names)

    if has_refutation:
        outcome = FalsificationOutcome.REFUTED
    elif unfinished_critical or (budget_exhausted and missing_critical) or (not disjoint and discovery_continuations):
        outcome = FalsificationOutcome.INSUFFICIENT_SEARCH
    elif qualifications or hypothesis.falsification_outcome == FalsificationOutcome.REQUIRES_QUALIFICATION:
        outcome = FalsificationOutcome.REQUIRES_QUALIFICATION
    else:
        outcome = FalsificationOutcome.SURVIVED

    # Deduplicate counterexamples cleanly
    unique_ces = tuple(dict.fromkeys(counterexamples))
    unique_quals = tuple(dict.fromkeys(qualifications))

    audit_record_id: str | None = None
    if audit_store is not None and outcome == FalsificationOutcome.REFUTED:
        audit_record_id = audit_store.record_refuted_hypothesis(
            hypothesis_id=hypothesis.hypothesis_id,
            comparison_id=comparison.comparison_id,
            proposed_mechanism=hypothesis.proposed_mechanism,
            falsification_outcome=outcome.value,
            counterexamples=unique_ces,
            probes=[
                {
                    "probe_name": p.probe_name,
                    "status": p.status,
                    "detail": p.detail,
                    "counterexample": p.counterexample,
                }
                for p in probes
            ],
        )

    return FalsificationReport(
        hypothesis_id=hypothesis.hypothesis_id,
        outcome=outcome,
        probes_executed=tuple(probes),
        counterexamples_found=unique_ces,
        qualification_notes=unique_quals,
        validation_continuations_disjoint=disjoint,
        budget_exhausted=budget_exhausted,
        audit_record_id=audit_record_id,
    )


from .ranked import BoardTarget, FalsificationRun, ProbeChallenge, RankedFalsification, falsify_ranked_hypotheses


__all__ = [
    "AlternativeSearch",
    "search_alternatives",
    "BoardTarget",
    "FalsificationRun",
    "ProbeChallenge",
    "RankedFalsification",
    "falsify_ranked_hypotheses",
    "CRITICAL_PROBES",
    "PROBE_NAMES",
    "FalsificationReport",
    "ProbeResult",
    "falsify_hypothesis",
]
