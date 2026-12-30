"""Restyle an already-verified explanation in a coach's voice.

This runs strictly after Analysis. Core coaching never imports this module and never
sees a personality prompt. The translator cannot change the stored explanation.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from typing import Any

from backend.app.coach.byok_client import ByokContext, call_model
from backend.app.schemas import CoachingExplanation, CoachRegistryEntry

TRANSLATOR_REPLY_TOKENS = 700

TRANSLATOR_RULES = (
    "Rewrite the chess coaching notes you are given in the voice of the character below. "
    "Change only tone and wording. Keep every move and square exactly as written, add no new "
    "move, square, number or chess claim, and keep the closing question. Answer with plain text."
)

# Piece moves, captures, castling and promotions cannot be mistaken for a square name.
PIECE_MOVE = (
    r"(?:O-O-O|O-O|0-0-0|0-0|[KQRBN][a-h]?[1-8]?x?[a-h][1-8]|[a-h]x[a-h][1-8](?:=[QRBN])?"
    r"|[a-h][18]=[QRBN])"
)
_PIECE_MOVE = re.compile(rf"(?<![A-Za-z0-9]){PIECE_MOVE}(?![A-Za-z0-9])")
_MOVE_OR_SQUARE = re.compile(rf"(?<![A-Za-z0-9])(?:{PIECE_MOVE}|[a-h][1-8])(?![A-Za-z0-9])")
_NUMBER = re.compile(r"(?<![A-Za-z0-9.])\d+(?:\.\d+)?(?![A-Za-z0-9])")
_MATE = re.compile(r"\b(?:check)?mat(?:e|ed|es|ing)\b", re.IGNORECASE)


def piece_moves(text: str) -> set[str]:
    return {token.replace("0", "O") for token in _PIECE_MOVE.findall(text)}


def move_tokens(text: str) -> set[str]:
    return {token.replace("0", "O") for token in _MOVE_OR_SQUARE.findall(text)}


def _source_text(explanation: CoachingExplanation) -> str:
    return "\n".join((
        explanation.intent_read, explanation.concrete_punishment,
        explanation.better_plan, explanation.checklist_question,
    ))


def preserves_facts(explanation: CoachingExplanation, styled: str) -> bool:
    """Reject invented moves, squares, numbers or mate claims, and dropped cited moves."""
    text = _source_text(explanation)
    cited = " ".join(move for line in explanation.cited_variations for move in line.moves_san)
    out_tokens = move_tokens(styled)
    required = move_tokens(text) & move_tokens(cited)
    if not styled.strip() or not required <= out_tokens:
        return False
    if not out_tokens <= move_tokens(f"{text} {cited}"):
        return False
    if not set(_NUMBER.findall(styled)) <= set(_NUMBER.findall(text)):
        return False
    return bool(_MATE.search(text)) or not _MATE.search(styled)


@dataclass(frozen=True, slots=True)
class StyledExplanation:
    styled_text: str
    applied: bool
    reason: str
    tokens_used: int = 0
    cost_usd: float = 0.0
    usage: dict[str, Any] | None = None


class PersonalityTranslator:
    def __init__(
        self, conn: sqlite3.Connection, *, gemini: Any | None = None, openai: Any | None = None,
    ) -> None:
        self._conn = conn
        self._gemini = gemini
        self._openai = openai

    def translate(
        self, verified_explanation: CoachingExplanation, coach: CoachRegistryEntry, byok_ctx: ByokContext,
    ) -> StyledExplanation:
        """Return styled text, or the untouched verified wording when the rewrite drifts."""
        plain = _source_text(verified_explanation)
        if not coach.is_ai_persona or not coach.personality_prompt:
            return StyledExplanation(plain, False, "personality_off")
        payload = {
            "intent": verified_explanation.intent_read,
            "punishment": verified_explanation.concrete_punishment,
            "better_plan": verified_explanation.better_plan,
            "question": verified_explanation.checklist_question,
        }
        styled, usage = call_model(
            self._conn, byok_ctx,
            system=f"{TRANSLATOR_RULES}\n\nCharacter:\n{coach.personality_prompt}",
            prompt=json.dumps(payload, ensure_ascii=False),
            reply_tokens=TRANSLATOR_REPLY_TOKENS, endpoint="coach.personality", task="coach_voice",
            gemini=self._gemini, openai=self._openai,
        )
        spent = usage.input_tokens + usage.output_tokens
        if not preserves_facts(verified_explanation, styled):
            return StyledExplanation(plain, False, "facts_changed", spent, usage.exact_cost_usd, usage.to_dict())
        return StyledExplanation(styled, True, "styled", spent, usage.exact_cost_usd, usage.to_dict())
