"""Verified on-demand coaching for analyzed plies outside critical moments."""

from __future__ import annotations

import asyncio
import io
import json
from contextlib import closing
from dataclasses import dataclass
from typing import Any

import chess
import chess.engine
import chess.pgn
from fastapi import HTTPException

from backend.app.analysis.dossier import apply_client_maia_calibration, build_position_dossier
from backend.app.analysis.win_accuracy import classify_move
from backend.app.coach.router import explain_critical_moment_with_usage
from backend.app.coach.routing import get_configured_models
from backend.app.db import get_connection, get_critical_moment, get_game, get_game_analysis, get_user_api_key_record
from backend.app.engines.stockfish_pool import AnalysisProfile, StockfishPool
from backend.app.schemas import (
    ClientMaiaCalibrationPayload, CoachingExplanation, ExplainResponse, PlySummary, PositionDossier,
    UsageCostBreakdown,
)
from backend.app.services.coaching_cache import (
    ORDINARY_COACHING_CONTRACT,
    OrdinaryCoachingCache,
    OrdinaryCoachingEntry,
    _digest,
    prepare_ordinary_coaching,
)
from backend.app.services.explanations import CoachingContext


class _StrictMainline(chess.pgn.GameBuilder):
    def handle_error(self, error: Exception) -> None:
        raise ValueError("Invalid game notation") from error


@dataclass(frozen=True, slots=True)
class _Source:
    pgn: str
    analyzed_at: str
    engine_version: str
    summaries: str
    funding: tuple[bool, bool, str | None]


def _load_source(
    context: CoachingContext, game_id: str, ply: int,
    entries: dict[str, Any], ephemeral: dict[str, Any] | None,
) -> _Source:
    with closing(get_connection(context.db_path)) as conn:
        if ephemeral is None:
            game = get_game(conn, game_id, user_id=context.user_id, enforce_scope=True)
            analysis = get_game_analysis(conn, game_id) if game is not None else None
            moment = get_critical_moment(conn, game_id, ply) if game is not None else None
        else:
            if (entries.get(game_id) is not ephemeral or ephemeral["owner_user_id"] != context.user_id
                    or not ephemeral["game"]["is_ephemeral"]):
                raise HTTPException(404, "Temporary game unavailable.")
            game = ephemeral["game"]
            analysis = ephemeral["analysis"]
            moment = ephemeral["critical_moments"].get(ply)
        if game is None:
            raise HTTPException(404, "Game unavailable.")
        if analysis is None or moment is not None:
            raise HTTPException(409, "Analyze or reload the game before requesting move coaching.")
        stored = (
            get_user_api_key_record(conn, context.user_id, context.provider)
            if context.user_id and context.vault is not None and not context.key else None
        )
    return _Source(
        game["pgn"], analysis["analyzed_at"], analysis["engine_version"],
        analysis["ply_summaries_json"],
        (bool(context.key), (context.openai if context.provider == "openai" else context.gemini) is not None,
         str(stored["updated_at"]) if stored else None),
    )


def replay_analyzed_ply(pgn: str, summaries: str, ply: int) -> tuple[chess.Board, chess.Move, chess.Board, str]:
    """Replay the PGN from its root and check the authoritative analyzed prefix."""
    try:
        raw = json.loads(summaries)
        if not isinstance(raw, list):
            raise ValueError("Expected analyzed plies")
        if not 1 <= ply <= len(raw):
            raise HTTPException(404, "Analyzed ply not found.")
        game = chess.pgn.read_game(io.StringIO(pgn), Visitor=_StrictMainline)
        if game is None:
            raise ValueError("Missing mainline")
        board = game.board()
        if type(board) is not chess.Board or board.chess960 or not board.is_valid():
            raise ValueError("Unsupported starting position")
        moves = list(game.mainline_moves())
        if len(moves) != len(raw):
            raise ValueError("Analysis length differs from the game")
        root = board.fen()
        before = board.copy()
        for index, move in enumerate(moves[:ply], start=1):
            item = PlySummary.model_validate(raw[index - 1])
            before = board.copy() if index == ply else board
            if (move not in board.legal_moves or item.ply != index
                    or item.mover != ("white" if board.turn else "black")
                    or item.fen_before != board.fen() or item.played_uci != move.uci()
                    or item.played_san != board.san(move)):
                raise ValueError("Analyzed move differs from the mainline")
            board.push(move)
            if item.fen_after != board.fen():
                raise ValueError("Analyzed transition differs from replay")
        return before, moves[ply - 1], board, _digest([root, [move.uci() for move in moves[:ply]]])
    except (ValueError, TypeError, KeyError) as exc:
        raise HTTPException(409, "Game analysis failed replay. Analyze the game again.") from exc


def _search_dossier(
    pool: StockfishPool, profiles: tuple[AnalysisProfile, AnalysisProfile],
    before: chess.Board, played: chess.Move, after: chess.Board,
    ply: int, elo: int, calibration: ClientMaiaCalibrationPayload | None,
) -> PositionDossier:
    try:
        candidates = pool.analyze_game_position(before, profiles[0])
        replies = pool.analyze_game_position(after, profiles[1])
    except (chess.engine.EngineError, OSError, RuntimeError, TimeoutError) as exc:
        raise HTTPException(503, "Stockfish 19 is unavailable for this move.") from exc
    if (not candidates.lines or not candidates.lines[0].pv or not replies.lines
            or (not after.is_game_over() and not replies.lines[0].pv)):
        raise HTTPException(503, "Stockfish 19 did not return complete move evidence.")
    grade = classify_move(before, played, candidates, replies)
    dossier = build_position_dossier(
        board_before=before, played_move=played, ply=ply, best_move=candidates.lines[0].pv[0],
        win_pct_before=grade.win_pct_before, win_pct_after=grade.win_pct_after, label=grade.label,
        eval_before=candidates, eval_after=replies, user_elo=elo,
    )
    if calibration is not None:
        # The browser knows the pre-move policy, but its evaluation may use different search roots.
        calibration = ClientMaiaCalibrationPayload(
            tier_id=calibration.tier_id, maia_best_move_uci=calibration.maia_best_move_uci,
            human_best_move_uci=calibration.human_best_move_uci,
        )
    return apply_client_maia_calibration(dossier, calibration, allow_book=True)[0]


def _zero_usage(context: CoachingContext, model: str) -> UsageCostBreakdown:
    return UsageCostBreakdown(
        provider=context.provider, model_id=model, cumulative_spend_usd=context.monthly_spend(),
    )


async def explain_ordinary_move(
    context: CoachingContext, game_id: str, ply: int, *,
    pool: StockfishPool, focused_profile: AnalysisProfile | None,
    saved_cache: OrdinaryCoachingCache, entries: dict[str, Any], ephemeral: dict[str, Any] | None,
    refresh: bool, calibration: ClientMaiaCalibrationPayload | None, limiter: asyncio.Semaphore,
) -> ExplainResponse:
    if ply < 1:
        raise HTTPException(404, "Analyzed ply not found.")
    source_args = (context, game_id, ply, entries, ephemeral)
    source = await asyncio.to_thread(_load_source, *source_args)
    before, played, after, history = await asyncio.to_thread(
        replay_analyzed_ply, source.pgn, source.summaries, ply,
    )
    if not pool.engine_version.startswith("Stockfish 19") or not context.engine_sha256:
        raise HTTPException(503, "Stockfish 19 is unavailable for this move.")
    profiles = (
        focused_profile or AnalysisProfile.focused_pass(depth=17, hash_mb=pool.hash_mb),
        AnalysisProfile.focused_pass(depth=15, hash_mb=pool.hash_mb),
    )
    request_key = _digest({
        "contract": ORDINARY_COACHING_CONTRACT,
        "scope": [context.user_id, ephemeral is not None, game_id, ply],
        "source": [source.analyzed_at, source.engine_version, _digest(source.summaries), history],
        "move": [before.fen(), played.uci(), after.fen()],
        "engine": [pool.engine_version, context.engine_sha256, [p.model_dump() for p in profiles]],
        "maia": calibration.model_dump() if calibration is not None else None,
        "teaching": [context.provider, context.model, get_configured_models(), context.user_elo, source.funding],
    })
    cache = saved_cache if ephemeral is None else ephemeral.setdefault(
        "ordinary_coaching", OrdinaryCoachingCache(capacity=24),
    )
    key = (context.user_id, request_key)

    async def require_current() -> None:
        if await asyncio.to_thread(_load_source, *source_args) != source:
            raise HTTPException(409, "Analysis changed. Reload the game.")

    async def cached_response(explanation: CoachingExplanation) -> ExplainResponse:
        usage = await asyncio.to_thread(_zero_usage, context, explanation.explanation_model)
        await require_current()
        return ExplainResponse(game_id=game_id, ply=ply, cached=True, explanation=explanation, usage=usage)

    stored = None if refresh else cache.get(key)
    if stored is not None:
        explanation = await asyncio.to_thread(stored.evidence.read, stored.card)
        if explanation is not None:
            return await cached_response(explanation)

    async def generate() -> tuple[ExplainResponse, OrdinaryCoachingEntry]:
        dossier = await asyncio.to_thread(
            _search_dossier, pool, profiles, before, played, after, ply, context.user_elo, calibration,
        )
        evidence = prepare_ordinary_coaching(
            dossier, request_key=request_key, provider=context.provider, model=context.model,
        )
        await require_current()

        def route():
            with closing(get_connection(context.db_path)) as conn, conn:
                return explain_critical_moment_with_usage(
                    evidence.dossier, conn=conn, client=context.gemini, openai_client=context.openai,
                    task_type="ordinary_move", endpoint="api.explain", provider=context.provider,
                    model_override=context.model, byok_api_key=context.key, user_id=context.user_id,
                    key_vault=context.vault,
                )

        explanation, usage = await asyncio.to_thread(route)
        await require_current()
        fields = {
            "coaching_json": evidence.encode(explanation),
            "explanation_model": explanation.explanation_model,
            "explanation_outcome": explanation.explanation_outcome,
            "explanation_reason": explanation.explanation_reason,
        }
        if await asyncio.to_thread(evidence.read, fields) is None:
            raise HTTPException(422, "Move coaching failed independent verification.")
        response = ExplainResponse(
            game_id=game_id, ply=ply, cached=False, explanation=explanation,
            usage=UsageCostBreakdown(
                exact_cost_usd=usage.exact_cost_usd, input_tokens=usage.input_tokens,
                cached_tokens=usage.cached_tokens, output_tokens=usage.output_tokens,
                reasoning_or_thought_tokens=usage.reasoning_or_thought_tokens,
                provider=usage.provider, model_id=usage.model_id,
                cumulative_spend_usd=await asyncio.to_thread(context.monthly_spend),
            ),
        )
        await require_current()
        return response, OrdinaryCoachingEntry(evidence, fields)

    async def limited_generate() -> tuple[ExplainResponse, OrdinaryCoachingEntry]:
        async with limiter:
            await require_current()
            return await generate()

    result, shared = await cache.run(key, limited_generate)
    return await cached_response(result.explanation) if shared else result
