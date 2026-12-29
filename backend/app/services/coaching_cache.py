"""Provenance for hosted coaching. Persist only the digest and the returned card."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from time import monotonic
from typing import Any

import chess

from backend.app.analysis.dossier import apply_client_maia_calibration
from backend.app.coach.prompts import TemplateExplanationProvider
from backend.app.coach.router import _outbound_prompts, select_route
from backend.app.coach.verifier import verify_coaching_explanation
from backend.app.pricing import MODEL_PRICING, ProviderName
from backend.app.schemas import ClientMaiaCalibrationPayload, CoachingExplanation, ExplainResponse, PositionDossier

# Bump for changes to template, repair or verifier semantics beyond the rendered prompts.
COACHING_CONTRACT = "critical-moment-v1/template-v3/verifier-v2"


def _digest(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


@dataclass(frozen=True)
class CoachingCache:
    dossier: PositionDossier
    provenance: str | None
    model: str
    ordinary_move: bool = False

    def encode(self, card: CoachingExplanation) -> str:
        payload = card.model_dump(mode="json")
        return json.dumps({"card": payload, "digest": _digest([self.provenance, payload])})

    def read(self, row: dict[str, Any]) -> CoachingExplanation | None:
        if not self.provenance or not row.get("coaching_json"):
            return None
        try:
            entry = json.loads(row["coaching_json"])
            if entry["digest"] != _digest([self.provenance, entry["card"]]):
                return None
            card = CoachingExplanation.model_validate(entry["card"])
        except (ValueError, KeyError, TypeError, RecursionError):
            return None
        if any(row.get(k) != getattr(card, k) for k in (
            "explanation_model", "explanation_outcome", "explanation_reason",
        )):
            return None
        if card.explanation_outcome == "template_fallback":
            if card.explanation_model != "deterministic-template":
                return None
        elif card.explanation_model != self.model:
            return None
        verification = verify_coaching_explanation(
            card, self.dossier.fen_before, self.dossier.fen_after, self.dossier.win_pct_drop,
            dossier=self.dossier, ordinary_move=self.ordinary_move,
        )
        if not verification.passed:
            return None
        try:
            local = TemplateExplanationProvider(ordinary_move=self.ordinary_move).explain(self.dossier)
        except ValueError:
            return None
        if card.explanation_outcome == "template_fallback":
            return card if card == local.model_copy(update={"explanation_reason": card.explanation_reason}) else None
        if any(getattr(card, name) != getattr(local, name) for name in (
            "intent_read", "concrete_punishment", "better_plan", "checklist_question",
        )):
            return None
        return card


def prepare_coaching(
    row: dict[str, Any], analysis: dict[str, Any] | None, *,
    user_id: str | None, user_elo: int, leaks: list[str], ephemeral: bool,
    provider: ProviderName, model: str | None, engine_sha256: str,
    calibration: ClientMaiaCalibrationPayload | None = None,
) -> CoachingCache:
    original = PositionDossier.model_validate_json(row["dossier_json"])
    if not ephemeral and (row.get("user_id") != user_id or row.get("is_ephemeral") or row.get("is_seed")):
        raise ValueError("Coaching owner mismatch")
    if any(row[k] != getattr(original, k) for k in (
        "ply", "fen_before", "fen_after", "played_uci", "played_san", "best_uci", "best_san", "label",
    )):
        raise ValueError("Moment and dossier disagree")
    board = chess.Board(original.fen_before)
    played = board.parse_uci(original.played_uci)
    best = board.parse_uci(original.best_uci)
    if (not played or not best or board.san(played) != original.played_san
            or board.san(best) != original.best_san or board.turn != (original.mover == "white")):
        raise ValueError("Invalid coaching move")
    board.push(played)
    if board != chess.Board(original.fen_after):
        raise ValueError("Invalid coaching position")

    base = original.model_copy(update={"user_elo": user_elo, "recurring_leaks": [] if ephemeral else leaks[:3]})
    dossier, _ = apply_client_maia_calibration(base, calibration)
    route = select_route(dossier, task_type="critical_moment", provider=provider, model_override=model)
    if (not analysis or not analysis.get("engine_version") or not analysis.get("analyzed_at")
            or analysis.get("game_id") != row["game_id"] or not re.fullmatch("[0-9a-f]{64}", engine_sha256)):
        # Legacy moments without an authoritative analysis can be explained once, never reused.
        return CoachingCache(dossier, None, route.model_name)
    prompts = _outbound_prompts(
        dossier, task_type="critical_moment", user_question=None, chat_history=None, retry_errors=None,
    )
    provenance = _digest({
        "contract": COACHING_CONTRACT, "prompts": prompts, "route": asdict(route),
        "priced": MODEL_PRICING.get(route.model_name, {}).get("provider") == route.provider,
        "scope": [user_id, ephemeral, row["game_id"], row["ply"]],
        "engine": [analysis["engine_version"], engine_sha256, analysis["analyzed_at"]],
        "source": original.model_dump(mode="json"), "effective": dossier.model_dump(mode="json"),
        "device": calibration.model_dump(mode="json") if calibration is not None else None,
    })
    return CoachingCache(dossier, provenance, route.model_name)


ORDINARY_COACHING_CONTRACT = "ordinary-move-v1/template-v1/verifier-v1"


def prepare_ordinary_coaching(dossier: PositionDossier, *, request_key: str,
                              provider: ProviderName, model: str | None) -> CoachingCache:
    route = select_route(dossier, task_type="ordinary_move", provider=provider, model_override=model)
    prompts = _outbound_prompts(
        dossier, task_type="ordinary_move", user_question=None, chat_history=None, retry_errors=None,
    )
    provenance = _digest({
        "contract": ORDINARY_COACHING_CONTRACT,
        "request": request_key,
        "route": asdict(route),
        "dossier": dossier.model_dump(mode="json"),
        "prompts": prompts,
    })
    return CoachingCache(dossier, provenance, route.model_name, ordinary_move=True)


@dataclass(frozen=True, slots=True)
class OrdinaryCoachingEntry:
    evidence: CoachingCache
    card: dict[str, Any]


class OrdinaryCoachingCache:
    """Bounded cache and in-flight work, accessed on the app's event loop."""

    def __init__(self, *, capacity: int = 128, ttl: float = 900.0) -> None:
        self.capacity = capacity
        self.ttl = ttl
        self._entries: OrderedDict[tuple[str | None, str], tuple[float, OrdinaryCoachingEntry]] = OrderedDict()
        self._pending: dict[tuple[str | None, str], asyncio.Task] = {}

    def get(self, key: tuple[str | None, str]) -> OrdinaryCoachingEntry | None:
        item = self._entries.pop(key, None)
        if item is None or item[0] <= monotonic():
            return None
        self._entries[key] = item
        return item[1]

    async def run(
        self, key: tuple[str | None, str],
        work: Callable[[], Awaitable[tuple[ExplainResponse, OrdinaryCoachingEntry]]],
    ) -> tuple[ExplainResponse, bool]:
        pending = self._pending.get(key)
        if pending is not None:
            return await asyncio.shield(pending), True

        async def run_and_store():
            try:
                result, entry = await work()
                if self._pending.get(key) is asyncio.current_task():
                    self._entries[key] = (monotonic() + self.ttl, entry)
                    self._entries.move_to_end(key)
                    while len(self._entries) > self.capacity:
                        self._entries.popitem(last=False)
                return result
            finally:
                if self._pending.get(key) is asyncio.current_task():
                    del self._pending[key]

        task = asyncio.create_task(run_and_store())
        # Retrieve a failed task's exception even if the requesting client disconnected.
        task.add_done_callback(self._observe)
        self._pending[key] = task
        return await asyncio.shield(task), False

    @staticmethod
    def _observe(task: asyncio.Task) -> None:
        if not task.cancelled():
            task.exception()

    def purge_owner(self, user_id: str) -> None:
        for records in (self._entries, self._pending):
            for key in tuple(records):
                if key[0] == user_id:
                    del records[key]
