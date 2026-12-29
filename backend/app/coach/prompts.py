"""Elo-calibrated coaching prompts, Maia-3 practical-move priority, and deterministic fallback templates."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Literal

import chess

from backend.app.coach.ordinary_move import ordinary_move_facts
from backend.app.coach.verifier import recurring_focus, replays_line, verify_coaching_explanation
from backend.app.schemas import (
    BoardArrow,
    CitedVariation,
    CoachingExplanation,
    PositionDossier,
    ReferencedPiece,
)

EloBand = Literal["<1000", "1000-1400", "1400-1800", "1800-2200", "2200+"]

ELO_BANDS: tuple[EloBand, ...] = (
    "<1000",
    "1000-1400",
    "1400-1800",
    "1800-2200",
    "2200+",
)

_ELO_INSTRUCTIONS: dict[EloBand, str] = {
    "<1000": (
        "Target rating band: Under 1000 Elo (Beginner / Novice). "
        "Use simple, encouraging, jargon-free English. Focus on one-move safety checks, "
        "undefended pieces, basic captures, checks, and immediate checkmate threats. "
        "Avoid advanced positional terminology unless you briefly explain it in plain words."
    ),
    "1000-1400": (
        "Target rating band: 1000-1400 Elo (Developing Club Player). "
        "Explain tactical motifs (forks, pins, skewers, hanging pieces) clearly step-by-step "
        "and connect moves to core principles like piece activity, king safety, and center control."
    ),
    "1400-1800": (
        "Target rating band: 1400-1800 Elo (Intermediate Tournament Player). "
        "Balance concrete tactical refutations with practical positional trade-offs "
        "(pawn structure, open files, outposts, development tempo, and defender overload)."
    ),
    "1800-2200": (
        "Target rating band: 1800-2200 Elo (Advanced / Expert). "
        "Be concise, precise, and analytical. Highlight subtle move-order nuances, "
        "prophylaxis, long-term structural concessions, and exact forcing sequences."
    ),
    "2200+": (
        "Target rating band: 2200+ Elo (Master Level). "
        "Deliver crisp, master-level commentary focusing on concrete calculation, "
        "dynamic compensation, prophylaxis, and structural imbalances without basic reminders."
    ),
}

def get_elo_band(user_elo: int | None) -> EloBand:
    """Map an integer Elo rating to one of the five calibrated coaching bands."""
    if user_elo is None:
        return "1000-1400"
    if user_elo < 1000:
        return "<1000"
    if user_elo < 1400:
        return "1000-1400"
    if user_elo < 1800:
        return "1400-1800"
    if user_elo < 2200:
        return "1800-2200"
    return "2200+"


_UNNATURAL_ENGINE_PROB_THRESHOLD = 0.10


def should_prioritize_human_move(dossier: PositionDossier) -> bool:
    """Return True when SF #1 is unnatural (<10% human probability) and a human move exists."""
    return (
        dossier.best_move_human_prob is not None
        and dossier.best_move_human_prob < _UNNATURAL_ENGINE_PROB_THRESHOLD
        and dossier.human_best_move_san is not None
        and dossier.human_best_move_san != dossier.best_san
    )


def build_system_prompt(
    user_elo: int | None = None,
    recurring_leaks: Sequence[str] = (),
    *,
    ordinary_move: bool = False,
) -> str:
    """Construct the Elo-calibrated, strictly grounded 4-part coaching system prompt."""
    band = get_elo_band(user_elo)
    elo_guidance = _ELO_INSTRUCTIONS[band]

    leak_block = ""
    cleaned_leaks = [leak.strip() for leak in recurring_leaks if leak and leak.strip()][:3]
    if cleaned_leaks:
        joined = "\n".join(f"- {leak}" for leak in cleaned_leaks)
        leak_block = (
            "\n\nPLAYER RECURRING PATTERNS (connect to these if directly relevant):\n"
            f"{joined}"
        )

    if ordinary_move:
        task_guidance = (
            "Teach this move using the main reply after it and strong candidate lines before it. "
            "Cite only the rank-one reply. Before the move, select the played line, the top candidate, or "
            "candidates within 4 percentage points of the top candidate. Do not imply punishment or an "
            "improvement.\n"
        )
        tagging_rules = (
            '- Every CitedVariation.purpose must be "other".\n'
            '- Every BoardArrow must have color="blue" and the board_state of the cited line it highlights.\n'
        )
    else:
        task_guidance = ""
        tagging_rules = (
            '  * Use board_state="before" for better_plan and pre-move piece locations.\n'
            '  * Use board_state="after" for concrete_punishment and post-move piece locations.\n'
            '  * color="red" (board_state="after") for opponent threat / punishment.\n'
            '  * color="green" (board_state="before") for recommended best move.\n'
            '  * color="blue" for a supporting positional plan or key piece function.\n'
            "- Select rank one for recommendations and replies. For a documented practical alternative "
            "within 4.0 Win% when the top move has <10% human probability, select human_best_move_san FIRST."
        )
    return (
        f"{task_guidance}"
        "Select teaching lines and board highlights from the supplied evidence. "
        "Do not infer intent or write analysis. The application renders the card locally.\n"
        f"{elo_guidance}\n\n"
        "Use empty strings for intent_read, concrete_punishment, better_plan and checklist_question. "
        "Select at least one cited variation. Only highlight the first move of a cited line.\n"
        "STRICT GROUNDING RULES (NEVER VIOLATE):\n"
        "- Cite ONLY moves, squares, pieces, and chess factors explicitly present in the provided "
        "PositionDossier.\n"
        "- NEVER invent side lines, extra moves, or pieces not shown in the dossier.\n"
        "- Tag every CitedVariation and ReferencedPiece with the exact board_state: "
        '"before" for candidate_lines, "after" for refutation_lines.\n'
        "- Every CitedVariation.moves_san must be an exact legal SAN prefix taken from the "
        "dossier's candidate_lines (for board_state='before') or refutation_lines (for board_state='after'), "
        "preserving exact '+', 'x', and '#' symbols.\n"
        "- Every ReferencedPiece must match the exact square, piece letter (P/N/B/R/Q/K), and color "
        "in board_before_inventory (if board_state='before') or board_after_inventory (if board_state='after').\n"
        "- Every BoardArrow must use lowercase algebraic squares a1-h8 with from_sq != to_sq.\n"
        f"{tagging_rules}"
        f"{leak_block}"
    )


def _what_if_focus(question: str | None) -> str:
    """Select a fixed coaching instruction locally without copying any input text."""
    words = set(re.findall(r"[a-z]+", (question or "").lower()))
    if words.intersection({"defend", "defense", "defence", "protect", "prevent"}):
        return "Focus on defensive resources against the verified threats."
    if words.intersection({"alternative", "instead", "better", "compare"}):
        return "Compare the proposed move with the verified alternative."
    if words.intersection({"threat", "attack", "tactic", "punish", "refutation"}):
        return "Focus on the opponent's verified tactical replies."
    return "Explain why the proposed move works or fails."


def format_dossier_prompt(
    dossier: PositionDossier,
    retry_errors: Sequence[str] | None = None,
    *,
    user_question: str | None = None,
    chat_history: Sequence[dict[str, str]] | None = None,
    what_if: bool = False,
) -> str:
    """Build the provider prompt, keeping What If conversation text local."""
    what_if = what_if or user_question is not None or chat_history is not None
    payload = {
        "ply": dossier.ply,
        "mover": dossier.mover,
        "played_san": dossier.played_san,
        "played_uci": dossier.played_uci,
        "best_san": dossier.best_san,
        "best_uci": dossier.best_uci,
        "label": dossier.label,
        "win_pct_before": dossier.win_pct_before,
        "win_pct_after": dossier.win_pct_after,
        "win_pct_drop": dossier.win_pct_drop,
        "game_phase": dossier.game_phase,
        "opening_eco": None if what_if else dossier.opening_eco,
        "opening_name": None if what_if else dossier.opening_name,
        "clock_seconds": dossier.clock_seconds,
        "clock_bucket": dossier.clock_bucket,
        "user_elo": dossier.user_elo,
        "board_before_summary": dossier.board_before_summary,
        "board_after_summary": dossier.board_after_summary,
        "board_before_inventory": dossier.board_before_inventory,
        "board_after_inventory": dossier.board_after_inventory,
        "top_concepts": dossier.top_concepts,
        "tactical_motifs": [m.model_dump() for m in dossier.tactical_motifs],
        "contested_squares": [c.model_dump() for c in dossier.contested_squares],
        "positional_factors": [p.model_dump() for p in dossier.positional_factors],
        "negative_spatial_facts": dossier.negative_spatial_facts,
        "candidate_lines_start_board_before": [c.model_dump() for c in dossier.candidate_lines],
        "refutation_lines_start_board_after": [r.model_dump() for r in dossier.refutation_lines],
        "maia_best_move_san": dossier.maia_best_move_san,
        "human_best_move_san": dossier.human_best_move_san,
        "human_best_move_prob": dossier.human_best_move_prob,
        "best_move_human_prob": dossier.best_move_human_prob,
        "practical_trap_score": dossier.practical_trap_score,
        "recurring_leaks": [] if what_if else dossier.recurring_leaks,
    }

    prompt = (
        "Select variations and highlights below using ONLY the verified facts in this PositionDossier.\n"
        "Return JSON matching the response schema.\n\n"
        f"VERIFIED_POSITION_DOSSIER:\n{json.dumps(payload, indent=2)}"
    )

    if should_prioritize_human_move(dossier):
        best_pct = (dossier.best_move_human_prob or 0.0) * 100.0
        human_prob_clause = (
            f" ({dossier.human_best_move_prob * 100.0:.0f}% human frequency)"
            if dossier.human_best_move_prob is not None
            else ""
        )
        prompt += (
            "\n\nHUMAN-PLAYABLE MOVE PRIORITY (MAIA-3 CALIBRATION):\n"
            f"Stockfish's #1 move {dossier.best_san} is an unnatural computer line "
            f"(only {best_pct:.1f}% human probability at this Elo), while "
            f"{dossier.human_best_move_san}{human_prob_clause} is within 4.0 Win% of Stockfish #1.\n"
            f"In cited_variations, select {dossier.human_best_move_san} FIRST as the practical human move, "
            f"and cite {dossier.best_san} as the engine line."
        )

    if what_if:
        prompt += f"\n\nWHAT_IF_FOCUS:\n{_what_if_focus(user_question)}"
        # Verification errors may contain quoted model output or a board FEN.
        if retry_errors:
            retry_errors = ("Recheck the JSON schema, board states, legal moves and tactical claims.",)

    if retry_errors:
        formatted_errors = "\n".join(f"- {err}" for err in retry_errors)
        prompt += (
            "\n\nPREVIOUS ATTEMPT FAILED DETERMINISTIC BOARD VERIFICATION.\n"
            "Fix EVERY error listed below without inventing moves or squares:\n"
            f"{formatted_errors}"
        )

    return prompt


def _opponent_name(mover: Literal["white", "black"]) -> str:
    return "Black" if mover == "white" else "White"


def _add_verified_piece(
    refs: list[ReferencedPiece],
    seen: set[tuple[str, str]],
    board: chess.Board,
    board_state: Literal["before", "after"],
    sq_name: str,
) -> None:
    if (board_state, sq_name) in seen:
        return
    try:
        sq = chess.parse_square(sq_name)
    except ValueError:
        return
    piece = board.piece_at(sq)
    if piece is None:
        return
    symbol = piece.symbol().upper()
    if symbol not in ("P", "N", "B", "R", "Q", "K"):
        return
    color: Literal["white", "black"] = "white" if piece.color == chess.WHITE else "black"
    seen.add((board_state, sq_name))
    refs.append(
        ReferencedPiece(
            board_state=board_state,
            square=sq_name,
            piece=symbol,  # type: ignore[arg-type]
            color=color,
        )
    )


def _build_checklist_question(dossier: PositionDossier) -> str:
    top = dossier.top_concepts[0] if dossier.top_concepts else ""
    if top in ("missed_mate", "forced_mate", "back_rank_mate", "smothered_mate"):
        return "Before locking in a move, did I scan every forcing check and king escape square?"
    if top in ("hanging_piece", "immediate_material_loss"):
        return "Before releasing the piece, are all of my pieces and pawns adequately defended?"
    if top in ("fork", "missed_fork", "pin", "missed_pin", "skewer", "missed_skewer", "discovered_attack", "double_check"):
        return "What are my opponent's forcing checks, captures, and tactical alignments after this move?"
    if top == "king_safety":
        return "Does this move open lines toward my king or leave the king short of defenders?"
    if top in ("pawn_structure", "knight_outposts"):
        return "Does this pawn or piece move leave behind permanent weak squares or outposts?"
    return "Before moving, what is my opponent's sharpest forcing reply against my new position?"


class TemplateExplanationProvider:
    """Deterministic, zero-cost coaching fallback built directly from a verified PositionDossier."""

    def __init__(self, *, ordinary_move: bool = False) -> None:
        self.ordinary_move = ordinary_move

    def explain(
        self,
        dossier: PositionDossier,
        *,
        explanation_reason: str = "template_fallback",
        explanation_model: str = "deterministic-template",
        require_complete_evidence: bool = False,
    ) -> CoachingExplanation:
        """Convert any PositionDossier into a 100% factual, verifier-compliant CoachingExplanation."""
        board_before = chess.Board(dossier.fen_before)
        board_after = chess.Board(dossier.fen_after)
        opponent = _opponent_name(dossier.mover)

        played = board_before.parse_uci(dossier.played_uci)
        replay = board_before.copy(stack=False)
        replay.push(played)
        if (not played or replay != board_after or board_before.san(played) != dossier.played_san
                or board_before.turn != (dossier.mover == "white")):
            raise ValueError("Played move does not match the dossier boards")

        if self.ordinary_move:
            return _ordinary_move_card(
                dossier, board_before, board_after, played,
                explanation_reason=explanation_reason, explanation_model=explanation_model,
            )

        # The classifier already considers expected points, practical loss and special awards.
        error = dossier.label in {"inaccuracy", "mistake", "blunder"}
        intent_read = f"You played {dossier.played_san}. What was your plan?"
        punishment_parts: list[str] = []
        if error:
            article = "an" if dossier.label == "inaccuracy" else "a"
            punishment_parts.append(f"The analysis rates {dossier.played_san} as {article} {dossier.label}.")
        else:
            intent_read = f"The analysis rates your move {dossier.played_san} as {dossier.label}. What was your plan?"
        punishment_parts.append(f"The estimated Win% drop was {dossier.win_pct_drop:.1f} percentage points.")

        ref_line = next(
            (line for line in dossier.refutation_lines
             if line.rank == 1 and replays_line(line, board_after, "after")), None
        )
        cited_variations: list[CitedVariation] = []
        if ref_line:
            punishment_parts.append(f"{opponent} can reply with {' '.join(ref_line.pv_san[:4])}.")
            cited_variations.append(CitedVariation(
                board_state="after", moves_san=ref_line.pv_san, purpose="punishment" if error else "other"
            ))
        elif (error or dossier.refutation_lines) and not board_after.is_game_over():
            punishment_parts.append("There is no verified reply line for this position.")

        hanging = [t for t in dossier.contested_squares if t.is_hanging]
        concrete_punishment = " ".join(punishment_parts)

        candidates = [line for line in dossier.candidate_lines if replays_line(line, board_before, "before")]
        best_line = next(
            (line for line in candidates if line.rank == 1 and line.first_move_uci == dossier.best_uci
             and line.first_move_san == dossier.best_san), None
        )
        human_line = next(
            (line for line in candidates if best_line is not None
             and line.first_move_san == dossier.human_best_move_san
             and line.first_move_uci != dossier.best_uci
             and dossier.human_best_move_uci in (None, line.first_move_uci)), None
        )
        prefer_human = human_line is not None and should_prioritize_human_move(dossier)
        ordered = (human_line, best_line) if prefer_human else (best_line, human_line)
        better_parts: list[str] = []
        recommendation = None
        for line in ordered:
            if line is None:
                continue
            role = "engine line" if line is best_line else "practical alternative"
            better_parts.append(f"Study the {role} beginning with {' '.join(line.pv_san[:4])}.")
            cited_variations.append(CitedVariation(
                board_state="before", moves_san=line.pv_san,
                purpose="better_plan" if recommendation is None else "other",
            ))
            if recommendation is None:
                recommendation = line
        if not better_parts:
            better_parts.append("No candidate line could be verified. Compare the legal checks and captures.")

        focus = recurring_focus(dossier)
        if focus:
            better_parts.append(focus)
        better_plan = " ".join(better_parts)
        checklist_question = _build_checklist_question(dossier)

        # Referenced pieces verified directly against board_before / board_after
        referenced_pieces: list[ReferencedPiece] = []
        seen_pieces: set[tuple[str, str]] = set()
        _add_verified_piece(
            referenced_pieces, seen_pieces, board_after, "after", dossier.played_uci[2:4]
        )
        if recommendation:
            _add_verified_piece(
                referenced_pieces, seen_pieces, board_before, "before", recommendation.first_move_uci[:2]
            )
        for contested in hanging[:2]:
            _add_verified_piece(
                referenced_pieces, seen_pieces, board_after, "after", contested.square
            )

        arrows: list[BoardArrow] = []
        if recommendation:
            uci = recommendation.first_move_uci
            arrows.append(BoardArrow(from_sq=uci[:2], to_sq=uci[2:4], color="green", board_state="before"))
        if error and ref_line:
            uci = ref_line.first_move_uci
            arrows.append(BoardArrow(from_sq=uci[:2], to_sq=uci[2:4], color="red", board_state="after"))

        card = CoachingExplanation(
            intent_read=intent_read,
            concrete_punishment=concrete_punishment,
            better_plan=better_plan,
            checklist_question=checklist_question,
            cited_variations=cited_variations,
            referenced_pieces=referenced_pieces,
            arrows=arrows,
            explanation_outcome="template_fallback",
            explanation_reason=explanation_reason,
            explanation_model=explanation_model,
        )
        verification = verify_coaching_explanation(
            card, dossier.fen_before, dossier.fen_after, dossier.win_pct_drop, dossier=dossier,
            require_complete_evidence=require_complete_evidence,
        )
        if not verification.passed:
            raise ValueError("Cannot publish an inconsistent coaching dossier")
        return card


def _ordinary_move_card(
    dossier: PositionDossier, before: chess.Board, after: chess.Board, played: chess.Move,
    *, explanation_reason: str, explanation_model: str,
) -> CoachingExplanation:
    facts = ordinary_move_facts(dossier, before, after, played)
    card = CoachingExplanation(
        intent_read=facts.intent_read,
        concrete_punishment=facts.concrete_punishment,
        better_plan=facts.better_plan,
        checklist_question=facts.checklist_question,
        cited_variations=[
            CitedVariation(board_state=line.start_board, moves_san=line.pv_san, purpose="other")
            for line in facts.lines
        ],
        referenced_pieces=[],
        arrows=[],
        explanation_outcome="template_fallback",
        explanation_reason=explanation_reason,
        explanation_model=explanation_model,
    )
    if not verify_coaching_explanation(
        card, dossier.fen_before, dossier.fen_after, dossier.win_pct_drop,
        dossier=dossier, ordinary_move=True,
    ).passed:
        raise ValueError("Cannot publish inconsistent ordinary-move evidence")
    return card


def build_representative_explain_prompt(user_elo: int = 1500) -> str:
    """Build a representative system + user prompt from active templates for pre-call token sizing."""
    sample_dossier = PositionDossier(
        ply=24,
        mover="white",
        fen_before="r1bq1rk1/pp2bppp/2n1pn2/2pp4/2PP4/2N1PN2/PP2BPPP/R1BQ1RK1 w - - 0 9",
        fen_after="r1bq1rk1/pp2bppp/2n1pn2/2pP4/3P4/2N1PN2/PP2BPPP/R1BQ1RK1 b - - 0 9",
        played_uci="c4d5",
        played_san="cxd5",
        best_uci="d4c5",
        best_san="dxc5",
        label="mistake",
        win_pct_before=54.2,
        win_pct_after=41.8,
        win_pct_drop=12.4,
        game_phase="middlegame",
        opening_eco="D37",
        opening_name="Queen's Gambit Declined",
        clock_seconds=215.0,
        clock_bucket="normal",
        user_elo=user_elo,
        board_before_summary="White pawns on c4, d4, e3; Black knights on c6, f6.",
        board_after_summary="White pawn captures on d5; Black knight on c6 gains e5.",
        top_concepts=["hanging_piece", "king_safety"],
    )
    sys_prompt = build_system_prompt(user_elo=user_elo)
    user_prompt = format_dossier_prompt(sample_dossier)
    return f"{sys_prompt}\n\n{user_prompt}"
