"""Hosted Maia-3 analysis and sparring via local CPU inference."""

from __future__ import annotations

import logging
import math
import os
import random
import sys
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import chess

from backend.app.analysis.openings import is_opening_book_position
from backend.app.engines.maia_policy import HISTORY_FRAMES, HostedMaiaPolicyV1
from backend.app.engines.stockfish_pool import InvalidPositionError, validate_fen

logger = logging.getLogger(__name__)

DEFAULT_MAIA_MODEL = "maia3-5m"
DEFAULT_MAIA_MULTIPV = 5
DEFAULT_MAIA_ELO = 1500
DEFAULT_MAIA_TIMEOUT_SECONDS = 15.0
MIN_MAIA_ELO = 0
# Maia-3's tested upper limit; above this the model has no calibrated
# behavior and would silently extrapolate, so clamp engine-boundary Elo here.
MAX_MAIA_ELO = 2600
MIN_MAIA_MULTIPV = 1
MAX_MAIA_MULTIPV = 20


@dataclass(frozen=True, slots=True)
class MaiaMovePrediction:
    """Single ranked candidate move emitted by Maia-3."""

    rank: int
    uci: str
    san: str
    probability: float | None = None
    wdl_pov: tuple[int, int, int] | None = None


@dataclass(frozen=True, slots=True)
class MaiaAnalysis:
    """Calibrated human move predictions returned by Maia-3 for a non-book position."""

    fen: str
    self_elo: int
    oppo_elo: int
    model_name: str
    top_moves: list[MaiaMovePrediction] = field(default_factory=list)
    move_probabilities: dict[str, float] = field(default_factory=dict)
    checkpoint_sha256: str | None = None
    history_frames_used: int | None = None

    @property
    def best_move(self) -> MaiaMovePrediction | None:
        return self.top_moves[0] if self.top_moves else None

    def probability_of(self, uci: str) -> float | None:
        """Return exact Maia-3 policy probability in [0.0, 1.0] for a legal UCI move."""
        if uci in self.move_probabilities:
            return self.move_probabilities[uci]
        for pred in self.top_moves:
            if pred.uci == uci:
                return pred.probability
        return None


def _env_maia_enabled() -> bool:
    raw = os.getenv("MAIA_ENABLED", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _clamp_elo(value: int | None) -> int:
    elo = DEFAULT_MAIA_ELO if value is None else int(value)
    return max(MIN_MAIA_ELO, min(MAX_MAIA_ELO, elo))


def _clamp_multipv(value: int) -> int:
    return max(MIN_MAIA_MULTIPV, min(MAX_MAIA_MULTIPV, int(value)))


def resolve_maia_binary(executable_path: Path | str | None = None) -> Path:
    """Legacy installation diagnostic only. Hosted inference never calls this helper."""
    if executable_path is not None:
        candidate = Path(executable_path)
        if candidate.is_file():
            return candidate
        raise FileNotFoundError(f"maia3-uci executable not found at: {candidate}")

    scripts_dir = Path(sys.executable).parent
    candidates = (
        (scripts_dir / "maia3-uci.exe", scripts_dir / "maia3-uci")
        if os.name == "nt"
        else (scripts_dir / "maia3-uci", scripts_dir / "maia3-uci.exe")
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate

    raise FileNotFoundError(
        f"maia3-uci executable not found in {scripts_dir}"
    )


class MaiaClient:
    """Serialized hosted policy inference. No executable or network fallback."""

    def __init__(
        self,
        *,
        executable_path: Path | str | None = None,
        model_name: str = DEFAULT_MAIA_MODEL,
        multipv: int = DEFAULT_MAIA_MULTIPV,
        timeout_seconds: float = DEFAULT_MAIA_TIMEOUT_SECONDS,
        enabled: bool | None = None,
        local_files_only: bool = True,
        include_policy_probs: bool = True,
    ) -> None:
        self.model_name = model_name
        self.multipv = _clamp_multipv(multipv)
        self.timeout_seconds = float(timeout_seconds)
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError("Invalid Maia timeout")
        self.enabled = _env_maia_enabled() if enabled is None else bool(enabled)
        self._lock = threading.Lock()
        self._executor: ThreadPoolExecutor | None = None
        self._draining: Future[dict[str, float]] | None = None
        self._policy = HostedMaiaPolicyV1(model_name)
        self._closed = False
        self.unavailable_reason: str | None = None
        if not self.enabled:
            self.unavailable_reason = "disabled"
        elif executable_path is not None or not local_files_only or not include_policy_probs:
            self.unavailable_reason = "unsupported_configuration"

    @property
    def status(self) -> Literal["AVAILABLE", "UNAVAILABLE", "NOT_LOADED"]:
        if self.unavailable_reason is not None:
            return "UNAVAILABLE"
        return "AVAILABLE" if self._policy.checkpoint_sha256 else "NOT_LOADED"

    def __enter__(self) -> MaiaClient:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self.unavailable_reason = "closed"
            self._reset_locked()

    def _reset_locked(self) -> None:
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None
        # A late native call can only finish on its detached policy instance.
        self._policy = HostedMaiaPolicyV1(self.model_name)

    def _ensure_executor_locked(self) -> ThreadPoolExecutor:
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="maia3-cpu")
        return self._executor

    def _predict(
        self, board: chess.Board, self_elo: int, oppo_elo: int, operation: str,
    ) -> tuple[dict[str, float], str] | None:
        with self._lock:
            if self._closed or not self.enabled or self.unavailable_reason == "unsupported_configuration":
                return None
            if self._draining is not None:
                if not self._draining.done():
                    return None
                self._draining = None
            future = self._ensure_executor_locked().submit(
                self._policy.predict, board, self_elo, oppo_elo,
            )
            try:
                probabilities = future.result(timeout=self.timeout_seconds)
                digest = self._policy.checkpoint_sha256
                if not digest:
                    raise ValueError("Unverified Maia model")
            except FuturesTimeoutError:
                logger.warning(
                    f"Maia-3 {operation} timed out after %.1fs. Resetting worker.",
                    self.timeout_seconds,
                )
                self.unavailable_reason = "timeout"
                self._draining = future
                self._reset_locked()
                return None
            except Exception as exc:
                # Never log exception payloads, positions or filesystem paths.
                self.unavailable_reason = type(exc).__name__
                logger.warning("Maia-3 %s UNAVAILABLE (%s)", operation, self.unavailable_reason)
                self._reset_locked()
                return None
            self.unavailable_reason = None
            return probabilities, digest

    @staticmethod
    def _board(position: str | chess.Board) -> chess.Board | None:
        try:
            if isinstance(position, chess.Board):
                board = position.copy(stack=HISTORY_FRAMES - 1)
                validate_fen(board.fen())
            else:
                board = validate_fen(position)
        except InvalidPositionError:
            logger.warning("Maia-3 rejected an invalid position.")
            return None
        return None if board.is_game_over(claim_draw=False) else board

    def analyze_position(
        self,
        position: str | chess.Board,
        *,
        self_elo: int | None = None,
        oppo_elo: int | None = None,
        is_book_position: bool | None = None,
    ) -> MaiaAnalysis | None:
        """Return the complete local human policy for eligible non-book positions."""
        board = self._board(position)
        if board is None or is_book_position is True or is_opening_book_position(board):
            return None
        own = _clamp_elo(self_elo)
        other = own if oppo_elo is None else _clamp_elo(oppo_elo)
        result = self._predict(board, own, other, "analyze_position")
        if result is None:
            return None
        probabilities, digest = result
        ranked = sorted(probabilities, key=probabilities.__getitem__, reverse=True)
        top_moves = [
            MaiaMovePrediction(
                rank=rank, uci=uci, san=board.san(chess.Move.from_uci(uci)),
                probability=probabilities[uci],
            )
            for rank, uci in enumerate(ranked[:self.multipv], start=1)
        ]
        return MaiaAnalysis(
            fen=board.fen(), self_elo=own, oppo_elo=other, model_name=self.model_name,
            top_moves=top_moves, move_probabilities=probabilities,
            checkpoint_sha256=digest, history_frames_used=len(board.move_stack) + 1,
        )

    def play_move(
        self,
        position: str | chess.Board,
        *,
        self_elo: int | None = None,
        oppo_elo: int | None = None,
        temperature: float = 0.8,
        top_p: float = 0.95,
    ) -> str | None:
        """Sample a legal sparring move from the temperature-adjusted policy nucleus."""
        board = self._board(position)
        if (board is None or not math.isfinite(temperature) or temperature < 0
                or not 0 < top_p <= 1):
            return None
        own = _clamp_elo(self_elo)
        other = own if oppo_elo is None else _clamp_elo(oppo_elo)
        result = self._predict(board, own, other, "play_move")
        if result is None:
            return None
        probabilities, _ = result
        ranked = sorted(probabilities, key=probabilities.__getitem__, reverse=True)
        chosen = ranked[0]
        if temperature > 0:
            peak = probabilities[chosen]
            weights = [(probabilities[uci] / peak) ** (1 / temperature) for uci in ranked]
            cutoff = top_p * math.fsum(weights)
            cumulative = 0.0
            for count, weight in enumerate(weights, start=1):
                cumulative += weight
                if cumulative >= cutoff:
                    break
            chosen = random.SystemRandom().choices(ranked[:count], weights=weights[:count])[0]
        if chess.Move.from_uci(chosen) not in board.legal_moves:
            logger.warning("Maia-3 returned no legal move.")
            return None
        return chosen
