"""Validate a variation and obtain verified advice for the resulting position."""

from __future__ import annotations

import asyncio
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from backend.app.analysis.dossier import apply_client_maia_calibration, build_position_dossier
from backend.app.analysis.leaks import get_top_leak_descriptions
from backend.app.analysis.win_accuracy import classify_move
from backend.app.auth import check_rate_limit
from backend.app.coach.router import explain_critical_moment_with_usage, get_spend_totals
from backend.app.crypto import KeyVault
from backend.app.db import get_connection, get_game, get_user_settings
from backend.app.dependencies import _active_user_id, _get_ephemeral_entry, _resolve_byok_headers
from backend.app.engines.maia_client import MaiaClient
from backend.app.engines.stockfish_pool import (
    AnalysisProfile,
    InvalidMoveError,
    InvalidPositionError,
    StockfishPool,
    validate_fen,
    validate_move,
)
from backend.app.schemas import (
    MoveLabel,
    PositionDossier,
    UsageCostBreakdown,
    WhatIfRequest,
    WhatIfResponse,
)
from backend.app.services.common import _resolve_best_san

router = APIRouter()


@router.post("/api/games/{game_id}/what-if", response_model=WhatIfResponse)
async def what_if_refutation(
    request: Request,
    game_id: str,
    payload: WhatIfRequest,
) -> WhatIfResponse:
    resolved_db: Path = request.app.state.db_path
    pool: StockfishPool = request.app.state.stockfish_pool
    maia: MaiaClient | None = getattr(request.app.state, "maia_client", None)
    client = getattr(request.app.state, "genai_client", None)
    openai_client = getattr(request.app.state, "openai_client", None)
    vault: KeyVault | None = getattr(request.app.state, "key_vault", None)
    byok_key, byok_provider, byok_model = _resolve_byok_headers(request)

    with closing(get_connection(resolved_db)) as conn:
        check_rate_limit(conn, request, "analyze", 20)
        active_uid = _active_user_id(request, conn)
        ephemeral_entry = _get_ephemeral_entry(request, game_id, active_uid)
        is_ephemeral = ephemeral_entry is not None
        settings = get_user_settings(conn, user_id=active_uid)
        top_leaks = get_top_leak_descriptions(conn, limit=3, user_id=active_uid)
        if is_ephemeral and ephemeral_entry is not None:
            game = ephemeral_entry["game"]
        else:
            game = get_game(conn, game_id, user_id=active_uid, enforce_scope=True)
            if game is None:
                raise HTTPException(status_code=404, detail=f"Game '{game_id}' not found")

    try:
        board_before = validate_fen(payload.fen)
        candidate_move = validate_move(board_before, payload.candidate_move_uci)
    except (InvalidPositionError, InvalidMoveError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    candidate_san = board_before.san(candidate_move)
    board_after = board_before.copy(stack=False)
    board_after.push(candidate_move)

    before_profile = AnalysisProfile.focused_pass(
        depth=18,
        multipv=4,
        hash_mb=pool.hash_mb,
    )
    refutation_profile = AnalysisProfile(
        name="what_if_refutation",
        multipv=4,
        depth=None,
        time_seconds=1.5,
        hash_mb=pool.hash_mb,
        threads=1,
        show_wdl=True,
    )

    def _search_and_build_dossier() -> tuple[PositionDossier, str, str, float, float, float, float, MoveLabel]:
        eval_before = pool.analyze_position(board_before.fen(), before_profile)
        eval_after = pool.analyze_position(board_after.fen(), refutation_profile)
        classification = classify_move(board_before, candidate_move, eval_before, eval_after)

        best_uci = (
            eval_before.lines[0].pv[0]
            if eval_before.lines and eval_before.lines[0].pv
            else candidate_move.uci()
        )
        best_san = _resolve_best_san(board_before.fen(), best_uci)

        built = build_position_dossier(
            board_before=board_before,
            played_move=candidate_move,
            best_move=best_uci,
            ply=max(1, board_before.ply() + 1),
            win_pct_before=classification.win_pct_before,
            win_pct_after=classification.win_pct_after,
            label=classification.label,
            eval_before=eval_before,
            eval_after=eval_after,
            opening_eco=game.get("opening_eco"),
            opening_name=game.get("opening_name"),
            user_elo=int(settings["user_elo"]),
            maia_client=maia,
            recurring_leaks=top_leaks if not is_ephemeral else [],
        )
        built, _ = apply_client_maia_calibration(built, payload.maia_calibration)
        return (
            built,
            best_uci,
            best_san,
            round(classification.win_pct_before, 4),
            round(classification.win_pct_after, 4),
            round(classification.win_pct_loss, 4),
            classification.expected_points_loss,
            classification.label,
        )

    (
        dossier,
        best_uci,
        best_san,
        win_before,
        win_after,
        win_drop,
        regret,
        move_label,
    ) = await asyncio.to_thread(_search_and_build_dossier)

    async with request.app.state.llm_limit:
        explanation, breakdown = await asyncio.to_thread(
            explain_critical_moment_with_usage,
            dossier,
            db_path=resolved_db,
            client=client,
            openai_client=openai_client,
            task_type="what_if",
            endpoint="api.what_if",
            user_question=payload.user_question,
            chat_history=[msg.model_dump() for msg in payload.chat_history],
            provider=byok_provider,
            model_override=byok_model,
            byok_api_key=byok_key,
            user_id=active_uid,
            key_vault=vault,
        )

    with closing(get_connection(resolved_db)) as conn:
        _, monthly_spend = get_spend_totals(conn, user_id=active_uid)

    answer = " ".join(
        part.strip()
        for part in (
            explanation.intent_read,
            explanation.concrete_punishment,
            explanation.better_plan,
        )
        if part and part.strip()
    )

    return WhatIfResponse(
        game_id=game_id,
        fen_before=board_before.fen(),
        fen_after=board_after.fen(),
        candidate_move_uci=candidate_move.uci(),
        candidate_move_san=candidate_san,
        best_move_uci=best_uci,
        best_move_san=best_san,
        win_pct_before=win_before,
        win_pct_after=win_after,
        win_pct_drop=win_drop,
        label=move_label,
        expected_points_loss=regret,
        answer=answer,
        arrows=list(explanation.arrows),
        dossier=dossier,
        explanation=explanation,
        usage=UsageCostBreakdown(
            exact_cost_usd=breakdown.exact_cost_usd,
            input_tokens=breakdown.input_tokens,
            cached_tokens=breakdown.cached_tokens,
            output_tokens=breakdown.output_tokens,
            reasoning_or_thought_tokens=breakdown.reasoning_or_thought_tokens,
            provider=breakdown.provider,
            model_id=breakdown.model_id,
            cumulative_spend_usd=monthly_spend,
        ),
    )
