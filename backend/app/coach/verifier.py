"""Tier 3 deterministic board verifier enforcing occupancy, legal replay, symbols, arrows, and polarity."""

from __future__ import annotations

import re
from typing import Literal

import chess

from backend.app.analysis.dossier import HUMAN_BEST_WIN_PCT_TOLERANCE
from backend.app.analysis.leaks import LocalLeakDescription
from backend.app.coach.ordinary_move import ordinary_move_facts
from backend.app.schemas import (
    CandidateLine,
    CoachingExplanation,
    CoachingLLMOutput,
    PositionDossier,
    VerificationResult,
)

_SQUARE_RE = re.compile(r"^[a-h][1-8]$")
_PRAISE_WORD_RE = re.compile(r"\b(best|excellent|great|strong)\b", re.IGNORECASE)
_MISTAKE_FRAME_RE = re.compile(
    r"\b("
    r"mistake|blunder|inaccuracy|error|erroneous|flaw|costly|inferior|bad|poor|"
    r"weakens?|hangs?|hung|drops?|loses?|lost|allows?|overlooks?|misses?|missed|"
    r"fails?|punish(?:ed|es|ing)?|refut(?:ed|es|ing|ation)|instead|better\s+was|"
    r"should\s+have"
    r")\b",
    re.IGNORECASE,
)
_NEGATED_PRAISE_RE = re.compile(
    r"\b(?:not|never|hardly|far\s+from|neither|nor|without)\s+(?:the\s+|an?\s+)?"
    r"(?:best|excellent|great|strong)\b|\b(?:isn't|wasn't|aren't|weren't)\s+"
    r"(?:the\s+|an?\s+)?(?:best|excellent|great|strong)\b",
    re.IGNORECASE,
)
_PLAYED_PRAISE_RE = re.compile(
    r"\b(?:your|this|that|the\s+played|played)\s+(?:move|choice|play|decision|idea)\s+"
    r"(?:is|was)\s+(?:the\s+|an?\s+)?(best|excellent|great|strong)\b|"
    r"\byou\s+(?:already\s+)?played\s+(?:the\s+|an?\s+)?(best|excellent|great|strong)\b",
    re.IGNORECASE,
)
_ALT_BEST_RE = re.compile(
    r"(?:\b(?:instead|rather|engine|computer|stockfish|human|alternative|better|"
    r"opponent'?s|white'?s|black'?s)\b.*\b|"
    r"\bthe\s+)best\s+(?:move|plan|option|choice|continuation|reply|response|defense|way|line|try)\b|"
    r"(?:[KQRBN]?[a-h]?[1-8]?x?[a-h][1-8](?:=[QRBN])?[+#]?|O-O-O|O-O)\s+"
    r"(?:is|was|would\s+(?:be|have\s+been))\s+(?:the\s+)?best\b",
    re.IGNORECASE,
)
_OPPONENT_STRONG_RE = re.compile(
    r"\bstrong\s+(?:reply|response|refutation|counter|attack|threat|initiative|"
    r"pressure|compensation|follow-?up|continuation)\b",
    re.IGNORECASE,
)
_IDIOMATIC_GREAT_RE = re.compile(
    r"\ba\s+great\s+deal\b|\bgreat\s+(?:threat|pressure|attack|initiative)\b",
    re.IGNORECASE,
)


def _side_to_move_name(board: chess.Board) -> str:
    return "white" if board.turn == chess.WHITE else "black"


def _sentence_has_unframed_played_praise(sentence: str) -> str | None:
    """Return the offending praise word if a sentence praises the played move without mistake framing."""
    stripped = sentence.strip()
    if not stripped:
        return None

    direct_match = _PLAYED_PRAISE_RE.search(stripped)
    if direct_match and not _NEGATED_PRAISE_RE.search(stripped):
        # Allow idiomatic contrast such as "looks strong at first, but loses a piece."
        has_contrast_mistake = bool(
            re.search(r"\b(?:looks?|appears?|seems?)\b", stripped, re.IGNORECASE)
            and _MISTAKE_FRAME_RE.search(stripped)
        )
        if not has_contrast_mistake:
            word = direct_match.group(1) or direct_match.group(2) or "praise"
            return word.lower()

    if _MISTAKE_FRAME_RE.search(stripped) or _NEGATED_PRAISE_RE.search(stripped):
        return None

    for match in _PRAISE_WORD_RE.finditer(stripped):
        word = match.group(1).lower()
        if word == "best" and _ALT_BEST_RE.search(stripped) and not re.search(
            r"\b(?:you\s+played|your\s+move|this\s+move|played\s+move)\b",
            stripped,
            re.IGNORECASE,
        ):
            continue
        if word == "strong" and _OPPONENT_STRONG_RE.search(stripped) and not re.search(
            r"\b(?:you\s+played|your\s+move|this\s+move|played\s+move)\b",
            stripped,
            re.IGNORECASE,
        ):
            continue
        if word == "great" and _IDIOMATIC_GREAT_RE.search(stripped) and not re.search(
            r"\b(?:you\s+played|your\s+move|this\s+move|played\s+move)\b",
            stripped,
            re.IGNORECASE,
        ):
            continue
        return word

    return None


def _check_polarity(text: str, field_name: str) -> str | None:
    sentences = re.split(r"[.!?;]+", text)
    for sentence in sentences:
        offending = _sentence_has_unframed_played_praise(sentence)
        if offending is not None:
            return (
                f"Polarity check failed in {field_name}: praises the played move as "
                f"{offending!r} despite win_pct_drop >= 10.0 without framing it as a mistake."
            )
    return None


def replays_line(line: CandidateLine, board: chess.Board, state: Literal["before", "after"]) -> bool:
    """Require the same legal root and canonical SAN in the line, prose and arrow."""
    if line.start_board != state or not line.pv_san or line.first_move_san != line.pv_san[0]:
        return False
    replay = board.copy(stack=False)
    for index, san in enumerate(line.pv_san):
        try:
            move = replay.parse_san(san)
        except ValueError:
            return False
        if not move or replay.san(move) != san or (index == 0 and move.uci() != line.first_move_uci):
            return False
        replay.push(move)
    return True


def recurring_focus(dossier: PositionDossier) -> str | None:
    if dossier.recurring_leaks and isinstance(dossier.recurring_leaks[0], LocalLeakDescription):
        return f"Recurring focus: {dossier.recurring_leaks[0]}."
    return None


def _check_selection(
    card: CoachingLLMOutput | CoachingExplanation, dossier: PositionDossier,
    before: chess.Board, after: chess.Board,
    *, require_complete_evidence: bool, ordinary_move: bool,
) -> list[str]:
    if isinstance(card, CoachingExplanation):
        expected = recurring_focus(dossier)
        suffix = f" {expected}" if expected else ""
        plan = card.better_plan.removesuffix(suffix)
        if not card.better_plan.endswith(suffix) or "recurring focus" in plan.casefold():
            return ["Recurring focus does not match local analytics"]
    elif "recurring focus" in card.better_plan.casefold():
        return ["Provider cannot supply recurring focus"]
    if ordinary_move and isinstance(card, CoachingLLMOutput) and any(
        (card.intent_read, card.concrete_punishment, card.better_plan, card.checklist_question),
    ):
        return ["Ordinary-move selectors cannot supply factual prose"]
    try:
        played = before.parse_uci(dossier.played_uci)
        best = before.parse_uci(dossier.best_uci)
    except ValueError:
        return ["Illegal dossier root move"]
    replay = before.copy(stack=False)
    replay.push(played)
    if (not before.is_valid() or not after.is_valid() or not played or not best
            or before.turn != (dossier.mover == "white") or replay.fen() != after.fen()
            or before.san(played) != dossier.played_san or before.san(best) != dossier.best_san):
        return ["Inconsistent dossier board transition or move notation"]

    if ordinary_move and (dossier.maia_best_move_uci is not None or dossier.maia_best_move_san is not None):
        try:
            maia = before.parse_uci(dossier.maia_best_move_uci or "")
        except ValueError:
            return ["Illegal Maia candidate"]
        if not maia or before.san(maia) != dossier.maia_best_move_san:
            return ["Maia candidate SAN does not match replay"]
    is_template = isinstance(card, CoachingExplanation) and card.explanation_outcome == "template_fallback"
    strict_evidence = ordinary_move or require_complete_evidence or not is_template
    lines: dict[Literal["before", "after"], list[CandidateLine]] = {"before": [], "after": []}
    for state, board, candidates in (
        ("before", before, dossier.candidate_lines), ("after", after, dossier.refutation_lines),
    ):
        if sorted(line.rank for line in candidates) != list(range(1, len(candidates) + 1)):
            return ["Ambiguous engine ranks"]
        for line in candidates:
            if not replays_line(line, board, state):
                if strict_evidence:
                    return ["Engine evidence failed independent replay"]
                continue
            if state == "before" and line.rank == 1 and line.first_move_uci != best.uci():
                if strict_evidence:
                    return ["Engine recommendation does not match the dossier"]
                continue
            lines[state].append(line)

    if not card.cited_variations and not is_template:
        return ["Provider selected no verified line"]
    best_line = next((line for line in lines["before"] if line.rank == 1), None)
    if ordinary_move:
        if best_line is None:
            return ["Ordinary move requires a rank-one candidate"]
        if isinstance(card, CoachingExplanation):
            facts = ordinary_move_facts(dossier, before, after, played)
            fields = ("intent_read", "concrete_punishment", "better_plan", "checklist_question")
            if any(getattr(card, field) != getattr(facts, field) for field in fields):
                return ["Ordinary-move feedback must match the replayed evidence"]
    allowed_arrows = set()
    selected_roots = set()
    for citation in card.cited_variations:
        state, moves = citation.board_state, citation.moves_san
        if ((citation.purpose == "punishment" and state != "after")
                or (citation.purpose == "better_plan" and state != "before")):
            return ["Variation purpose does not match its board"]
        matches = [line for line in lines[state] if moves and line.pv_san[:len(moves)] == moves]
        if len(matches) != 1:
            return ["Expected one exact engine line prefix on the cited board"]
        line = matches[0]
        if ordinary_move and (
            citation.purpose != "other"
            or (state == "after" and line.rank != 1)
            or (state == "before" and best_line is not None and line.first_move_uci != played.uci()
                and best_line.win_pct - line.win_pct > HUMAN_BEST_WIN_PCT_TOLERANCE)
        ):
            return ["Unsupported ordinary-move claim or teaching line"]
        root = (state, line.first_move_uci)
        if root in selected_roots:
            return ["Repeated variation root"]
        selected_roots.add(root)
        if citation.purpose != "other" and line.rank != 1 and not (
            state == "before" and best_line is not None
            and best_line.win_pct - line.win_pct <= HUMAN_BEST_WIN_PCT_TOLERANCE
            and line.first_move_uci == dossier.human_best_move_uci
            and line.first_move_san == dossier.human_best_move_san
        ):
            return ["Unsupported recommendation or reply"]
        uci = line.first_move_uci
        allowed_arrows.add((state, uci[:2], uci[2:4], citation.purpose))
    for arrow in card.arrows:
        purpose = {"green": "better_plan", "red": "punishment", "blue": "other"}[arrow.color]
        if (arrow.board_state, arrow.from_sq, arrow.to_sq, purpose) not in allowed_arrows:
            return ["Arrow does not match a cited engine move"]
    return []


def verify_coaching_explanation(
    explanation: CoachingExplanation | CoachingLLMOutput,
    fen_before: str,
    fen_after: str,
    win_pct_drop: float,
    *,
    dossier: PositionDossier | None = None,
    require_complete_evidence: bool = False,
    ordinary_move: bool = False,
) -> VerificationResult:
    """Run all 5 Tier 3 deterministic board verification checks before display."""
    errors: list[str] = []

    try:
        board_before = chess.Board(fen_before)
    except ValueError as exc:
        return VerificationResult(passed=False, errors=[f"Invalid fen_before: {exc}"])

    try:
        board_after = chess.Board(fen_after)
    except ValueError as exc:
        return VerificationResult(passed=False, errors=[f"Invalid fen_after: {exc}"])

    if dossier is not None:
        if (fen_before, fen_after, win_pct_drop) != (
            dossier.fen_before, dossier.fen_after, dossier.win_pct_drop,
        ):
            return VerificationResult(passed=False, errors=["Mismatched dossier context"])
        errors.extend(_check_selection(
            explanation, dossier, board_before, board_after,
            require_complete_evidence=require_complete_evidence, ordinary_move=ordinary_move,
        ))

    # Check 1 (Occupancy): Verify every ReferencedPiece against board_before or board_after.
    for idx, ref in enumerate(explanation.referenced_pieces):
        if not _SQUARE_RE.match(ref.square):
            errors.append(
                f"Check 1 (Occupancy) referenced_pieces[{idx}]: invalid square {ref.square!r}; "
                "expected lowercase a1-h8."
            )
            continue
        target_board = board_before if ref.board_state == "before" else board_after
        sq = chess.parse_square(ref.square)
        actual = target_board.piece_at(sq)
        if actual is None:
            errors.append(
                f"Check 1 (Occupancy) referenced_pieces[{idx}]: square {ref.square} is empty "
                f"on board_{ref.board_state}, expected {ref.color} {ref.piece}."
            )
            continue
        actual_color = "white" if actual.color == chess.WHITE else "black"
        actual_piece = actual.symbol().upper()
        if actual_color != ref.color or actual_piece != ref.piece:
            errors.append(
                f"Check 1 (Occupancy) referenced_pieces[{idx}]: square {ref.square} on "
                f"board_{ref.board_state} contains {actual_color} {actual_piece}, "
                f"not {ref.color} {ref.piece}."
            )

    # Check 2 (Legal Replay) & Check 3 (Tactical Claims):
    # Replay every CitedVariation step-by-step on board_before.copy() or board_after.copy().
    for v_idx, variation in enumerate(explanation.cited_variations):
        if not variation.moves_san:
            errors.append(
                f"Check 2 (Legal Replay) cited_variations[{v_idx}]: moves_san cannot be empty."
            )
            continue

        sim = (board_before if variation.board_state == "before" else board_after).copy(
            stack=False
        )
        for m_idx, raw_san in enumerate(variation.moves_san):
            san = raw_san.strip()
            if not san:
                errors.append(
                    f"Check 2 (Legal Replay) cited_variations[{v_idx}].moves_san[{m_idx}]: "
                    "empty SAN token."
                )
                break

            try:
                move = sim.parse_san(san)
            except (
                chess.IllegalMoveError,
                chess.AmbiguousMoveError,
                chess.InvalidMoveError,
                ValueError,
            ) as exc:
                errors.append(
                    f"Check 2 (Legal Replay) cited_variations[{v_idx}].moves_san[{m_idx}] "
                    f"({san!r}) failed on board_{variation.board_state} "
                    f"({_side_to_move_name(sim)} to move, ply {m_idx + 1}): {exc}."
                )
                break

            if not move or sim.san(move) != raw_san:
                errors.append(f"Check 2 (Legal Replay) noncanonical SAN on board_{variation.board_state}")
                if not move:
                    break

            # Check 3a: Capture symbol 'x'
            if "x" in san and not sim.is_capture(move):
                errors.append(
                    f"Check 3 (Tactical Claims) cited_variations[{v_idx}].moves_san[{m_idx}] "
                    f"({san!r}): claims capture ('x') on board_{variation.board_state} "
                    f"ply {m_idx + 1}, but {sim.san(move)} is not a capture."
                )

            sim.push(move)

            # Check 3b: Checkmate symbol '#' and Check symbol '+'
            if "#" in san and not sim.is_checkmate():
                errors.append(
                    f"Check 3 (Tactical Claims) cited_variations[{v_idx}].moves_san[{m_idx}] "
                    f"({san!r}): claims checkmate ('#') on board_{variation.board_state} "
                    f"ply {m_idx + 1}, but the resulting position is not checkmate."
                )
            if "+" in san and not sim.is_check():
                errors.append(
                    f"Check 3 (Tactical Claims) cited_variations[{v_idx}].moves_san[{m_idx}] "
                    f"({san!r}): claims check ('+') on board_{variation.board_state} "
                    f"ply {m_idx + 1}, but the resulting position is not in check."
                )

    # Check 4 (Arrow Validity): Valid chess squares (a1-h8) and from_sq != to_sq.
    for a_idx, arrow in enumerate(explanation.arrows):
        from_valid = bool(_SQUARE_RE.match(arrow.from_sq))
        to_valid = bool(_SQUARE_RE.match(arrow.to_sq))
        if not from_valid:
            errors.append(
                f"Check 4 (Arrow Validity) arrows[{a_idx}]: invalid from_sq {arrow.from_sq!r}; "
                "expected lowercase a1-h8."
            )
        if not to_valid:
            errors.append(
                f"Check 4 (Arrow Validity) arrows[{a_idx}]: invalid to_sq {arrow.to_sq!r}; "
                "expected lowercase a1-h8."
            )
        if from_valid and to_valid and arrow.from_sq == arrow.to_sq:
            errors.append(
                f"Check 4 (Arrow Validity) arrows[{a_idx}]: from_sq and to_sq cannot be "
                f"identical ({arrow.from_sq!r})."
            )

    # Check 5 (Polarity): When win_pct_drop >= 10.0, reject praise of played move without mistake framing.
    if win_pct_drop >= 10.0:
        for field_name, text in (
            ("concrete_punishment", explanation.concrete_punishment),
            ("better_plan", explanation.better_plan),
        ):
            polarity_error = _check_polarity(text, field_name)
            if polarity_error is not None:
                errors.append(f"Check 5 (Polarity) {polarity_error}")

    return VerificationResult(passed=not errors, errors=errors)
