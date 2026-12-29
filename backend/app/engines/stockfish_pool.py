"""Bounded pool of deterministic Threads=1 Stockfish 19 workers with SQLite/DB cache."""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Literal, Sequence

import chess
import chess.engine

from backend.app.db import get_connection, get_engine_cache, init_db, set_engine_cache
from backend.app.schemas import (
    DEFAULT_HASH_MB,
    AnalysisProfile,
    EngineLine,
    PositionAnalysis,
)

DEFAULT_BIN_DIR = Path(__file__).resolve().parents[2] / "bin"
DEFAULT_TIMEOUT_SECONDS = 30.0
SF_POOL_SIZE = max(1, min(4, (os.cpu_count() or 2) // 2))

# Official Stockfish 19 executables. These match artifacts/lock.json, which the wheel does not ship.
STOCKFISH_SHA256 = frozenset({
    "0f83d24cc46d2c66c60f16001af5444873bc112b7d028594513426894c12da19",  # Linux x86-64
    "8eed61129d1493c5d1f2fd9323f0c54c47ac49319911fbde18c6b9c87e8b13c5",  # macOS
    "45bc8e4969147db9c2eb533810637994619bff0eacc81ccfd9854394901bcbd0",  # Windows x86-64
})

RESTART_DELAY_SECONDS = 0.1
MAX_RESTART_DELAY_SECONDS = 1.6
REAP_TIMEOUT_SECONDS = 3.0


class InvalidPositionError(ValueError):
    """Raised when a FEN fails python-chess validation before reaching Stockfish."""


class StockfishIntegrityError(RuntimeError):
    """Raised when the Stockfish executable is not a pinned official build."""


class InvalidMoveError(ValueError):
    """Raised when a move is malformed or illegal on the validated board."""


def resolve_stockfish_binary(engine_path: Path | str | None = None) -> Path:
    """Locate the local Stockfish binary under backend/bin/stockfish (or Windows .exe)."""
    if engine_path is not None:
        candidate = Path(engine_path)
        if candidate.is_file():
            return candidate
        if candidate.is_dir():
            nested = _find_binary_in_dir(candidate)
            if nested is not None:
                return nested
        raise FileNotFoundError(f"Stockfish binary not found at: {candidate}")

    env_override = os.getenv("STOCKFISH_PATH")
    if env_override:
        return resolve_stockfish_binary(env_override)

    is_windows = os.name == "nt"
    candidates = (
        [
            DEFAULT_BIN_DIR / "stockfish.exe",
            DEFAULT_BIN_DIR / "stockfish" / "stockfish.exe",
            DEFAULT_BIN_DIR / "stockfish" / "stockfish-windows-x86-64-universal.exe",
        ]
        if is_windows
        else [
            DEFAULT_BIN_DIR / "stockfish",
            DEFAULT_BIN_DIR / "stockfish" / "stockfish",
        ]
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate

    for search_dir in (DEFAULT_BIN_DIR / "stockfish", DEFAULT_BIN_DIR):
        found = _find_binary_in_dir(search_dir)
        if found is not None:
            return found

    if os.name != "nt":
        for system_candidate in (
            shutil.which("stockfish"),
            "/usr/games/stockfish",
            "/usr/bin/stockfish",
        ):
            if system_candidate:
                candidate_path = Path(system_candidate)
                if candidate_path.is_file():
                    return candidate_path

    raise FileNotFoundError(f"No Stockfish binary found in {DEFAULT_BIN_DIR}")


def _find_binary_in_dir(directory: Path) -> Path | None:
    if not directory.is_dir():
        return None
    if os.name == "nt":
        for exe in sorted(directory.glob("stockfish*.exe")):
            if exe.is_file():
                return exe
        return None

    direct = directory / "stockfish"
    if direct.is_file() and os.access(direct, os.X_OK):
        return direct
    for item in sorted(directory.glob("stockfish*")):
        if item.is_file() and item.suffix == "" and os.access(item, os.X_OK):
            return item
    return None


def compute_binary_sha256(binary_path: Path | str) -> str:
    """Compute SHA-256 hex digest of the Stockfish executable."""
    path = Path(binary_path)
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def compute_config_hash(profile: AnalysisProfile) -> str:
    """Compute a stable SHA-256 key for deterministic Stockfish search settings."""
    canonical: dict[str, Any] = {
        "multipv": profile.multipv,
        "depth": profile.depth,
        "nodes": profile.nodes,
        "hash_mb": profile.hash_mb,
        "threads": 1,
        "show_wdl": True,
        "eval_file": profile.eval_file or "default_full_net",
    }
    if profile.time_seconds is not None:
        canonical["time_seconds"] = profile.time_seconds
    encoded = json.dumps(canonical, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def validate_fen(fen: str) -> chess.Board:
    """Strictly validate a FEN via python-chess before passing anything to Stockfish 19."""
    if not isinstance(fen, str) or not fen.strip():
        raise InvalidPositionError("FEN must be a non-empty string")
    stripped = fen.strip()
    if len(stripped) > 200 or len(stripped.split()) != 6:
        raise InvalidPositionError(f"Malformed FEN field count: {stripped!r}")
    try:
        board = chess.Board(stripped)
    except ValueError as exc:
        raise InvalidPositionError(f"Invalid FEN syntax: {exc}") from exc
    if not board.is_valid() or board.status() != chess.Status.VALID:
        raise InvalidPositionError(
            f"Illegal chess position (status={board.status().name}): {stripped!r}"
        )
    return board


def validate_move(board: chess.Board, move: str | chess.Move) -> chess.Move:
    """Validate that a UCI string or Move is syntactically valid and legal on board."""
    if isinstance(move, chess.Move):
        parsed = move
    elif isinstance(move, str):
        uci = move.strip()
        try:
            parsed = chess.Move.from_uci(uci)
        except ValueError as exc:
            raise InvalidMoveError(f"Invalid UCI move {move!r}: {exc}") from exc
    else:
        raise InvalidMoveError(f"Unsupported move type: {type(move).__name__}")

    if parsed not in board.legal_moves:
        raise InvalidMoveError(f"Illegal move {parsed.uci()} for FEN {board.fen()!r}")
    return parsed


def validate_moves(fen: str, moves: Sequence[str | chess.Move]) -> chess.Board:
    """Validate a starting FEN and every subsequent move, returning the resulting Board."""
    board = validate_fen(fen)
    for raw_move in moves:
        legal_move = validate_move(board, raw_move)
        board.push(legal_move)
        if not board.is_valid():
            raise InvalidPositionError(f"Invalid position reached after {legal_move.uci()}")
    return board


class StockfishPool:
    """Bounded pool of deterministic Threads=1 Stockfish 19 workers with SQLite cache."""

    def __init__(
        self,
        *,
        pool_size: int | None = None,
        engine_path: Path | str | None = None,
        db_path: Path | str | None = None,
        hash_mb: int | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        if pool_size is not None:
            resolved_size = pool_size
        else:
            env_pool = (os.getenv("STOCKFISH_POOL_SIZE") or "").strip()
            resolved_size = int(env_pool) if env_pool else SF_POOL_SIZE
        if resolved_size < 1:
            raise ValueError("pool_size must be >= 1")

        if hash_mb is not None:
            resolved_hash_mb = hash_mb
        else:
            env_hash = (os.getenv("STOCKFISH_HASH_MB") or "").strip()
            resolved_hash_mb = int(env_hash) if env_hash else DEFAULT_HASH_MB
        if resolved_hash_mb < 1:
            raise ValueError("hash_mb must be >= 1")
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be finite and positive")

        self.pool_size = resolved_size
        self.binary_path = resolve_stockfish_binary(engine_path)
        self.engine_sha256 = compute_binary_sha256(self.binary_path)
        if self.engine_sha256 not in STOCKFISH_SHA256:
            raise StockfishIntegrityError(
                f"Stockfish checksum mismatch: {self.binary_path} is not an official Stockfish 19 build"
            )
        self.db_path = init_db(db_path)
        self.hash_mb = resolved_hash_mb
        self.timeout_seconds = timeout_seconds

        self._workers: deque[chess.engine.SimpleEngine] = deque()
        self._all_workers: list[chess.engine.SimpleEngine] = []
        self._lifecycle = threading.Condition()
        self._restart_after = 0.0
        self._restart_delay = RESTART_DELAY_SECONDS
        self._db_lock = threading.Lock()
        self._started = False
        self._reserved = False
        self._closed = False
        self.engine_version = "Stockfish 19"
        self.cache_hits = 0
        self.cache_misses = 0

    def __enter__(self) -> StockfishPool:
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _check_open(self, cancel_event: threading.Event | None = None) -> None:
        if self._closed:
            raise RuntimeError("Stockfish pool is closed")
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError("Stockfish request cancelled")

    def _backoff_locked(self) -> None:
        # perf_counter uses the high-resolution monotonic clock on Windows CPython 3.12.
        self._restart_after = time.perf_counter() + self._restart_delay
        self._restart_delay = min(MAX_RESTART_DELAY_SECONDS, self._restart_delay * 2)

    def start(self) -> None:
        """Publish workers only after every UCI handshake and readiness check succeeds."""
        with self._lifecycle:
            self._check_open()
            if self._started:
                return
            if time.perf_counter() < self._restart_after:
                raise chess.engine.EngineError("Stockfish startup cooling down")
            try:
                for _ in range(self.pool_size):
                    self._workers.append(self._spawn_worker())
                self._started = True
            except BaseException:
                self._backoff_locked()
                self._stop_all_locked()
                raise

    def _stop_all_locked(self) -> None:
        self._workers.clear()
        self._started = False
        self._lifecycle.notify_all()
        # Signal every transport before waiting, including checked-out and hung workers.
        for engine in self._all_workers:
            engine.close()
        for engine in self._all_workers.copy():
            self._reap_locked(engine)

    def close(self) -> None:
        """Close permanently so pending requests cannot resurrect a shutdown pool."""
        with self._lifecycle:
            self._closed = True
            self._stop_all_locked()

    def _reap_locked(self, engine: chess.engine.SimpleEngine) -> None:
        # SimpleEngine.close() schedules transport termination; wait for actual process exit.
        engine.close()
        try:
            engine.returncode.result(timeout=REAP_TIMEOUT_SECONDS)
        except TimeoutError:
            self._closed = True
            self._lifecycle.notify_all()
            raise TimeoutError("Stockfish process exit was not confirmed") from None
        self._all_workers.remove(engine)

    def _spawn_worker(self) -> chess.engine.SimpleEngine:
        # Called under the lifecycle condition. Never publish a partially configured process.
        engine = chess.engine.SimpleEngine.popen_uci(
            str(self.binary_path), timeout=min(self.timeout_seconds, 10.0)
        )
        self._all_workers.append(engine)
        try:
            if engine.id.get("name", "").split()[:2] != ["Stockfish", "19"]:
                raise chess.engine.EngineError("Unexpected Stockfish identity")
            self._configure_worker(engine, hash_mb=self.hash_mb, eval_file=None)
            engine.ping()
            self.engine_version = engine.id["name"]
            return engine
        except BaseException:
            self._reap_locked(engine)
            raise

    @staticmethod
    def _configure_worker(
        engine: chess.engine.SimpleEngine,
        *,
        hash_mb: int,
        eval_file: str | None,
    ) -> None:
        # Restore the default network too, even if the previous request selected another.
        engine.configure({
            "Threads": 1,
            "Hash": hash_mb,
            "UCI_ShowWDL": True,
            "UCI_LimitStrength": False,
            "Skill Level": 20,
            "EvalFile": eval_file or engine.options["EvalFile"].default,
            "Clear Hash": None,
        })

    @contextmanager
    def reserve_process_slot(self) -> Iterator[None]:
        """Yield the single process slot to a separate UCI implementation only when idle."""
        with self._lifecycle:
            self._check_open()
            if self.pool_size != 1 or self._reserved or (self._all_workers and not self._workers):
                raise RuntimeError("Stockfish process slot busy")
            if self._workers:
                self._reap_locked(self._workers.popleft())
            elif time.perf_counter() < self._restart_after:
                raise RuntimeError("Stockfish startup cooling down")
            self._reserved = True
        try:
            yield
        finally:
            with self._lifecycle:
                self._reserved = False
                try:
                    if not self._closed:
                        self._workers.append(self._spawn_worker())
                except Exception:
                    self._backoff_locked()
                    raise
                finally:
                    self._lifecycle.notify_all()

    def _take_worker(self, cancel_event: threading.Event | None) -> chess.engine.SimpleEngine:
        self._check_open(cancel_event)
        self.start()
        deadline = time.perf_counter() + self.timeout_seconds
        with self._lifecycle:
            while True:
                self._check_open(cancel_event)
                if self._workers:
                    return self._workers.popleft()
                now = time.perf_counter()
                remaining = deadline - now
                if remaining <= 0:
                    raise TimeoutError("Timed out waiting for a Stockfish worker")
                if not self._reserved and len(self._all_workers) < self.pool_size:
                    if now >= self._restart_after:
                        try:
                            return self._spawn_worker()
                        except BaseException:
                            self._backoff_locked()
                            self._lifecycle.notify_all()
                            raise
                    remaining = min(remaining, self._restart_after - now)
                self._lifecycle.wait(min(remaining, 0.05) if cancel_event is not None else remaining)

    @contextmanager
    def _lease(self, cancel_event: threading.Event | None) -> Iterator[chess.engine.SimpleEngine]:
        engine = self._take_worker(cancel_event)
        finished = threading.Event()
        deadline = time.perf_counter() + self.timeout_seconds

        def enforce_deadline() -> None:
            # python-chess does not time out depth-only or node-only searches.
            while not finished.is_set():
                remaining = deadline - time.perf_counter()
                if remaining <= 0 or (cancel_event is not None and cancel_event.is_set()):
                    engine.close()
                    return
                finished.wait(min(remaining, 0.05) if cancel_event is not None else remaining)

        watchdog = threading.Thread(target=enforce_deadline, name="stockfish-deadline", daemon=True)
        healthy = False
        try:
            watchdog.start()
            self._check_open(cancel_event)
            # Detect stale transports before creating a python-chess analysis command.
            engine.ping()
            yield engine
            engine.ping()
            healthy = True
        finally:
            finished.set()
            if watchdog.ident is not None:
                watchdog.join()
            # Join before publication: a late watchdog must never interrupt the next borrower.
            expired = time.perf_counter() >= deadline
            with self._lifecycle:
                cancelled = cancel_event is not None and cancel_event.is_set()
                exited = engine.returncode.done()
                if not self._closed:
                    if healthy and not expired and not cancelled and not exited:
                        self._workers.append(engine)
                        self._restart_delay = RESTART_DELAY_SECONDS
                    else:
                        self._reap_locked(engine)
                        self._backoff_locked()
                    self._lifecycle.notify_all()
                self._check_open(cancel_event)
                if expired:
                    raise TimeoutError("Stockfish worker deadline exceeded")
                if healthy and exited:
                    raise chess.engine.EngineTerminatedError("Stockfish exited before release")

    def _execute[T](
        self, operation: Callable[[chess.engine.SimpleEngine], T], cancel_event: threading.Event | None
    ) -> T:
        # Only a transport crash permits one replay. Bad output, cancellation and hangs fail closed.
        try:
            with self._lease(cancel_event) as engine:
                return operation(engine)
        except (chess.engine.EngineTerminatedError, BrokenPipeError):
            with self._lease(cancel_event) as engine:
                return operation(engine)

    def analyze_position(
        self,
        fen: str,
        profile: AnalysisProfile | None = None,
        *,
        search_moves: Sequence[str | chess.Move] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> PositionAnalysis:
        """Validate a FEN (and optional moves), check SQLite cache, or run Stockfish 19."""
        self._check_open(cancel_event)
        active_profile = profile or AnalysisProfile.fast_pass(hash_mb=self.hash_mb)
        board = validate_fen(fen)
        canonical_fen = board.fen()

        validated_search_moves: list[chess.Move] | None = None
        if search_moves is not None:
            validated_search_moves = [validate_move(board, m) for m in search_moves]
            if not validated_search_moves:
                raise InvalidMoveError("search_moves cannot be empty when provided")

        cfg_hash = compute_config_hash(active_profile)
        # Bypass cache for restricted search_moves queries whose key omits root_moves.
        use_cache = validated_search_moves is None

        if use_cache:
            cached = self._lookup_cache(canonical_fen, cfg_hash)
            if cached is not None:
                self._check_open(cancel_event)
                with self._db_lock:
                    self.cache_hits += 1
                return cached

        if board.is_game_over(claim_draw=False):
            result = self._build_terminal_analysis(board, active_profile, cfg_hash)
        else:
            result = self._run_on_worker(
                board,
                active_profile,
                cfg_hash,
                search_moves=validated_search_moves,
                cancel_event=cancel_event,
            )

        self._check_open(cancel_event)
        if use_cache:
            self._store_cache(result)
            with self._db_lock:
                self.cache_misses += 1

        return result

    def analyze_game_position(self, board: chess.Board, profile: AnalysisProfile) -> PositionAnalysis:
        """Search a replayed position with its history without using the FEN-only cache."""
        self._check_open()
        cfg_hash = compute_config_hash(profile)
        if board.is_game_over(claim_draw=False):
            return self._build_terminal_analysis(board, profile, cfg_hash)
        return self._run_on_worker(board, profile, cfg_hash)

    def analyze_positions(
        self,
        fens: Sequence[str],
        profile: AnalysisProfile | None = None,
        *,
        progress_callback: Callable[[int, int], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> list[PositionAnalysis]:
        """Validate and analyze multiple FENs across the worker pool in parallel."""
        self._check_open(cancel_event)
        active_profile = profile or AnalysisProfile.fast_pass(hash_mb=self.hash_mb)
        validated_fens = [validate_fen(fen).fen() for fen in fens]
        if not validated_fens:
            if progress_callback is not None:
                progress_callback(0, 0)
            return []

        unique_fens = list(dict.fromkeys(validated_fens))
        total = len(unique_fens)
        results_by_fen: dict[str, PositionAnalysis] = {}

        if total == 1 or self.pool_size == 1:
            for idx, fen in enumerate(unique_fens, start=1):
                results_by_fen[fen] = self.analyze_position(fen, active_profile, cancel_event=cancel_event)
                if progress_callback is not None:
                    progress_callback(idx, total)
        else:
            with ThreadPoolExecutor(max_workers=self.pool_size) as executor:
                futures = {
                    executor.submit(self.analyze_position, fen, active_profile, cancel_event=cancel_event): fen
                    for fen in unique_fens
                }
                completed = 0
                try:
                    for fut in as_completed(futures):
                        fen = futures[fut]
                        results_by_fen[fen] = fut.result()
                        completed += 1
                        if progress_callback is not None:
                            progress_callback(completed, total)
                finally:
                    for future in futures:
                        future.cancel()

        return [results_by_fen[fen] for fen in validated_fens]

    def play_limited_move(
        self,
        fen: str,
        target_elo: int,
        *,
        time_seconds: float = 0.15,
        depth: int = 10,
        cancel_event: threading.Event | None = None,
    ) -> str | None:
        """Select a skill-limited Stockfish move strictly for sparring fallback when Maia-3 is unavailable.

        Always restores full-strength deterministic options before returning the worker to the pool.
        """
        self._check_open(cancel_event)
        board = validate_fen(fen)
        if board.is_game_over(claim_draw=False) or board.legal_moves.count() == 0:
            return None

        # Stockfish's documented UCI_Elo range is 1320-3190; below 1320 we
        # fall back to Skill Level 0-20 (see frontend stockfishClient.ts).
        clamped_elo = max(400, min(3190, int(target_elo)))
        limit = chess.engine.Limit(time=max(0.05, float(time_seconds)), depth=max(1, int(depth)))

        def play(engine: chess.engine.SimpleEngine) -> str:
            strength_opts: dict[str, Any] = {"Threads": 1, "Hash": self.hash_mb}
            if clamped_elo >= 1320 and "UCI_LimitStrength" in engine.options and "UCI_Elo" in engine.options:
                strength_opts["UCI_LimitStrength"] = True
                strength_opts["UCI_Elo"] = clamped_elo
            elif "Skill Level" in engine.options:
                if "UCI_LimitStrength" in engine.options:
                    strength_opts["UCI_LimitStrength"] = False
                # Map 400..1319 smoothly across Skill Level 0..9
                skill = max(0, min(20, round((clamped_elo - 400) / 100)))
                strength_opts["Skill Level"] = skill
            engine.configure(strength_opts)

            chosen = engine.play(board, limit, game=object()).move
            if chosen is None or chosen not in board.legal_moves:
                raise chess.engine.EngineError("Invalid Stockfish move")
            self._configure_worker(engine, hash_mb=self.hash_mb, eval_file=None)
            return chosen.uci()

        return self._execute(play, cancel_event)

    def _lookup_cache(self, canonical_fen: str, config_hash: str) -> PositionAnalysis | None:
        with self._db_lock:
            with closing(get_connection(self.db_path)) as conn:
                row = get_engine_cache(conn, canonical_fen, self.engine_sha256, config_hash)
        if row is None:
            return None
        return PositionAnalysis.from_cache_json(
            fen=canonical_fen,
            engine_sha256=self.engine_sha256,
            config_hash=config_hash,
            raw_json=row["multipv_json"],
        )

    def _store_cache(self, analysis: PositionAnalysis) -> None:
        payload = analysis.to_cache_json()
        with self._db_lock:
            with closing(get_connection(self.db_path)) as conn:
                set_engine_cache(
                    conn,
                    analysis.fen,
                    analysis.engine_sha256,
                    analysis.config_hash,
                    payload,
                )
                conn.commit()

    def _run_on_worker(
        self,
        board: chess.Board,
        profile: AnalysisProfile,
        config_hash: str,
        *,
        search_moves: list[chess.Move] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> PositionAnalysis:
        roots = set(search_moves if search_moves is not None else board.legal_moves)
        effective_multipv = min(profile.multipv, len(roots))

        def analyze(engine: chess.engine.SimpleEngine) -> PositionAnalysis:
            self._configure_worker(engine, hash_mb=profile.hash_mb, eval_file=profile.eval_file)
            raw_infos = engine.analyse(
                board,
                profile.to_limit(),
                multipv=effective_multipv,
                root_moves=search_moves,
                info=chess.engine.INFO_ALL,
                game=object(),
            )
            lines = self._validated_lines(raw_infos, board, roots, effective_multipv)
            if profile.eval_file is not None or profile.hash_mb != self.hash_mb:
                self._configure_worker(engine, hash_mb=self.hash_mb, eval_file=None)
            return PositionAnalysis(
                fen=board.fen(),
                profile_name=profile.name,
                engine_version=self.engine_version,
                engine_sha256=self.engine_sha256,
                config_hash=config_hash,
                depth_reached=max(line.depth for line in lines),
                lines=lines,
                cached=False,
            )

        return self._execute(analyze, cancel_event)

    @classmethod
    def _validated_lines(
        cls, infos: list[chess.engine.InfoDict], board: chess.Board, roots: set[chess.Move], expected: int
    ) -> list[EngineLine]:
        """Reject partial, stale or illegal output while the worker is still exclusively leased."""
        if not isinstance(infos, list) or len(infos) != expected:
            raise chess.engine.EngineError("Incomplete Stockfish response")
        lines = []
        available = roots.copy()
        for rank, info in enumerate(infos, 1):
            pv = info.get("pv")
            if (not pv or pv[0] not in available or info.get("multipv") != rank
                    or info.get("depth", 0) < 1 or "score" not in info or "wdl" not in info):
                raise chess.engine.EngineError("Invalid Stockfish variation")
            available.remove(pv[0])
            replay = board.copy(stack=False)
            for move in pv:
                if move not in replay.legal_moves:
                    raise chess.engine.EngineError("Illegal Stockfish variation")
                replay.push(move)
            line = cls._parse_info(rank, info, board)
            if (line.wdl_white is None or min(line.wdl_white) < 0 or sum(line.wdl_white) != 1000
                    or (line.cp_white is None and line.mate_white is None)):
                raise chess.engine.EngineError("Invalid Stockfish score")
            lines.append(line)
        return lines

    @staticmethod
    def _parse_info(
        default_multipv: int,
        info: chess.engine.InfoDict,
        board: chess.Board,
    ) -> EngineLine:
        pov_score = info["score"]
        white_score = pov_score.white()
        cp_white: int | None = None
        mate_white: int | None = None
        mate_winner: Literal["white", "black"] | None = None

        if white_score.is_mate():
            mate_white = white_score.mate()
            if white_score == chess.engine.MateGiven or (mate_white is not None and mate_white > 0):
                mate_winner = "white"
            elif white_score == chess.engine.Mate(-0) or (mate_white is not None and mate_white < 0):
                mate_winner = "black"
            else:
                # Mate(0) means side to move is already checkmated.
                mate_winner = "black" if board.turn == chess.WHITE else "white"
        else:
            cp_white = white_score.score()

        wdl_white: tuple[int, int, int] | None = None
        raw_wdl = info.get("wdl")
        if raw_wdl is not None:
            w = raw_wdl.white()
            wdl_white = (int(w.wins), int(w.draws), int(w.losses))

        pv_moves = [move.uci() for move in info.get("pv", [])]
        raw_time = info.get("time")
        time_ms = float(raw_time) * 1000.0 if raw_time is not None else None

        return EngineLine(
            multipv=int(info.get("multipv", default_multipv)),
            pv=pv_moves,
            cp_white=cp_white,
            mate_white=mate_white,
            mate_winner=mate_winner,
            wdl_white=wdl_white,
            depth=int(info.get("depth", 0)),
            seldepth=int(info["seldepth"]) if info.get("seldepth") is not None else None,
            nodes=int(info["nodes"]) if info.get("nodes") is not None else None,
            nps=int(info["nps"]) if info.get("nps") is not None else None,
            time_ms=time_ms,
        )

    def _build_terminal_analysis(
        self,
        board: chess.Board,
        profile: AnalysisProfile,
        config_hash: str,
    ) -> PositionAnalysis:
        if board.is_checkmate():
            winner: Literal["white", "black"] = (
                "black" if board.turn == chess.WHITE else "white"
            )
            wdl_white = (1000, 0, 0) if winner == "white" else (0, 0, 1000)
            line = EngineLine(
                multipv=1,
                pv=[],
                cp_white=None,
                mate_white=0,
                mate_winner=winner,
                wdl_white=wdl_white,
                depth=0,
            )
        else:
            line = EngineLine(
                multipv=1,
                pv=[],
                cp_white=0,
                mate_white=None,
                mate_winner=None,
                wdl_white=(0, 1000, 0),
                depth=0,
            )
        return PositionAnalysis(
            fen=board.fen(),
            profile_name=profile.name,
            engine_version=self.engine_version,
            engine_sha256=self.engine_sha256,
            config_hash=config_hash,
            depth_reached=0,
            lines=[line],
            cached=False,
        )
