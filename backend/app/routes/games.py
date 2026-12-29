"""Library and replay of both saved games and in-memory PGNs."""

from __future__ import annotations

import io
import json
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
import chess.pgn

from backend.app.analysis.leaks import get_top_leak_descriptions
from backend.app.db import (
    get_connection,
    get_critical_moments,
    get_game,
    get_game_analysis,
    get_user_settings,
    list_games_with_analysis,
)
from backend.app.dependencies import _active_user_id, _get_ephemeral_entry, _resolve_byok_headers
from backend.app.importers import parse_pgn
from backend.app.services.coaching_cache import prepare_coaching
from backend.app.schemas import (
    CriticalMomentRecord,
    GameDetailResponse,
    GameListItem,
    GamesListResponse,
    PlySummary,
    PositionDossier,
    Side,
)

router = APIRouter()


def _build_unanalyzed_plies(pgn_text: str) -> list[PlySummary]:
    parsed = parse_pgn(pgn_text)
    source = chess.pgn.read_game(io.StringIO(pgn_text))
    if source is None:
        raise ValueError("Could not read starting position")
    board = source.board()
    plies: list[PlySummary] = []
    for mv in parsed.moves:
        fen_before = board.fen()
        mover: Side = "white" if board.turn == chess.WHITE else "black"
        board.push_uci(mv.uci)
        plies.append(
            PlySummary(
                ply=mv.ply,
                mover=mover,
                played_uci=mv.uci,
                played_san=mv.san,
                fen_before=fen_before,
                fen_after=board.fen(),
                clock_seconds=mv.clock_seconds,
            )
        )
    return plies


@router.get("/api/games", response_model=GamesListResponse)
def list_local_games(
    request: Request,
    analyzed_only: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> GamesListResponse:
    resolved_db: Path = request.app.state.db_path
    with closing(get_connection(resolved_db)) as conn:
        active_uid = _active_user_id(request, conn)
        rows = list_games_with_analysis(
            conn,
            analyzed_only=analyzed_only,
            limit=limit,
            offset=offset,
            user_id=active_uid,
        )
    items = [
        GameListItem(
            game_id=str(row["game_id"]),
            source=str(row["source"]),
            white=str(row["white"] or "Unknown"),
            black=str(row["black"] or "Unknown"),
            user_color=row["user_color"],
            result=str(row["result"] or "*"),
            time_control=row["time_control"],
            opening_eco=row["opening_eco"],
            opening_name=row["opening_name"],
            created_at=str(row["created_at"]),
            is_analyzed=bool(row["is_analyzed"]),
            analyzed_at=row["analyzed_at"],
            white_accuracy=row["white_accuracy"],
            black_accuracy=row["black_accuracy"],
            critical_moments_count=int(row["critical_moments_count"] or 0),
        )
        for row in rows
    ]
    return GamesListResponse(games=items)


@router.get("/api/games/{game_id}", response_model=GameDetailResponse)
def get_game_detail(request: Request, game_id: str) -> GameDetailResponse:
    resolved_db: Path = request.app.state.db_path
    with closing(get_connection(resolved_db)) as conn:
        active_uid = _active_user_id(request, conn)
        ephemeral_entry = _get_ephemeral_entry(request, game_id, active_uid)
        if ephemeral_entry is None:
            game = get_game(conn, game_id, user_id=active_uid, enforce_scope=True)
            if game is None:
                raise HTTPException(status_code=404, detail=f"Game '{game_id}' not found")
            analysis = get_game_analysis(conn, game_id)
            moment_rows = get_critical_moments(conn, game_id)
        else:
            game = ephemeral_entry["game"]
            analysis = ephemeral_entry["analysis"]
            moments = ephemeral_entry["critical_moments"]
            moment_rows = [moments[k] for k in sorted(moments)]
        if any(row.get("coaching_json") for row in moment_rows):
            _, provider, model = _resolve_byok_headers(request)
            elo = int(get_user_settings(conn, user_id=active_uid)["user_elo"])
            leaks = [] if ephemeral_entry is not None else get_top_leak_descriptions(conn, limit=3, user_id=active_uid)

    if analysis is not None:
        win_pct_series = [float(v) for v in json.loads(analysis["win_pcts_json"])]
        plies = [
            PlySummary.model_validate(item)
            for item in json.loads(analysis["ply_summaries_json"])
        ]
        is_analyzed = True
        analyzed_at = analysis["analyzed_at"]
        engine_version = analysis["engine_version"]
        white_accuracy = analysis["white_accuracy"]
        black_accuracy = analysis["black_accuracy"]
    else:
        win_pct_series = []
        plies = _build_unanalyzed_plies(game["pgn"])
        is_analyzed = False
        analyzed_at = None
        engine_version = None
        white_accuracy = None
        black_accuracy = None

    critical_moments: list[CriticalMomentRecord] = []
    for row in moment_rows:
        if ephemeral_entry is None and row.get("user_id") != active_uid:
            raise HTTPException(409, "Inconsistent analysis ownership.")
        try:
            dossier = PositionDossier.model_validate_json(row["dossier_json"]) if row["dossier_json"] else None
        except ValueError:
            dossier = None
        coaching = None
        if row.get("coaching_json") and dossier is not None:
            try:
                coaching = prepare_coaching(
                    row, analysis, user_id=active_uid, user_elo=elo, leaks=leaks,
                    provider=provider, model=model, ephemeral=ephemeral_entry is not None,
                    engine_sha256=request.app.state.stockfish_pool.engine_sha256,
                ).read(row)
            except ValueError:
                # The game remains available even if its cached card cannot be trusted.
                coaching = None
        critical_moments.append(
            CriticalMomentRecord(
                game_id=str(row["game_id"]),
                ply=int(row["ply"]),
                fen_before=str(row["fen_before"]),
                fen_after=str(row["fen_after"]),
                played_uci=str(row["played_uci"]),
                played_san=str(row["played_san"]),
                best_uci=str(row["best_uci"]),
                best_san=str(row["best_san"]),
                win_pct_before=float(row["win_pct_before"]),
                win_pct_after=float(row["win_pct_after"]),
                win_pct_drop=float(row["win_pct_drop"]),
                label=row["label"],
                game_phase=row["game_phase"],
                clock_seconds=row["clock_seconds"],
                dossier=dossier,
                coaching=coaching,
                explanation_outcome=coaching.explanation_outcome if coaching else None,
                explanation_reason=coaching.explanation_reason if coaching else None,
                explanation_model=coaching.explanation_model if coaching else None,
            )
        )

    return GameDetailResponse(
        game_id=str(game["game_id"]),
        source=str(game["source"]),
        pgn=str(game["pgn"]),
        white=str(game["white"] or "Unknown"),
        black=str(game["black"] or "Unknown"),
        user_color=game["user_color"],
        result=str(game["result"] or "*"),
        time_control=game["time_control"],
        opening_eco=game["opening_eco"],
        opening_name=game["opening_name"],
        created_at=str(game["created_at"]),
        is_analyzed=is_analyzed,
        analyzed_at=analyzed_at,
        engine_version=engine_version,
        white_accuracy=white_accuracy,
        black_accuracy=black_accuracy,
        win_pct_series=win_pct_series,
        plies=plies,
        critical_moments=critical_moments,
        is_ephemeral=ephemeral_entry is not None,
    )
