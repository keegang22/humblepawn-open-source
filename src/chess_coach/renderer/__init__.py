"""24. Deterministic grammar-aware natural-language renderer across detail levels 1-4 (REQ-029).

Realizes prose strictly from preverified ApprovedClaim units and an approved ExplanationPlan:
- Observable, non-presumptive language (NEVER mind-reading or Stockfish personification).
- Adapts detail depth across levels 1..4 and pedagogical styles (`concise_supportive`,
  `analytical_direct`, `socratic_guided`).
- Supports recognition questions, conditional phrasing, explicit uncertainty notices,
  and section-level abstention when a section lacks backing claims.
- Emits deterministic clause-to-claim trace records for `25_report_audit`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from chess_coach.contracts.communication import ApprovedClaim, ExplanationPlan


@dataclass(frozen=True)
class RenderedDraft:
    """Pre-audit rendered report draft with exact clause-to-claim traceability."""

    plan_id: str
    style_id: str
    detail_level: Literal[1, 2, 3, 4]
    sections: tuple[dict[str, Any], ...]
    clause_traces: tuple[dict[str, Any], ...]
    abstained_sections: tuple[str, ...]


# Claims that state the difference. Everything else explains or limits it.
SUMMARY_TEMPLATES = frozenset({
    "exact_bounded_shortest_mate", "exact_bounded_proof", "ranking_preference", "ranking_without_mechanism_notice",
    "verified_board_difference_no_ranking", "pawn_recapture_contrast", "exact_decision_regret",
})

# These differences say little until the squares are named, so every level names them.
NEEDS_BOARD_DETAIL = frozenset({
    "allows_double_attack", "double_attack", "skewer", "discovered_attack", "absolute_pin",
})

# Per mechanism: a one-sentence contrast, a guiding question, and where the idea stops applying.
_DEPTH_WORDING = {
    "mate_in_one_threat": ("{a} mates now. {b} misses it.",
                           "Which checks do you have, and can the king answer each one?",
                           "A check is not mate if the king can move, or if a piece can block or capture."),
    "prevents_mate_in_one": ("{a} stops the mate in one that {b} allows.",
                             "After each defense, which of the opponent's checks could still be mate?",
                             "This comparison covers mate in one. Longer attacks need their own check."),
    "checking_move": ("Unlike {b}, {a} gives check.",
                      "How can the king answer: move, block or capture?",
                      "A check can backfire when the reply captures the checking piece."),
    "absolute_pin": ("Unlike {b}, {a} pins a piece to the king.",
                     "What stands behind this piece on the same line?",
                     "Some pinned pieces can still move along the line of the pin."),
    "double_attack": ("Unlike {b}, {a} creates a double attack.",
                      "Which reply would save both pieces?",
                      "A double attack can fail when the attacking piece can be captured."),
    "promotion_threat": ("Unlike {b}, {a} promotes a pawn.",
                         "Which pawns can promote on this move?",
                         "A promoted piece can still be captured, so check who controls the promotion square."),
    "allows_double_attack": ("Unlike {b}, {a} allows a safe reply that attacks two pieces.",
                             "Which reply would attack two of your pieces at once?",
                             "The attack gains less if one move saves both pieces."),
    "skewer": ("Unlike {b}, {a} creates a skewer.",
               "Which enemy pieces share a line, and what could attack the front one?",
               "A skewer can fail when the front piece moves away with check."),
    "discovered_attack": ("Unlike {b}, {a} uncovers an attack.",
                          "Which of your pieces is blocking a rook, bishop or queen?",
                          "The attack can fail when the opponent blocks the line or captures the attacking piece."),
    "passed_pawn": ("Unlike {b}, {a} creates a passed pawn.",
                    "After the pawn trade, which pawns have no enemy pawns left ahead of them?",
                    "A passed pawn can still be blocked or captured by pieces."),
    "castling_rights": ("Unlike {b}, {a} gives up {wing} castling.",
                        "Do you still want to castle on that side?",
                        "Losing this right matters less when castling there would be unsafe."),
    "doubled_pawns": ("Unlike {b}, {a} leaves doubled pawns.",
                      "Which files will your pawns stand on after the capture?",
                      "Doubled pawns can open a useful file or diagonal in return."),
    "isolated_pawn": ("Unlike {b}, {a} leaves a pawn isolated.",
                      "After the trade, which pawns have no friendly pawn on a neighboring file?",
                      "An isolated pawn can still support active pieces."),
    "bishop_pair": ("Unlike {b}, {a} gains the bishop pair.",
                    "After the trade, who still has both bishops?",
                    "Knights can be stronger than bishops in closed positions."),
    "rook_behind_passed_pawn": ("Unlike {b}, {a} places a rook behind a passed pawn.",
                                "Can a rook get behind the passed pawn?",
                                "Tactics can make another rook square better."),
    "king_opposition": ("Unlike {b}, {a} takes the opposition in a king and pawn ending.",
                        "How many squares are between the kings, and whose move is it?",
                        "A spare pawn move can change who holds the opposition."),
    "piece_development": ("Unlike {b}, {a} develops a minor piece.",
                          "Which knights and bishops are still on their starting squares?",
                          "Development can wait when the opponent has an immediate threat."),
}


# One line for the difference, one habit to practise. The detail sentence names the squares.
_CONCEPT_WORDING = {
    "promotion_threat": ("{a} promotes a pawn. {b} does not.",
                         "Before a quiet move, check whether any pawn can promote now."),
    "allows_double_attack": ("After {a}, one safe reply attacks two loose or more valuable pieces. {b} avoids that attack.",
                             "Before you move, look for replies that attack two of your pieces at once."),
    "skewer": ("{a} creates a skewer that {b} does not create.",
               "When two enemy pieces share a line, look for a rook, bishop or queen move that attacks the front one."),
    "discovered_attack": ("{a} uncovers an attack that {b} does not uncover.",
                          "When a piece blocks your own rook, bishop or queen, check what moving it uncovers."),
    "passed_pawn": ("{a} creates a passed pawn. {b} does not.",
                    "Before a pawn trade, check which pawns will have no enemy pawns left ahead of them."),
    "castling_rights": ("{a} gives up {wing} castling. {b} does not.",
                        "Before moving a king or rook, check whether you still want to castle on that side."),
    "doubled_pawns": ("{a} leaves doubled pawns. {b} does not.",
                      "Before capturing with a pawn, picture the pawn files afterward."),
    "isolated_pawn": ("{a} leaves a pawn isolated. {b} does not.",
                      "After a pawn trade, check whether each pawn still has a friendly pawn on a neighboring file."),
    "bishop_pair": ("{a} gains the bishop pair. {b} does not.",
                    "Before trading a bishop, count who will still have both."),
    "rook_behind_passed_pawn": ("{a} places a rook behind a passed pawn. {b} does not.",
                                "When a passed pawn appears, check whether a rook can get behind it."),
    "king_opposition": ("{a} takes the opposition in a king and pawn ending. {b} does not.",
                        "In king and pawn endings, count the squares between the kings before you move."),
    "piece_development": ("{a} develops a minor piece. {b} does not.",
                          "In the opening, check which knights and bishops are still on their starting squares."),
}


def _concept_detail(predicate: str, move: str, slots) -> str:
    squares = str(slots.get("squares", "")).split(",")
    names = str(slots.get("pieces", "")).split(",")
    placed = [f"the {name} on {square}" for name, square in zip(names, squares)]
    if predicate == "castling_rights":
        return f"After {move}, castling {slots['wing']} is unavailable for the rest of the game."
    if predicate == "promotion_threat":
        return f"The pawn becomes a {names[0]} on {squares[0]}."
    if predicate == "allows_double_attack":
        targets = f"{', '.join(placed[1:-1])} and {placed[-1]}"
        return (f"After {move}, {slots['san_reply']} attacks {targets}. "
                f"Nothing can capture {placed[0]} on the next move.")
    if predicate == "skewer":
        return f"After {move}, {placed[0]} attacks {placed[1]}, with {placed[2]} behind it on the same line."
    if predicate == "discovered_attack":
        return f"After {move}, {placed[0]} attacks {placed[1]} along the opened line."
    if predicate == "passed_pawn":
        return (f"After {move}, no enemy pawns stand ahead of {placed[0]} "
                "on its own file or the files next to it.")
    if predicate == "doubled_pawns":
        return f"After {move}, the pawns on {' and '.join(squares)} share a file and can't protect each other."
    if predicate == "isolated_pawn":
        return f"After {move}, {placed[0]} has no friendly pawn on a neighboring file to protect it."
    if predicate == "bishop_pair":
        return f"After {move}, the bishops on {' and '.join(squares)} cover both colors. The opponent does not have both."
    if predicate == "rook_behind_passed_pawn":
        return f"After {move}, {placed[0]} stands behind the passed pawn on {squares[1]}."
    if predicate == "king_opposition":
        return (f"After {move}, the kings on {squares[0]} and {squares[1]} face each other "
                "with one empty square between them, and the opponent is to move.")
    return f"The {names[0]} leaves its starting square for {squares[0]}."


def _format_action_label(raw: str | int | float) -> str:
    text = str(raw)
    if text.startswith("play:"):
        return text[5:]
    if text.startswith("claim_now:"):
        return f"draw claim ({text[10:].lower().replace('_', ' ')})"
    return text


def _realize_claim_sentence(
    claim: ApprovedClaim,
    *,
    style_id: str,
    detail_level: Literal[1, 2, 3, 4],
) -> str:
    slots = claim.slot_values
    key = claim.template_key
    cand_a = slots.get("san_candidate_a") or _format_action_label(slots.get("candidate_a", "option A"))
    cand_b = slots.get("san_candidate_b") or _format_action_label(slots.get("candidate_b", "option B"))

    if key == "legal_move_count":
        return f"Legal board moves in this position: {slots['count']}."
    if key == "repetition_count":
        count = int(slots["count"])
        return f"This position has appeared {count} {'time' if count == 1 else 'times'} in this game."
    if key == "draw_claim_available":
        reason = str(slots["reason"]).lower().replace("_", " ")
        return f"A draw can be claimed now by {reason.removesuffix(' rule')}."
    if key == "en_passant_illegal":
        if style_id == "concise_supportive":
            return f"An en passant capture on {slots['square']} is illegal here."
        return f"The position has an en passant target on {slots['square']}, with no legal en passant capture."
    if key == "branch_move_legality":
        path = slots.get("san_path") or slots["path"]
        if slots.get("pawn_push"):
            square = str(slots["pawn_push"])
            if slots.get("blocker"):
                return f"After {path}, the {slots['blocker']} on {square} blocks the {square[0]}-pawn's advance."
            if slots["legal"]:
                return f"After {path}, the {square[0]}-pawn can still advance to {square}."
        legality = "legal" if slots["legal"] else "illegal"
        probe = str(slots["probe"])
        move = slots.get("san_probe") or f"the move from {probe[:2]} to {probe[2:4]}"
        return f"After {path}, {move} is {legality}."
    if key == "pawn_recapture_contrast":
        front, other = str(slots["front"]), slots["other"]
        return f"{cand_a} leaves doubled pawns on {front} and {other}."
    if key == "pawn_recapture_alternative":
        return (f"Those pawns can't protect each other on the same file. "
                f"{cand_b} makes the same capture and keeps a single pawn on that file.")
    if key == "verified_rule_relationship":
        if slots["relation"] == "RESOURCE_PREVENTED":
            return (f"After {slots['first']}, the opponent has an immediate mate. "
                    f"After {slots['second']}, the opponent has no immediate mate.")
        first = "legal" if slots["first_predicate"] == "legal_move" else "illegal"
        second = "illegal" if first == "legal" else "legal"
        first_path, first_move = str(slots["first"]).rsplit(" ", 1)
        second_path, second_move = str(slots["second"]).rsplit(" ", 1)
        return f"After {first_path}, {first_move} is {first}. After {second_path}, {second_move} is {second}."
    if key == "exact_outcome":
        path = slots.get("san_path") or slots["path"]
        if path and slots.get("ending") in {"CHECKMATE", "STALEMATE"}:
            ending = str(slots["ending"]).lower()
            return f"{path} ends in {ending}."
        location = f"After {path}" if path else "Here"
        result = {0.0: "a loss", 0.5: "a draw", 1.0: "a win"}[float(slots["utility"])]
        if slots["source"] == "EXACT_TABLEBASE":
            return f"{location}, Syzygy confirms {result} ({slots['utility']:.1f} game points) for the side that started the line."
        return f"{location}, the rules confirm {result} for the side that started the line."
    if key == "search_observation":
        if slots.get("san_path"):
            line = f"One line Stockfish examined starts {slots['san_path']}."
            if detail_level == 4:
                line += (f" It scored {slots['cp']} centipawns from the {slots['perspective']} perspective "
                         f"at depth {slots['depth']}.")
            return line
        return (f"Stockfish recorded {slots['cp']} centipawns from the {slots['perspective']} perspective "
                f"at depth {slots['depth']} on the examined line {slots['path']}.")
    if key == "exact_decision_regret":
        move = slots.get("san_action") or _format_action_label(slots["action"])
        outcomes = {0.0: "a loss", 0.5: "a draw", 1.0: "a win"}
        played, best = outcomes[slots["played_utility"]], outcomes[slots["best_utility"]]
        if played == best:
            return f"{move} preserves the result available here: {best}."
        return f"{move} turns {best} into {played}."

    if key == "exact_bounded_shortest_mate":
        side = str(slots.get("proving_side", "the attacking side")).lower()
        horizon = slots.get("horizon_plies", 1)
        return (
            f"Within the verified {horizon}-ply horizon, {cand_a} forces checkmate for {side} "
            f"and is verified as the shortest mate within that bound."
        )

    if key == "exact_bounded_proof":
        side = str(slots.get("proving_side", "the attacking side")).lower()
        horizon = slots.get("horizon_plies", 1)
        return (
            f"Within the verified {horizon}-ply horizon, {cand_a} forces checkmate for {side} "
            f"against every legal defensive reply."
        )

    if key == "ranking_preference":
        verdict = str(slots.get("ranking_verdict", "STABLE_SEARCH_PREFERENCE"))
        r_low = slots.get("regret_lower")
        r_high = slots.get("regret_upper")
        if detail_level >= 3 and r_low is not None and r_high is not None:
            return (
                f"Within the search horizon examined, engine analysis prefers {cand_a} over {cand_b} "
                f"({verdict.lower().replace('_', ' ')}, estimated expected-score regret [{r_low}, {r_high}])."
            )
        return f"Within the search horizon examined, engine analysis prefers {cand_a} over {cand_b}."

    if key == "ranking_without_mechanism_notice":
        return (
            f"An engine preference between {cand_a} and {cand_b} was recorded, "
            f"while no verified human-understandable mechanism was established."
        )

    if key == "verified_board_difference_no_ranking":
        witness = slots.get("mate_reply")
        if style_id == "concise_supportive" and slots.get("mechanism") in _DEPTH_WORDING:
            if witness:
                verb = "mates now" if slots["mechanism"] == "mate_in_one_threat" else "stops mate in one"
                return f"{cand_a} {verb}. {cand_b} allows {witness}."
            return _DEPTH_WORDING[slots["mechanism"]][0].format(a=cand_a, b=cand_b, wing=slots.get("wing", ""))
        descriptions = {
            "mate_in_one_threat": (f"{cand_a} mates immediately. {cand_b} allows {witness}." if witness
                                   else f"{cand_a} mates immediately. {cand_b} misses mate in one."),
            "checking_move": f"{cand_a} gives check. {cand_b} leaves the opposing king out of check.",
            "prevents_mate_in_one": (
                f"{cand_b} allows {witness}, a mate in one." if witness
                else f"{cand_b} leaves the opponent a mate in one."
            ),
            "absolute_pin": f"{cand_a} creates a pin against the king that {cand_b} does not create.",
            "double_attack": f"{cand_a} creates a double attack that {cand_b} does not create.",
        }
        if slots.get("mechanism") in descriptions:
            return descriptions[slots["mechanism"]]
        if slots.get("mechanism") in _CONCEPT_WORDING:
            return _CONCEPT_WORDING[slots["mechanism"]][0].format(a=cand_a, b=cand_b, wing=slots.get("wing", ""))
        mech = str(slots.get("mechanism", "board difference")).replace("_", " ")
        return (
            f"Rules-level comparison notes a verified board difference between {cand_a} and {cand_b}: "
            f"{mech}. No objective engine grade is claimed."
        )

    if key == "verified_difference_unlinked":
        mech = str(slots.get("mechanism", "board difference")).replace("_", " ")
        return (
            f"Separately, rules-level inspection observes a verified difference between {cand_a} and {cand_b}: "
            f"{mech}."
        )

    if key == "supported_mechanism_explanation":
        mech = str(slots.get("mechanism", "tactical or positional factor")).replace("_", " ")
        if "because" in claim.authorized_connectives:
            if style_id == "concise_supportive":
                return (
                    f"The critical difference between {cand_a} and {cand_b} stands out because "
                    f"of {mech}."
                )
            return (
                f"Comparing {cand_a} with {cand_b}, the verified evidence supports {cand_a} because "
                f"of {mech}."
            )
        return f"The critical difference between {cand_a} and {cand_b} involves {mech}."

    if key == "observable_board_fact":
        pred = str(slots.get("predicate", "board condition")).replace("_", " ")
        squares = str(slots.get("squares", "")).strip()
        moves = str(slots.get("san_moves") or slots.get("moves", "")).strip()
        if slots.get("predicate") in _CONCEPT_WORDING and (slots.get("pieces") or slots.get("wing")):
            return _concept_detail(str(slots["predicate"]), moves, slots)
        if pred == "absolute pin" and "," in squares:
            pinned, king = squares.split(",", 1)
            return f"After {moves}, moving the piece on {pinned} off the pin line would expose the king on {king}."
        if pred == "double attack" and "," in squares:
            actor, targets = squares.split(",", 1)
            return f"After {moves}, the piece on {actor} attacks the pieces on {targets.replace(',', ', ')}."
        if pred == "prevents mate in one":
            if slots.get("evasion"):
                return f"After {moves}, {slots['same_check']} can be met by {slots['evasion']}."
            return f"After {moves}, the opponent has no mate in one."
        if pred == "mate in one threat":
            if slots.get("adjacent_checker"):
                return (f"The {slots['adjacent_checker']} checks from {slots['check_square']}, right next to the king "
                        f"on {slots['king_square']}. There is no square to block on.")
            if slots.get("king_square"):
                return f"On {slots['king_square']}, the king has no escape, block or capture against {moves}."
            return f"After {moves}, the king is in check and there is no legal reply."
        if pred == "checking move":
            return f"After {moves}, the opponent must deal with the check."
        detail_parts = []
        if squares:
            detail_parts.append(f"on {squares}")
        if moves:
            detail_parts.append(f"involving {moves}")
        suffix = f" ({'; '.join(detail_parts)})" if detail_parts else ""
        return f"Observed board fact: {pred}{suffix}."

    if key == "uncertainty_notice":
        return {
            "no_verified_mechanism_found": "The search preference is clear, while the reason is still unverified.",
            "no_causal_link_verified": "The board difference is clear. Its effect on the evaluation is unverified.",
            "move_order_reversible": ("After some replies both moves can still be played in either order. "
                                      "This difference may be temporary."),
        }.get(str(slots.get("limitation")), "The search tested a limited set of continuations.")

    if key == "player_self_report_observation":
        moves = str(slots.get("moves", "")).strip()
        pred = str(slots.get("predicate", "reported line")).replace("_", " ")
        return f"Based on your reported calculation ({pred}: {moves}), the verified board replay records a concrete divergence."

    return "There is no verified explanation for this point."


def _deeper_points(claim: ApprovedClaim, detail_level: int) -> tuple[tuple[str, str], ...]:
    """Add where the idea stops at level 3, and exactly what was checked at level 4."""
    slots = claim.slot_values
    mechanism = slots.get("mechanism")
    if claim.template_key != "verified_board_difference_no_ranking" or mechanism not in _DEPTH_WORDING:
        return ()
    points = []
    if detail_level >= 3:
        points.append(("concept_boundary", _DEPTH_WORDING[mechanism][2]))
    if detail_level == 4:
        a = slots.get("san_candidate_a") or _format_action_label(slots["candidate_a"])
        b = slots.get("san_candidate_b") or _format_action_label(slots["candidate_b"])
        points.append(("check_scope", {
            "mate_in_one_threat": f"After {a}, the opponent has no legal moves.",
            "prevents_mate_in_one": f"Every legal reply to {a} was tested. None gives mate.",
        }.get(str(mechanism), f"This compares the positions right after each move. It does not rank {a} and {b}.")))
    return tuple(points)


def _next_time(claim: ApprovedClaim, style_id: str = "analytical_direct") -> str | None:
    key, slots = claim.template_key, claim.slot_values
    if style_id == "socratic_guided":
        if key == "verified_board_difference_no_ranking" and slots["mechanism"] in _DEPTH_WORDING:
            return _DEPTH_WORDING[slots["mechanism"]][1]
        if key == "pawn_recapture_contrast":
            return "Which pawn files would each recapture leave behind?"
        if key == "branch_move_legality" and slots.get("pawn_push"):
            return f"Does the piece occupy a square your pawn needs, like {slots['pawn_push']}?"
        if key == "exact_outcome" and slots.get("ending") == "STALEMATE":
            return "After your move, does the opponent still have a legal move?"
        if key == "verified_rule_relationship" and slots["relation"] == "RESOURCE_PREVENTED":
            return "After each defense, which of the opponent's checks could still be mate?"
    if key == "verified_board_difference_no_ranking" and slots["mechanism"] in _CONCEPT_WORDING:
        return _CONCEPT_WORDING[slots["mechanism"]][1]
    if key == "verified_board_difference_no_ranking":
        return {
            "mate_in_one_threat": "Check your own forcing moves first. Can the king answer every check?",
            "prevents_mate_in_one": "Before settling on a defense, test the opponent's checks. Can any of them still mate?",
            "checking_move": "For each check, ask how the king can answer: move, block or capture?",
            "absolute_pin": "Follow the line through the pinned piece to the king before counting that piece as a defender.",
            "double_attack": "When one move attacks two targets, look for a reply that saves both.",
        }.get(str(slots["mechanism"]))
    if key == "pawn_recapture_contrast":
        return "When two pieces can recapture, compare the pawn files each recapture leaves behind."
    if key == "branch_move_legality" and slots.get("pawn_push"):
        return f"Before developing the piece, check whether it occupies a square your pawn needs, like {slots['pawn_push']}."
    if key == "exact_outcome" and slots.get("ending") == "STALEMATE":
        return "Before a quiet move against a boxed-in king, check that the opponent still has a legal move."
    if key == "verified_rule_relationship" and slots["relation"] == "RESOURCE_PREVENTED":
        return "Test the opponent's checks after each candidate defense."
    return None


def render_explanation_plan(
    plan: ExplanationPlan,
    approved_claims: Sequence[ApprovedClaim],
    *,
    style_id: str | None = None,
    detail_level: Literal[1, 2, 3, 4] | None = None,
    complete: bool = False,
) -> RenderedDraft:
    """Deterministically render an ExplanationPlan + ApprovedClaims into traced prose sections."""
    eff_style = style_id or plan.style_id
    eff_detail: Literal[1, 2, 3, 4] = detail_level or plan.detail_level
    claims_by_id = {c.claim_id: c for c in approved_claims}

    ordered_claims = [claims_by_id[cid] for cid in plan.ordered_claim_ids if cid in claims_by_id]
    coached_contrast = complete and any(_next_time(claim) for claim in ordered_claims)

    # Partition claims into sections cleanly
    summary_claims = [
        c
        for c in ordered_claims
        if c.template_key in SUMMARY_TEMPLATES
    ]
    mechanism_claims = [
        c
        for c in ordered_claims
        if c.template_key
        in (
            "supported_mechanism_explanation",
            "verified_difference_unlinked",
            "observable_board_fact",
            "player_self_report_observation",
            "pawn_recapture_alternative",
        )
    ]
    uncertainty_claims = [c for c in ordered_claims if c.template_key == "uncertainty_notice"]
    if complete:
        assigned = {c.claim_id for c in (*summary_claims, *mechanism_claims, *uncertainty_claims)}
        remaining = [c for c in ordered_claims if c.claim_id not in assigned]
        if not summary_claims and remaining:
            summary_claims.append(remaining.pop(0))
        mechanism_claims.extend(remaining)

    sections_out: list[dict[str, Any]] = []
    traces_out: list[dict[str, Any]] = []
    abstained: list[str] = []
    clause_counter = 0
    headings = {"summary": "What changed", "mechanism": "Why it mattered", "recognition_question": "Next time"}
    if any(claim.slot_values.get("mechanism") in _CONCEPT_WORDING for claim in ordered_claims):
        # The board difference is verified. Its effect on the result is not claimed.
        headings["mechanism"] = "On the board"

    def _emit_section(section_name: str, sec_claims: Sequence[ApprovedClaim]) -> None:
        nonlocal clause_counter
        if not sec_claims:
            abstained.append(section_name)
            return
        clauses: list[dict[str, Any]] = []
        lines = [(claim, claim.template_key, _realize_claim_sentence(claim, style_id=eff_style, detail_level=eff_detail))
                 for claim in sec_claims]
        if complete and section_name == "mechanism":
            lines += [(claim, key, text) for claim in summary_claims for key, text in _deeper_points(claim, eff_detail)]
        for claim, template_key, text in lines:
            clause_counter += 1
            clause_id = f"cl_{clause_counter:03d}"
            clauses.append({"clause_id": clause_id, "claim_id": claim.claim_id, "text": text})
            traces_out.append(
                {
                    "clause_id": clause_id,
                    "section": section_name,
                    "claim_id": claim.claim_id,
                    "template_key": template_key,
                    "dependency_fingerprint": claim.dependency_fingerprint,
                    "supporting_fact_ids": list(claim.supporting_fact_ids),
                    "supporting_relation_ids": list(claim.supporting_relation_ids),
                    "authorized_connectives": list(claim.authorized_connectives),
                    "authorized_quantifier": claim.authorized_quantifier.value,
                    "certificate_id": claim.certificate_id,
                    "text": text,
                }
            )
        section = {"section": section_name, "text": " ".join(c["text"] for c in clauses), "clauses": clauses}
        if coached_contrast and section_name in headings:
            section["heading"] = headings[section_name]
        sections_out.append(section)

    for sec in plan.ordered_sections:
        if sec == "summary":
            chosen = summary_claims or ordered_claims[:1]
            _emit_section("summary", chosen)
        elif sec == "mechanism":
            limit = 2 if eff_detail <= 2 and not complete else len(mechanism_claims)
            _emit_section("mechanism", mechanism_claims[:limit])
        elif sec == "recognition_question":
            if plan.recognition_question_id and (mechanism_claims or summary_claims):
                if complete:
                    guidance = next(((claim, text) for claim in (*summary_claims, *mechanism_claims)
                                     if (text := _next_time(claim, eff_style)) is not None), None)
                    if guidance is None:
                        abstained.append(sec)
                        continue
                    anchor, q_text = guidance
                else:
                    anchor = (mechanism_claims or summary_claims)[0]
                    q_text = _next_time(anchor) or "Compare the two moves. Which square changes hands?"
                clause_counter += 1
                clause_id = f"cl_{clause_counter:03d}"
                section = {
                    "section": sec, "question_id": plan.recognition_question_id, "text": q_text,
                    "clauses": [{"clause_id": clause_id, "claim_id": anchor.claim_id, "text": q_text}],
                }
                if complete:
                    section["heading"] = headings[sec]
                sections_out.append(section)
                traces_out.append(
                    {
                        "clause_id": clause_id,
                        "section": "recognition_question",
                        "claim_id": anchor.claim_id,
                        "template_key": "recognition_prompt",
                        "dependency_fingerprint": anchor.dependency_fingerprint,
                        "supporting_fact_ids": list(anchor.supporting_fact_ids),
                        "supporting_relation_ids": list(anchor.supporting_relation_ids),
                        "authorized_connectives": list(anchor.authorized_connectives),
                        "authorized_quantifier": anchor.authorized_quantifier.value,
                        "certificate_id": anchor.certificate_id,
                        "text": q_text,
                    }
                )
            else:
                abstained.append("recognition_question")
        elif sec == "variations":
            if plan.variation_ids_to_display and ordered_claims:
                anchor = ordered_claims[0]
                clause_counter += 1
                clause_id = f"cl_{clause_counter:03d}"
                v_text = "Replay the checked lines on the board."
                sections_out.append(
                    {
                        "section": "variations",
                        "variation_ids": list(plan.variation_ids_to_display),
                        "text": v_text,
                        "clauses": [{"clause_id": clause_id, "claim_id": anchor.claim_id, "text": v_text}],
                    }
                )
                traces_out.append(
                    {
                        "clause_id": clause_id,
                        "section": "variations",
                        "claim_id": anchor.claim_id,
                        "template_key": "variations_list",
                        "dependency_fingerprint": anchor.dependency_fingerprint,
                        "supporting_fact_ids": list(anchor.supporting_fact_ids),
                        "supporting_relation_ids": list(anchor.supporting_relation_ids),
                        "authorized_connectives": list(anchor.authorized_connectives),
                        "authorized_quantifier": anchor.authorized_quantifier.value,
                        "certificate_id": anchor.certificate_id,
                        "text": v_text,
                    }
                )
            else:
                abstained.append("variations")
        elif sec == "uncertainty":
            if uncertainty_claims:
                _emit_section("uncertainty", uncertainty_claims)
            elif plan.uncertainty_notices and ordered_claims:
                anchor = ordered_claims[0]
                clauses = []
                for note in plan.uncertainty_notices:
                    clause_counter += 1
                    clause_id = f"cl_{clause_counter:03d}"
                    u_text = f"Uncertainty notice: {note}."
                    clauses.append({"clause_id": clause_id, "claim_id": anchor.claim_id, "text": u_text})
                    traces_out.append(
                        {
                            "clause_id": clause_id,
                            "section": "uncertainty",
                            "claim_id": anchor.claim_id,
                            "template_key": "uncertainty_notice",
                            "dependency_fingerprint": anchor.dependency_fingerprint,
                            "supporting_fact_ids": list(anchor.supporting_fact_ids),
                            "supporting_relation_ids": list(anchor.supporting_relation_ids),
                            "authorized_connectives": list(anchor.authorized_connectives),
                            "authorized_quantifier": anchor.authorized_quantifier.value,
                            "certificate_id": anchor.certificate_id,
                            "text": u_text,
                        }
                    )
                sections_out.append(
                    {
                        "section": "uncertainty",
                        "text": " ".join(c["text"] for c in clauses),
                        "clauses": clauses,
                    }
                )
            else:
                abstained.append("uncertainty")

    return RenderedDraft(
        plan_id=plan.plan_id,
        style_id=eff_style,
        detail_level=eff_detail,
        sections=tuple(sections_out),
        clause_traces=tuple(traces_out),
        abstained_sections=tuple(abstained),
    )


__all__ = [
    "NEEDS_BOARD_DETAIL",
    "SUMMARY_TEMPLATES",
    "RenderedDraft",
    "render_explanation_plan",
]
