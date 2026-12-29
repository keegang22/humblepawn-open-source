"""Live sparring orchestration combining weak-opening targeting, Maia-3, Stockfish fallback, and Spot64."""

from __future__ import annotations

import functools
import io
import json
import logging
import sqlite3
import uuid
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import chess
import chess.pgn

from backend.app.analysis.dossier import build_position_dossier
from backend.app.analysis.openings import (
    get_opening_index,
    identify_opening,
    is_opening_book_position,
)
from backend.app.analysis.win_accuracy import classify_move
from backend.app.coach.spot64 import (
    DETERMINISTIC_SPOT64_MODEL, SPOT64_TIMEOUT_SECONDS,
    select_spot64_frames, validate_spot64_selection,
)
from backend.app.config import APP_NAME
from backend.app.db import (
    _user_scope_clause,
    adapt_query,
    get_connection,
    get_user_settings,
)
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
    BoardArrow,
    CoachRegistryEntry,
    MoveLabel,
    PositionAnalysis,
    PositionDossier,
    Side,
    SparringMoveRequest,
    SparringMoveResponse,
    SparringMoveSource,
    SparringStartRequest,
    SparringStartResponse,
    Spot64Frame,
    Spot64Hint,
)

logger = logging.getLogger(__name__)

MAIA_SPARRING_TEMPERATURE = 0.8
MAIA_SPARRING_TOP_P = 0.95
TAKE_BACK_WIN_PCT_THRESHOLD = 10.0
TAKE_BACK_CHECK_DEPTH = 12
MAX_SPOT64_FRAMES = 12


def load_coaches() -> list[CoachRegistryEntry]:
    registry = Path(__file__).parent / "data" / "coaches_registry.json"
    entries = [CoachRegistryEntry.model_validate(item) for item in json.loads(registry.read_text(encoding="utf-8"))]
    if len({entry.id for entry in entries}) != len(entries):
        raise ValueError("Coach registry contains duplicate IDs")
    return entries


def active_coach(coach_id: str) -> CoachRegistryEntry:
    for entry in load_coaches():
        if entry.id == coach_id and entry.status == "active":
            return entry
    raise InvalidMoveError("Unknown or unavailable coach")


@dataclass(frozen=True, slots=True)
class OpeningWeaknessPick:
    """Deterministic opening move chosen to target the user's worst Win%-loss line."""

    move_uci: str
    opening_name: str
    opening_eco: str | None
    total_win_pct_lost: float


@dataclass(frozen=True, slots=True)
class _OpeningPrefixIndex:
    """EPD -> legal next UCI move transitions grouped by opening name and ECO."""

    by_name: dict[str, dict[str, set[str]]]
    by_eco: dict[str, dict[str, set[str]]]


@functools.lru_cache(maxsize=1)
def _get_opening_prefix_index() -> _OpeningPrefixIndex:
    """Precompute transposition-safe (parent_epd -> next_uci) maps for all ECO book lines."""
    by_name: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    by_eco: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))

    for entry in get_opening_index().values():
        game = chess.pgn.read_game(io.StringIO(entry.pgn))
        if game is None:
            continue
        board = game.board()
        name_key = entry.name.strip().lower()
        eco_key = entry.eco.strip().upper()
        for move in game.mainline_moves():
            parent_epd = board.epd()
            uci = move.uci()
            if name_key:
                by_name[name_key][parent_epd].add(uci)
            if eco_key:
                by_eco[eco_key][parent_epd].add(uci)
            board.push(move)

    return _OpeningPrefixIndex(
        by_name={k: {epd: set(ucis) for epd, ucis in v.items()} for k, v in by_name.items()},
        by_eco={k: {epd: set(ucis) for epd, ucis in v.items()} for k, v in by_eco.items()},
    )


class _HistoryGameBuilder(chess.pgn.GameBuilder):
    def handle_error(self, error: Exception) -> None:
        # The default visitor logs the position and game headers.
        self.game.errors.append(error)


def _extract_book_transitions_from_pgns(pgns: list[str]) -> dict[str, set[str]]:
    """Extract legal book-position (parent_epd -> next_uci) edges from stored user games."""
    edges: dict[str, set[str]] = defaultdict(set)
    malformed = failures = 0
    for raw_pgn in pgns:
        try:
            stream = io.StringIO(raw_pgn)
            game = chess.pgn.read_game(stream, Visitor=_HistoryGameBuilder)
            if game is None or game.errors or not game.variations or stream.read().strip():
                malformed += 1
                continue
            board = game.board()
        except ValueError:
            malformed += 1
            continue
        except Exception:
            failures += 1
            continue
        for move in game.mainline_moves():
            parent_epd = board.epd()
            uci = move.uci()
            board.push(move)
            if is_opening_book_position(board):
                edges[parent_epd].add(uci)
            else:
                break
    if malformed or failures:
        logger.warning("Sparring history rejected games: malformed=%d unexpected=%d", malformed, failures)
    return edges


def _pick_first_legal_uci(board: chess.Board, candidate_ucis: set[str] | None) -> str | None:
    if not candidate_ucis:
        return None
    for uci in sorted(candidate_ucis):
        try:
            move = chess.Move.from_uci(uci)
        except ValueError:
            continue
        if move in board.legal_moves:
            return move.uci()
    return None


def _resolve_moment_mover(dossier_json: str | None, ply: int) -> Side:
    if dossier_json:
        try:
            raw = json.loads(dossier_json)
            mover = raw.get("mover")
            if mover in ("white", "black"):
                return mover
        except (AttributeError, ValueError, TypeError):
            logger.warning("Cannot read the stored mover. Using the ply number.")
    return "white" if ply % 2 == 1 else "black"


def find_weakest_opening_move(
    conn: sqlite3.Connection,
    board: chess.Board,
    user_color: Side,
    *,
    user_id: str | None = None,
) -> OpeningWeaknessPick | None:
    """Deterministically steer an opening-book position into the user's worst Win%-loss line.

    Returns None when the position is out of book or no user opening leak matches the current EPD.
    """
    if not is_opening_book_position(board):
        return None

    scope_g, params_g = _user_scope_clause("g", user_id)
    scope_cm, params_cm = _user_scope_clause("cm", user_id)
    rows = conn.execute(
        adapt_query(
            f"""
            SELECT
                g.game_id,
                g.opening_eco,
                g.opening_name,
                g.user_color,
                g.pgn,
                cm.ply,
                cm.win_pct_drop,
                cm.dossier_json
            FROM critical_moments cm
            JOIN games g ON g.game_id = cm.game_id
            WHERE cm.win_pct_drop > 0
              AND {scope_g}
              AND g.is_ephemeral = 0
              AND g.is_seed = 0
              AND {scope_cm}
              AND cm.is_ephemeral = 0
              AND cm.is_seed = 0
            ORDER BY g.created_at DESC, cm.ply ASC
            """
        ),
        [*params_g, *params_cm],
    ).fetchall()

    if not rows:
        return None

    agg_loss: dict[tuple[str, str | None], float] = defaultdict(float)
    agg_count: dict[tuple[str, str | None], int] = defaultdict(int)
    agg_pgns: dict[tuple[str, str | None], list[str]] = defaultdict(list)
    seen_pgn_keys: set[tuple[str, str | None, str]] = set()

    for row in rows:
        ply = int(row["ply"])
        row_user_color = row["user_color"]
        mover = _resolve_moment_mover(row["dossier_json"], ply)

        if row_user_color in ("white", "black"):
            if row_user_color != user_color or mover != user_color:
                continue
        elif mover != user_color:
            continue

        opening_name = (str(row["opening_name"] or "").strip())
        opening_eco = (str(row["opening_eco"] or "").strip().upper()) or None
        if not opening_name and not opening_eco:
            continue
        drop = max(0.0, float(row["win_pct_drop"] or 0.0))
        key = (opening_name, opening_eco)
        agg_loss[key] += drop
        agg_count[key] += 1

        game_id = str(row["game_id"])
        dedupe_key = (opening_name, opening_eco, game_id)
        if dedupe_key not in seen_pgn_keys:
            seen_pgn_keys.add(dedupe_key)
            agg_pgns[key].append(str(row["pgn"] or ""))

    if not agg_loss:
        return None

    ranked = sorted(
        agg_loss.items(),
        key=lambda item: (-item[1], -agg_count[item[0]], item[0][0], item[0][1] or ""),
    )

    prefix_index = _get_opening_prefix_index()
    current_epd = board.epd()

    for (opening_name, opening_eco), total_loss in ranked:
        display_name = opening_name or opening_eco or "Weak Opening"
        name_key = opening_name.lower()

        # 1. Exact ECO opening-name match (transposition-safe via EPD)
        if name_key and name_key in prefix_index.by_name:
            pick = _pick_first_legal_uci(board, prefix_index.by_name[name_key].get(current_epd))
            if pick is not None:
                return OpeningWeaknessPick(
                    move_uci=pick,
                    opening_name=display_name,
                    opening_eco=opening_eco,
                    total_win_pct_lost=round(total_loss, 4),
                )

        # 2. Exact book-ply moves from the user's own worst games in that opening
        pgn_edges = _extract_book_transitions_from_pgns(agg_pgns.get((opening_name, opening_eco), []))
        pick = _pick_first_legal_uci(board, pgn_edges.get(current_epd))
        if pick is not None:
            return OpeningWeaknessPick(
                move_uci=pick,
                opening_name=display_name,
                opening_eco=opening_eco,
                total_win_pct_lost=round(total_loss, 4),
            )

        # 3. Broader ECO code match across book lines
        if opening_eco and opening_eco in prefix_index.by_eco:
            pick = _pick_first_legal_uci(board, prefix_index.by_eco[opening_eco].get(current_epd))
            if pick is not None:
                return OpeningWeaknessPick(
                    move_uci=pick,
                    opening_name=display_name,
                    opening_eco=opening_eco,
                    total_win_pct_lost=round(total_loss, 4),
                )

    return None


def _side_cap(color: chess.Color) -> str:
    return "White" if color == chess.WHITE else "Black"


def _build_refutation_threat_sentence(
    board_after: chess.Board,
    played_san: str,
    ref_move_uci: str,
) -> tuple[str | None, str | None]:
    """Build one verified plain-English threat sentence for Stockfish's top reply on board_after."""
    try:
        ref_move = chess.Move.from_uci(ref_move_uci)
    except ValueError:
        return None, None
    if ref_move not in board_after.legal_moves:
        return None, None

    ref_san = board_after.san(ref_move)
    opp_name = _side_cap(board_after.turn)
    to_name = chess.square_name(ref_move.to_square)

    if board_after.is_en_passant(ref_move):
        sentence = f"After {played_san}, {opp_name} can capture en passant with {ref_san}."
    elif board_after.is_capture(ref_move):
        captured = board_after.piece_at(ref_move.to_square)
        cap_name = chess.piece_name(captured.piece_type) if captured else "piece"
        sentence = (
            f"After {played_san}, {opp_name} can play {ref_san}, "
            f"capturing your {cap_name} on {to_name}."
        )
    elif board_after.gives_check(ref_move):
        sentence = f"After {played_san}, {opp_name} has the forcing check {ref_san}."
    else:
        sentence = f"After {played_san}, {opp_name}'s strongest reply is {ref_san}."
    return sentence, ref_san


def build_spot64_frames(
    *,
    board_before: chess.Board,
    played_move: chess.Move,
    best_move: chess.Move,
    win_pct_before: float,
    win_pct_after: float,
    label: MoveLabel,
    eval_before: PositionAnalysis,
    eval_after: PositionAnalysis,
) -> tuple[list[Spot64Frame], PositionDossier, str | None, list[BoardArrow]]:
    """Build up to 12 urgency-ranked, pre-verified Layer 3 factual sentences (IDs 0..11)."""
    dossier = build_position_dossier(
        board_before=board_before,
        played_move=played_move,
        best_move=best_move,
        ply=max(1, board_before.ply() + 1),
        win_pct_before=win_pct_before,
        win_pct_after=win_pct_after,
        label=label,
        eval_before=eval_before,
        eval_after=eval_after,
        maia_client=None,
    )

    board_after = board_before.copy(stack=False)
    board_after.push(played_move)
    played_san = dossier.played_san
    best_san = dossier.best_san

    raw_candidates: list[tuple[str, str, Literal["before", "after"]]] = []
    seen_texts: set[str] = set()

    def _add(category: str, text: str, board_state: Literal["before", "after"] = "after") -> None:
        cleaned = " ".join(text.strip().split())
        if not cleaned:
            return
        key = cleaned.lower()
        if key in seen_texts:
            return
        seen_texts.add(key)
        raw_candidates.append((category, cleaned, board_state))

    # 1. Forced mate / missed mate motifs (highest urgency)
    for motif in dossier.tactical_motifs:
        if motif.name in ("missed_mate", "back_rank_mate", "smothered_mate"):
            _add(motif.name, motif.description_fact, "after")

    # 2. Hanging piece motifs created by the user's blunder
    for motif in dossier.tactical_motifs:
        if motif.name == "hanging_piece":
            _add(motif.name, motif.description_fact, "after")

    # 3. Direct refutation move from Stockfish on board_after
    refutation_san: str | None = None
    arrows: list[BoardArrow] = []
    if eval_after.lines and eval_after.lines[0].pv:
        first_ref_uci = eval_after.lines[0].pv[0]
        ref_sentence, refutation_san = _build_refutation_threat_sentence(
            board_after, played_san, first_ref_uci
        )
        if ref_sentence:
            _add("refutation_threat", ref_sentence, "after")
        try:
            ref_move_obj = chess.Move.from_uci(first_ref_uci)
            if ref_move_obj in board_after.legal_moves and ref_move_obj.from_square != ref_move_obj.to_square:
                arrows.append(
                    BoardArrow(
                        from_sq=chess.square_name(ref_move_obj.from_square),
                        to_sq=chess.square_name(ref_move_obj.to_square),
                        color="red",
                        board_state="after",
                    )
                )
        except ValueError:
            logger.warning("Omitted an invalid reply from the take-back arrows.")

    if best_move != played_move and best_move.from_square != best_move.to_square:
        arrows.append(
            BoardArrow(
                from_sq=chess.square_name(best_move.from_square),
                to_sq=chess.square_name(best_move.to_square),
                color="green",
                board_state="before",
            )
        )

    # 4. Remaining concrete tactical motifs
    for motif in dossier.tactical_motifs:
        if motif.name not in ("missed_mate", "back_rank_mate", "smothered_mate", "hanging_piece"):
            _add(motif.name, motif.description_fact, "after")

    # 5. Multi-ply refutation sequence summary (up to 4 plies)
    if dossier.refutation_lines and len(dossier.refutation_lines[0].pv_san) >= 2:
        pv_preview = " ".join(dossier.refutation_lines[0].pv_san[:4])
        _add("refutation_line", f"Top continuation after {played_san}: {pv_preview}.", "after")

    # 6. Contested/pinned squares not already covered
    for tension in dossier.contested_squares:
        if tension.is_hanging:
            pinned_note = (
                f" Pinned non-recapturer: {', '.join(tension.pinned_non_recapturers)}."
                if tension.pinned_non_recapturers
                else ""
            )
            _add(
                "square_tension",
                f"On {tension.square}, the {tension.occupant} faces "
                f"{len(tension.attackers)} attacker(s) vs {len(tension.defenders)} legal defender(s) "
                f"(SEE {tension.see_cp:+d} cp).{pinned_note}",
                "after",
            )

    # 7. Verified negative spatial facts (luft, blocked diagonals, absolute pins)
    for spatial_fact in dossier.negative_spatial_facts:
        _add("spatial_fact", spatial_fact, "after")

    # 8. Sign-Agreement-filtered positional shifts
    for factor in dossier.positional_factors:
        _add(f"positional:{factor.name}", factor.description_fact, "after")

    # 9. Objective Win% drop summary
    _add(
        "win_pct_drop",
        f"{played_san} drops your winning chances from {dossier.win_pct_before:.1f}% "
        f"to {dossier.win_pct_after:.1f}% (-{dossier.win_pct_drop:.1f}%).",
        "after",
    )

    # 10. Lower-priority best-move comparison (kept available without spoiling frame 0/1)
    if best_move != played_move:
        _add(
            "better_alternative",
            f"Before {played_san}, {best_san} kept your winning chances near {dossier.win_pct_before:.1f}%.",
            "before",
        )

    frames = [
        Spot64Frame(
            frame_id=idx,
            category=cat,
            text=text,
            board_state=bstate,
        )
        for idx, (cat, text, bstate) in enumerate(raw_candidates[:MAX_SPOT64_FRAMES])
    ]
    return frames, dossier, refutation_san, arrows


def _game_termination_status(board: chess.Board) -> tuple[bool, str, str | None]:
    if board.is_checkmate():
        result = "0-1" if board.turn == chess.WHITE else "1-0"
        return True, result, "Checkmate"
    if board.is_stalemate():
        return True, "1/2-1/2", "Stalemate"
    if board.is_insufficient_material():
        return True, "1/2-1/2", "Insufficient material"
    if board.can_claim_fifty_moves() or board.is_seventyfive_moves():
        return True, "1/2-1/2", "Fifty-move rule"
    if board.can_claim_threefold_repetition() or board.is_fivefold_repetition():
        return True, "1/2-1/2", "Threefold repetition"
    return False, "*", None


def _build_pgn(
    *,
    moves_uci: list[str],
    user_color: Side,
    bot_elo: int,
    result: str,
    opening_eco: str | None = None,
    opening_name: str | None = None,
    initial_fen: str | None = None,
) -> tuple[str, list[str]]:
    """Build clean PGN text and SAN move list from a legal UCI move sequence."""
    game = chess.pgn.Game()
    if initial_fen:
        game.setup(initial_fen)
    game.headers["Event"] = f"{APP_NAME} Live Sparring"
    game.headers["Site"] = "Local"
    game.headers["White"] = "You" if user_color == "white" else f"{APP_NAME} ({bot_elo})"
    game.headers["Black"] = f"{APP_NAME} ({bot_elo})" if user_color == "white" else "You"
    game.headers["Result"] = result
    if opening_eco:
        game.headers["ECO"] = opening_eco
    if opening_name:
        game.headers["Opening"] = opening_name

    board = game.board()
    node: chess.pgn.GameNode = game
    moves_san: list[str] = []
    for uci in moves_uci:
        move = chess.Move.from_uci(uci)
        if move not in board.legal_moves:
            raise InvalidMoveError("Cannot record an illegal move in the match history.")
        moves_san.append(board.san(move))
        board.push(move)
        node = node.add_variation(move)

    exporter = chess.pgn.StringExporter(headers=True, variations=False, comments=False)
    return game.accept(exporter).strip(), moves_san


def _replay_or_validate_board(fen: str, moves_uci: list[str]) -> tuple[chess.Board, list[str]]:
    validated_fen_board = validate_fen(fen)
    if not moves_uci:
        return validated_fen_board, []

    board = chess.Board()
    clean_moves: list[str] = []
    for raw_uci in moves_uci:
        mv = validate_move(board, raw_uci)
        board.push(mv)
        clean_moves.append(mv.uci())

    # Compare piece placement + turn + castling + ep to stay tolerant of move-counter formatting
    if board.epd() != validated_fen_board.epd():
        raise InvalidPositionError(
            "Submitted moves_uci history does not match the current board FEN."
        )
    return board, clean_moves


def _choose_bot_move(
    *,
    board: chess.Board,
    db_path: Path,
    user_color: Side,
    bot_elo: int,
    user_elo: int,
    target_weakest_openings: bool,
    maia_client: MaiaClient | None,
    stockfish_pool: StockfishPool,
    coach: CoachRegistryEntry,
    user_id: str | None = None,
) -> tuple[chess.Move, SparringMoveSource, str | None, str | None]:
    """Select the bot's reply: weak-opening book -> Maia-3 (T=0.8, TopP=0.95) -> Stockfish fallback."""
    if target_weakest_openings and is_opening_book_position(board):
        with closing(get_connection(db_path)) as conn:
            pick = find_weakest_opening_move(conn, board, user_color, user_id=user_id)
        if pick is not None:
            move = validate_move(board, pick.move_uci)
            return move, "opening_book_weakness", pick.opening_name, pick.opening_eco

    if coach.engine_config.engine_type == "maia" and maia_client is not None:
        maia_uci = maia_client.play_move(
            board,
            self_elo=bot_elo,
            oppo_elo=user_elo,
            temperature=coach.engine_config.temperature,
            top_p=coach.engine_config.top_p,
        )
        if maia_uci is not None:
            try:
                return validate_move(board, maia_uci), "maia3", None, None
            except InvalidMoveError:
                logger.warning("Maia returned an illegal move. Asking Stockfish for a legal reply.")

    sf_uci = stockfish_pool.play_limited_move(board.fen(), bot_elo)
    if sf_uci is not None:
        return validate_move(board, sf_uci), "stockfish_fallback", None, None

    raise InvalidPositionError("No engine reply was available. Retry the move when the engine is ready.")


def start_sparring_session(
    payload: SparringStartRequest,
    *,
    db_path: Path,
    stockfish_pool: StockfishPool,
    maia_client: MaiaClient | None,
    user_id: str | None = None,
) -> SparringStartResponse:
    """Initialize a new sparring game and play White's first move if the user chose Black."""
    coach = active_coach(payload.coach_id or "maia_bot")
    with closing(get_connection(db_path)) as conn:
        settings = get_user_settings(conn, user_id=user_id)
        user_elo = int(settings["user_elo"])
        preview_pick = (
            find_weakest_opening_move(conn, chess.Board(), payload.user_color, user_id=user_id)
            if payload.target_weakest_openings
            else None
        )

    board = chess.Board()
    moves_uci: list[str] = []
    bot_move_uci: str | None = None
    bot_move_san: str | None = None
    bot_move_source: SparringMoveSource | None = None
    targeted_name = preview_pick.opening_name if preview_pick else None
    targeted_eco = preview_pick.opening_eco if preview_pick else None

    if payload.user_color == "black":
        if payload.bot_move_uci is not None and payload.bot_move_source is None:
            raise InvalidMoveError("bot_move_source is required when bot_move_uci is provided.")
        weakness_pick = None
        if payload.target_weakest_openings and is_opening_book_position(board):
            with closing(get_connection(db_path)) as conn:
                weakness_pick = find_weakest_opening_move(conn, board, payload.user_color, user_id=user_id)

        if weakness_pick is not None:
            bot_move = validate_move(board, weakness_pick.move_uci)
            bot_move_uci = bot_move.uci()
            bot_move_san = board.san(bot_move)
            bot_move_source = "opening_book_weakness"
            targeted_name = weakness_pick.opening_name
            targeted_eco = weakness_pick.opening_eco
            board.push(bot_move)
            moves_uci.append(bot_move_uci)
        elif payload.bot_move_uci is not None:
            bot_move = validate_move(board, payload.bot_move_uci)
            bot_move_uci = bot_move.uci()
            bot_move_san = board.san(bot_move)
            bot_move_source = payload.bot_move_source
            board.push(bot_move)
            moves_uci.append(bot_move_uci)
        elif payload.defer_bot_move:
            opening_wait = identify_opening(board)
            pgn_wait, san_wait = _build_pgn(
                moves_uci=moves_uci,
                user_color=payload.user_color,
                bot_elo=payload.bot_elo,
                result="*",
                opening_eco=opening_wait.eco if opening_wait else None,
                opening_name=opening_wait.name if opening_wait else None,
            )
            return SparringStartResponse(
                session_id=uuid.uuid4().hex,
                user_color=payload.user_color,
                bot_elo=payload.bot_elo,
                target_weakest_openings=payload.target_weakest_openings,
                live_take_back_coach=payload.live_take_back_coach,
                fen=board.fen(),
                turn="white" if board.turn == chess.WHITE else "black",
                moves_uci=moves_uci,
                moves_san=san_wait,
                pgn=pgn_wait,
                awaiting_client_reply=True,
                targeted_opening_name=targeted_name,
                targeted_opening_eco=targeted_eco,
                opening_name=opening_wait.name if opening_wait else None,
                opening_eco=opening_wait.eco if opening_wait else None,
                is_book_position=is_opening_book_position(board),
                game_over=False,
                result="*",
                termination=None,
            )
        else:
            bot_move, source, pick_name, pick_eco = _choose_bot_move(
                board=board,
                db_path=db_path,
                user_color=payload.user_color,
                bot_elo=payload.bot_elo,
                user_elo=user_elo,
                target_weakest_openings=payload.target_weakest_openings,
                maia_client=maia_client,
                stockfish_pool=stockfish_pool,
                coach=coach,
                user_id=user_id,
            )
            bot_move_uci = bot_move.uci()
            bot_move_san = board.san(bot_move)
            bot_move_source = source
            if pick_name:
                targeted_name = pick_name
                targeted_eco = pick_eco
            board.push(bot_move)
            moves_uci.append(bot_move_uci)

    opening = identify_opening(board)
    game_over, result, termination = _game_termination_status(board)
    pgn, moves_san = _build_pgn(
        moves_uci=moves_uci,
        user_color=payload.user_color,
        bot_elo=payload.bot_elo,
        result=result,
        opening_eco=opening.eco if opening else None,
        opening_name=opening.name if opening else None,
    )

    return SparringStartResponse(
        session_id=uuid.uuid4().hex,
        user_color=payload.user_color,
        bot_elo=payload.bot_elo,
        target_weakest_openings=payload.target_weakest_openings,
        live_take_back_coach=payload.live_take_back_coach,
        fen=board.fen(),
        turn="white" if board.turn == chess.WHITE else "black",
        moves_uci=moves_uci,
        moves_san=moves_san,
        pgn=pgn,
        bot_move_uci=bot_move_uci,
        bot_move_san=bot_move_san,
        bot_move_source=bot_move_source,
        targeted_opening_name=targeted_name,
        targeted_opening_eco=targeted_eco,
        opening_name=opening.name if opening else None,
        opening_eco=opening.eco if opening else None,
        is_book_position=is_opening_book_position(board),
        game_over=game_over,
        result=result,
        termination=termination,
    )


def handle_sparring_move(
    payload: SparringMoveRequest,
    *,
    db_path: Path,
    stockfish_pool: StockfishPool,
    maia_client: MaiaClient | None,
    genai_client: Any | None = None,
    take_back_depth: int = TAKE_BACK_CHECK_DEPTH,
    spot64_timeout_seconds: float = SPOT64_TIMEOUT_SECONDS,
    user_id: str | None = None,
) -> SparringMoveResponse:
    """Validate a user move, run optional fast take-back check with Spot64 hints, and reply."""
    coach = active_coach(payload.coach_id or "maia_bot")
    board_before, prior_moves_uci = _replay_or_validate_board(payload.fen, payload.moves_uci)
    expected_turn = chess.WHITE if payload.user_color == "white" else chess.BLACK
    if board_before.turn != expected_turn:
        raise InvalidMoveError("It is not your turn to move.")

    user_move = validate_move(board_before, payload.move_uci)
    user_move_san = board_before.san(user_move)
    user_move_uci = user_move.uci()
    fen_before = board_before.fen()
    initial_fen = fen_before if not prior_moves_uci and fen_before != chess.STARTING_FEN else None

    # Preserve move history stack so threefold repetition and 50-move draws evaluate accurately.
    board_after_user = board_before.copy(stack=True)
    board_after_user.push(user_move)
    fen_after_user = board_after_user.fen()
    moves_after_user = [*prior_moves_uci, user_move_uci]

    # If the user just ended the game (checkmate/stalemate/draw), return immediately.
    user_game_over, user_result, user_termination = _game_termination_status(board_after_user)
    if user_game_over:
        opening_end = identify_opening(board_after_user)
        pgn_end, san_end = _build_pgn(
            moves_uci=moves_after_user,
            initial_fen=initial_fen,
            user_color=payload.user_color,
            bot_elo=payload.bot_elo,
            result=user_result,
            opening_eco=opening_end.eco if opening_end else None,
            opening_name=opening_end.name if opening_end else None,
        )
        return SparringMoveResponse(
            fen_before=fen_before,
            fen_after_user=fen_after_user,
            fen=fen_after_user,
            turn="white" if board_after_user.turn == chess.WHITE else "black",
            user_move_uci=user_move_uci,
            user_move_san=user_move_san,
            take_back_triggered=False,
            moves_uci=moves_after_user,
            moves_san=san_end,
            pgn=pgn_end,
            opening_name=opening_end.name if opening_end else None,
            opening_eco=opening_end.eco if opening_end else None,
            is_book_position=is_opening_book_position(board_after_user),
            game_over=True,
            result=user_result,
            termination=user_termination,
        )

    user_win_pct_drop: float | None = None
    user_move_label: MoveLabel | None = None

    # Live Take-Back Coach: fast Stockfish 19 check pausing on >= 10% Win% drops
    if payload.live_take_back_coach and not payload.allow_blunder:
        check_profile = AnalysisProfile.fast_pass(
            depth=take_back_depth,
            hash_mb=stockfish_pool.hash_mb,
        )
        eval_before = stockfish_pool.analyze_position(fen_before, check_profile)
        eval_after = stockfish_pool.analyze_position(fen_after_user, check_profile)
        classification = classify_move(board_before, user_move, eval_before, eval_after)
        user_win_pct_drop = round(classification.win_pct_loss, 4)
        user_move_label = classification.label

        if classification.win_pct_loss >= TAKE_BACK_WIN_PCT_THRESHOLD:
            if not eval_before.lines or not eval_before.lines[0].pv:
                raise InvalidPositionError("Stockfish did not return a move for the take-back hint.")
            best_move = validate_move(board_before, eval_before.lines[0].pv[0])

            frames, _dossier, refutation_san, arrows = build_spot64_frames(
                board_before=board_before,
                played_move=user_move,
                best_move=best_move,
                win_pct_before=classification.win_pct_before,
                win_pct_after=classification.win_pct_after,
                label=classification.label,
                eval_before=eval_before,
                eval_after=eval_after,
            )
            # Keep deterministic hints when persona AI is disabled or token-capped.
            if payload.zero_personality or payload.token_cap is not None or (payload.coach_id is not None and not coach.is_ai_persona):
                selected_ids = list(range(min(2, len(frames))))
                selected_frames = [frames[i] for i in selected_ids]
                source, fallback_reason, model_name = "deterministic_fallback", "local_only", DETERMINISTIC_SPOT64_MODEL
            else:
                selected_ids, selected_frames, source, fallback_reason, model_name = select_spot64_frames(
                    frames,
                    played_san=user_move_san,
                    win_pct_drop=classification.win_pct_loss,
                    db_path=db_path,
                    client=genai_client,
                    timeout_seconds=spot64_timeout_seconds,
                    user_id=user_id,
                )
            hint = Spot64Hint(
                selected_frame_ids=selected_ids,
                selected_frames=selected_frames,
                candidate_frames_count=len(frames),
                selection_source=source,
                fallback_reason=fallback_reason,
                model_name=model_name,
                played_san=user_move_san,
                best_move_uci=best_move.uci(),
                best_move_san=board_before.san(best_move),
                win_pct_before=round(classification.win_pct_before, 4),
                win_pct_after=round(classification.win_pct_after, 4),
                win_pct_drop=round(classification.win_pct_loss, 4),
                refutation_san=refutation_san,
                arrows=arrows,
            )
            opening_pause = identify_opening(board_after_user)
            pgn_pause, san_pause = _build_pgn(
                moves_uci=moves_after_user,
                initial_fen=initial_fen,
                user_color=payload.user_color,
                bot_elo=payload.bot_elo,
                result="*",
                opening_eco=opening_pause.eco if opening_pause else None,
                opening_name=opening_pause.name if opening_pause else None,
            )
            return SparringMoveResponse(
                fen_before=fen_before,
                fen_after_user=fen_after_user,
                fen=fen_after_user,
                turn="white" if board_after_user.turn == chess.WHITE else "black",
                user_move_uci=user_move_uci,
                user_move_san=user_move_san,
                take_back_triggered=True,
                take_back_hint=hint,
                user_win_pct_drop=user_win_pct_drop,
                user_move_label=user_move_label,
                moves_uci=moves_after_user,
                moves_san=san_pause,
                pgn=pgn_pause,
                opening_name=opening_pause.name if opening_pause else None,
                opening_eco=opening_pause.eco if opening_pause else None,
                is_book_position=is_opening_book_position(board_after_user),
                game_over=False,
                result="*",
            )

    if payload.bot_move_uci is not None and payload.bot_move_source is None:
        raise InvalidMoveError("bot_move_source is required when bot_move_uci is provided.")

    weakness_pick = None
    if payload.target_weakest_openings and is_opening_book_position(board_after_user):
        with closing(get_connection(db_path)) as conn:
            weakness_pick = find_weakest_opening_move(conn, board_after_user, payload.user_color, user_id=user_id)

    targeted_name: str | None = None
    targeted_eco: str | None = None
    if weakness_pick is not None:
        bot_move = validate_move(board_after_user, weakness_pick.move_uci)
        bot_source: SparringMoveSource = "opening_book_weakness"
        targeted_name = weakness_pick.opening_name
        targeted_eco = weakness_pick.opening_eco
    elif payload.bot_move_uci is not None:
        bot_move = validate_move(board_after_user, payload.bot_move_uci)
        assert payload.bot_move_source is not None
        bot_source = payload.bot_move_source
    elif payload.defer_bot_move:
        opening_wait = identify_opening(board_after_user)
        pgn_wait, san_wait = _build_pgn(
            moves_uci=moves_after_user,
            initial_fen=initial_fen,
            user_color=payload.user_color,
            bot_elo=payload.bot_elo,
            result="*",
            opening_eco=opening_wait.eco if opening_wait else None,
            opening_name=opening_wait.name if opening_wait else None,
        )
        return SparringMoveResponse(
            fen_before=fen_before,
            fen_after_user=fen_after_user,
            fen=fen_after_user,
            turn="white" if board_after_user.turn == chess.WHITE else "black",
            user_move_uci=user_move_uci,
            user_move_san=user_move_san,
            take_back_triggered=False,
            awaiting_client_reply=True,
            user_win_pct_drop=user_win_pct_drop,
            user_move_label=user_move_label,
            moves_uci=moves_after_user,
            moves_san=san_wait,
            pgn=pgn_wait,
            opening_name=opening_wait.name if opening_wait else None,
            opening_eco=opening_wait.eco if opening_wait else None,
            is_book_position=is_opening_book_position(board_after_user),
            game_over=False,
            result="*",
        )
    else:
        with closing(get_connection(db_path)) as conn:
            user_elo = int(get_user_settings(conn, user_id=user_id)["user_elo"])

        bot_move, bot_source, targeted_name, targeted_eco = _choose_bot_move(
            board=board_after_user,
            db_path=db_path,
            user_color=payload.user_color,
            bot_elo=payload.bot_elo,
            user_elo=user_elo,
            target_weakest_openings=payload.target_weakest_openings,
            maia_client=maia_client,
            stockfish_pool=stockfish_pool,
            coach=coach,
            user_id=user_id,
        )
    bot_move_uci = bot_move.uci()
    bot_move_san = board_after_user.san(bot_move)

    # Preserve move history stack so threefold repetition and 50-move draws evaluate accurately.
    board_final = board_after_user.copy(stack=True)
    board_final.push(bot_move)
    moves_final = [*moves_after_user, bot_move_uci]

    opening_final = identify_opening(board_final)
    game_over, result, termination = _game_termination_status(board_final)
    pgn_final, san_final = _build_pgn(
        moves_uci=moves_final,
        initial_fen=initial_fen,
        user_color=payload.user_color,
        bot_elo=payload.bot_elo,
        result=result,
        opening_eco=opening_final.eco if opening_final else None,
        opening_name=opening_final.name if opening_final else None,
    )

    return SparringMoveResponse(
        fen_before=fen_before,
        fen_after_user=fen_after_user,
        fen=board_final.fen(),
        turn="white" if board_final.turn == chess.WHITE else "black",
        user_move_uci=user_move_uci,
        user_move_san=user_move_san,
        take_back_triggered=False,
        user_win_pct_drop=user_win_pct_drop,
        user_move_label=user_move_label,
        bot_move_uci=bot_move_uci,
        bot_move_san=bot_move_san,
        bot_move_source=bot_source,
        targeted_opening_name=targeted_name,
        targeted_opening_eco=targeted_eco,
        moves_uci=moves_final,
        moves_san=san_final,
        pgn=pgn_final,
        opening_name=opening_final.name if opening_final else None,
        opening_eco=opening_final.eco if opening_final else None,
        is_book_position=is_opening_book_position(board_final),
        game_over=game_over,
        result=result,
        termination=termination,
    )
