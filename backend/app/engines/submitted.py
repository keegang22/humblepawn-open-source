"""Browser-evaluated candidate lines standing in for the native pool (ENGINE_EXECUTION_MODE=client_wasm).

Every submitted line is replayed for legality. Nothing here is written to the shared
engine cache, so one visitor's numbers can never reach another account.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import chess
import chess.engine

from backend.app.engines.stockfish_pool import (
    DEFAULT_HASH_MB,
    InvalidMoveError,
    InvalidPositionError,
    StockfishPool,
    compute_config_hash,
    validate_fen,
    validate_move,
)
from backend.app.schemas import AnalysisProfile, BrowserEvaluation, PositionAnalysis

BROWSER_ENGINE_VERSION = "Stockfish 19 (browser)"
BROWSER_ENGINE_SHA256 = "client-submitted"


class NativeEngineUnavailable(RuntimeError):
    """This server has no native engine; the requested feature needs one."""


class NoNativeEngine:
    """Keeps a browser-engine deployment bootable without a Stockfish binary."""

    engine_version = "unavailable"
    engine_sha256 = ""
    hash_mb = DEFAULT_HASH_MB
    pool_size = 0
    cache_hits = 0
    cache_misses = 0
    _started = False
    _closed = False

    def start(self) -> None:
        return None

    def close(self) -> None:
        return None

    def _unavailable(self, *args: Any, **kwargs: Any) -> Any:
        raise NativeEngineUnavailable("This feature needs a server engine, which this deployment does not run.")

    analyze_position = analyze_positions = analyze_game_position = play_limited_move = _unavailable


class SubmittedEvaluations:
    """The subset of StockfishPool that the analysis and take-back pipelines call."""

    engine_version = BROWSER_ENGINE_VERSION
    engine_sha256 = BROWSER_ENGINE_SHA256
    hash_mb = DEFAULT_HASH_MB
    cache_hits = 0
    cache_misses = 0

    def __init__(self, evaluations: Sequence[BrowserEvaluation]) -> None:
        self._by_position = {}
        for item in evaluations:
            board = validate_fen(item.fen)
            self._by_position[board.epd()] = self._lines(board, item)

    @staticmethod
    def _lines(board: chess.Board, item: BrowserEvaluation) -> list:
        lines = []
        first_moves: set[str] = set()
        for rank, line in enumerate(sorted(item.lines, key=lambda entry: entry.multipv), start=1):
            if line.multipv != rank or (line.cp is None) == (line.mate is None):
                raise InvalidPositionError("Submitted lines need consecutive ranks and exactly one score.")
            cursor = board.copy(stack=False)
            moves = []
            for uci in line.pv:
                move = validate_move(cursor, uci)
                cursor.push(move)
                moves.append(move)
            if moves[0].uci() in first_moves:
                raise InvalidMoveError("Submitted lines repeat a first move.")
            first_moves.add(moves[0].uci())
            score = chess.engine.Mate(line.mate) if line.mate is not None else chess.engine.Cp(line.cp)
            info: dict[str, Any] = {
                "score": chess.engine.PovScore(score, board.turn), "pv": moves,
                "depth": line.depth, "multipv": rank,
            }
            if line.wdl is not None:
                if sum(line.wdl) != 1000:
                    raise InvalidPositionError("Win, draw and loss must total 1000.")
                info["wdl"] = chess.engine.PovWdl(chess.engine.Wdl(*line.wdl), board.turn)
            lines.append(StockfishPool._parse_info(rank, info, board))
        return lines

    def analyze_position(
        self, fen: str, profile: AnalysisProfile | None = None, **_: Any,
    ) -> PositionAnalysis:
        active = profile or AnalysisProfile.fast_pass(hash_mb=self.hash_mb)
        board = validate_fen(fen)
        config = compute_config_hash(active)
        if board.is_game_over(claim_draw=False):
            return StockfishPool._build_terminal_analysis(self, board, active, config)
        lines = self._by_position.get(board.epd())
        if not lines:
            raise InvalidPositionError("An evaluation for one position is missing. Analyze again.")
        chosen = lines[: active.multipv]
        return PositionAnalysis(
            fen=board.fen(), profile_name=active.name, engine_version=self.engine_version,
            engine_sha256=self.engine_sha256, config_hash=config,
            depth_reached=chosen[0].depth, lines=chosen, cached=False,
        )

    def analyze_positions(
        self, fens: Sequence[str], profile: AnalysisProfile | None = None, *,
        progress_callback: Callable[[int, int], None] | None = None, **_: Any,
    ) -> list[PositionAnalysis]:
        results = []
        for index, fen in enumerate(fens, start=1):
            results.append(self.analyze_position(fen, profile))
            if progress_callback is not None:
                progress_callback(index, len(fens))
        return results

    def play_limited_move(self, fen: str, target_elo: int, **_: Any) -> None:
        return None
