"""04. Isolated Stockfish 19 UCI worker pool and 5-phase adaptive search (REQ-006, REQ-007).

Runs synchronous blocking UCI subprocesses dispatched through ThreadPoolExecutor +
asyncio.to_thread with asyncio.Semaphore concurrency caps (avoiding Windows asyncio
subprocess pipe hangs). Enforces Threads=1, UCI_ShowWDL=true, full history since
the last irreversible move, atomic (depth, multipv) snapshot assembly, Clear Hash
isolated confirmations, fresh-board PV validation, and clean crash reaping/respawn.
"""

from __future__ import annotations

import asyncio
import logging
import queue
import re
import subprocess
import threading
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import chess

from chess_coach.candidates import discover_candidates
from chess_coach import config
from chess_coach.config import Profile, assets, load_settings, native_archive, verify_file
from chess_coach.contracts.chess_domain import (
    DecisionAction,
    PositionHistory,
    RuleConfiguration,
    identity_digest,
)
from chess_coach.contracts.epistemic import (
    DecisionActionKind,
    EvidenceTag, Quantifier, Scope, Source,
    EvalType,
    Side,
    Status,
)
from chess_coach.contracts.oracles import (
    Bound,
    CandidateMove,
    EngineConfiguration,
    EvaluationScore,
    PrincipalVariation,
    RegretBounds,
    SearchEvent,
    SearchResult,
    SearchStability,
)
from chess_coach.decision import compute_e_sf_from_score, compute_regret_bounds
from chess_coach.eval_norm import certified_utility_interval, normalize_uci_score
from chess_coach.exact import SyzygyProber, adjudicate_fide_terminal_score, verify_syzygy_directory
from chess_coach.proof.prover import prove_forced_mate
from chess_coach.proof.checker import verify_proof_certificate
from chess_coach.contracts.epistemic import ProofVerdict
from chess_coach.stability import evaluate_search_stability
from chess_coach.state import (
    DEFAULT_RULE_CONFIGURATION,
    advance_history,
    board_from_history,
    enumerate_decision_actions,
)

MIN_SEARCH_NODES = 1_000
_CANCEL_POLL_SECONDS = 0.05
_LOG = logging.getLogger(__name__)
_NODE_COUNT_RE = re.compile(r"\bnodes (\d+)\b")
_CRITICAL_RE = re.compile(r"info\s+string\s+CRITICAL\s+ERROR", re.I)


def _reported_nodes(lines: Sequence[str]) -> int:
    return max(
        (int(match[1]) for line in lines if line.startswith("info ") and not line.startswith("info string ")
         if (match := _NODE_COUNT_RE.search(line))),
        default=0,
    )


class SearchCancelled(Exception):
    """The caller withdrew the request. The engine was stopped and stays usable."""


def search_stops_session(result: SearchResult) -> bool:
    return result.status == "BUDGET_EXHAUSTED" or (
        result.error_detail is not None and result.error_detail.startswith("uci_reported_lower_bound")
    )


def resolve_verified_stockfish_binary(directory: Path | None = None) -> tuple[Path, str, str]:
    """Return (binary_path, verified_sha256, git_commit) for the platform's locked Stockfish 19."""
    locked = assets()
    archive_name = native_archive()
    asset = locked[archive_name]
    if not asset.member or not asset.binary_sha256:
        raise ValueError("locked Stockfish asset missing member or binary_sha256")
    base = config.LOCAL if directory is None else directory
    binary_path = base / Path(asset.member).name
    if not binary_path.is_file():
        raise FileNotFoundError(f"Stockfish 19 binary not found at {binary_path}")
    digest = verify_file(binary_path, asset.binary_sha256)
    return binary_path, digest, asset.revision


def uci_position_command(history: PositionHistory) -> str:
    """Build `position fen <reset_fen> moves ...` from the last irreversible move onward."""
    board = chess.Board(history.starting_fen)
    reset_ply = history.irreversible_reset_ply
    for uci in history.moves_uci[:reset_ply]:
        board.push(chess.Move.from_uci(uci))
    reset_fen = board.fen()
    tail = history.moves_uci[reset_ply:]
    if tail:
        return f"position fen {reset_fen} moves {' '.join(tail)}"
    return f"position fen {reset_fen}"


def parse_uci_info_line(
    line: str,
    *,
    search_id: str,
    event_index: int,
) -> SearchEvent | None:
    """Parse one UCI `info` line into a typed SearchEvent, or None if not a score/PV line."""
    tokens = line.strip().split()
    if not tokens or tokens[0] != "info" or "score" not in tokens:
        return None
    depth = 0
    seldepth: int | None = None
    multipv = 1
    nodes = 0
    time_ms = 0
    score_type: Literal["cp", "mate"] | None = None
    score_val: int | None = None
    bound: Bound = "EXACT"
    raw_wdl: tuple[int, int, int] | None = None
    pv_tokens: list[str] = []

    i = 1
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok == "depth" and i + 1 < n:
            depth = int(tokens[i + 1])
            i += 2
        elif tok == "seldepth" and i + 1 < n:
            seldepth = int(tokens[i + 1])
            i += 2
        elif tok == "multipv" and i + 1 < n:
            multipv = int(tokens[i + 1])
            i += 2
        elif tok == "nodes" and i + 1 < n:
            nodes = int(tokens[i + 1])
            i += 2
        elif tok == "time" and i + 1 < n:
            time_ms = int(tokens[i + 1])
            i += 2
        elif tok == "score" and i + 2 < n:
            st = tokens[i + 1]
            if st in ("cp", "mate"):
                score_type = st  # type: ignore[assignment]
                score_val = int(tokens[i + 2])
            i += 3
            if i < n and tokens[i] == "lowerbound":
                bound = "LOWERBOUND"
                i += 1
            elif i < n and tokens[i] == "upperbound":
                bound = "UPPERBOUND"
                i += 1
        elif tok == "wdl" and i + 3 < n:
            w, d, l = int(tokens[i + 1]), int(tokens[i + 2]), int(tokens[i + 3])
            if 0 <= w <= 1000 and 0 <= d <= 1000 and 0 <= l <= 1000 and w + d + l == 1000:
                raw_wdl = (w, d, l)
            i += 4
        elif tok == "pv":
            pv_tokens = tokens[i + 1 :]
            break
        else:
            i += 1

    if score_type is None or score_val is None:
        return None

    return SearchEvent(
        event_id=f"{search_id}:ev:{event_index}",
        search_id=search_id,
        multipv_index=multipv,
        depth=depth,
        seldepth=seldepth,
        nodes=nodes,
        time_ms=time_ms,
        raw_score_type=score_type,
        raw_score_value=score_val,
        bound=bound,
        raw_wdl=raw_wdl,
        pv_uci=tuple(pv_tokens),
        is_coherent_complete_iteration=False,
    )


def validate_pv_on_fresh_board(
    history: PositionHistory,
    pv_uci: Sequence[str],
) -> tuple[bool, tuple[str, ...]]:
    """Replay every PV move on a fresh chess.Board to guarantee 100% legality."""
    board = board_from_history(history)
    san_list: list[str] = []
    for raw_uci in pv_uci:
        try:
            mv = chess.Move.from_uci(raw_uci)
        except ValueError:
            return False, ()
        if not board.is_legal(mv):
            return False, ()
        san_list.append(board.san(mv))
        board.push(mv)
    return True, tuple(san_list)


def assemble_coherent_snapshot(
    events: Sequence[SearchEvent],
    *,
    expected_lines: int,
    history: PositionHistory,
    root_side: Side,
    search_id: str,
) -> tuple[PrincipalVariation, ...]:
    """Assemble the deepest atomic, complete, exact (non-bound) (depth, multipv) snapshot.

    Rejects bound-only lines and mixed-depth incomplete MultiPV iterations.
    Validates every PV on a fresh chess.Board.
    """
    by_depth: dict[int, dict[int, SearchEvent]] = {}
    for ev in events:
        if ev.search_id != search_id:
            continue
        slots = by_depth.setdefault(ev.depth, {})
        if ev.multipv_index == 1:
            slots.clear()
        slots[ev.multipv_index] = ev

    chosen_events: list[SearchEvent] = []
    for depth in sorted(by_depth.keys(), reverse=True):
        slot_map = by_depth[depth]
        required_slots = range(1, expected_lines + 1)
        if (all(slot in slot_map and slot_map[slot].bound == "EXACT" and slot_map[slot].pv_uci
                for slot in required_slots)
                and len({slot_map[i].pv_uci[0] for i in required_slots}) == expected_lines):
            chosen_events = [slot_map[slot] for slot in required_slots]
            break

    pvs: list[PrincipalVariation] = []
    stm = history.current_position.turn
    for ev in chosen_events:
        legal, moves_san = validate_pv_on_fresh_board(history, ev.pv_uci)
        if not legal:
            return ()
        evaluation = normalize_uci_score(
            ev.raw_score_type,
            ev.raw_score_value,
            side_to_move=stm,
            root_side=root_side,
            bound=ev.bound,
            raw_wdl=ev.raw_wdl,
            status=Status.SEARCH_SUPPORTED,
        )
        pvs.append(
            PrincipalVariation(
                pv_id=f"{search_id}:pv:{ev.multipv_index}",
                branch_id=f"{search_id}:br:{ev.multipv_index}",
                multipv_rank=ev.multipv_index,
                depth=ev.depth,
                nodes=ev.nodes,
                moves_uci=ev.pv_uci,
                moves_san=moves_san,
                evaluation=evaluation,
                verified_legal=True,
            )
        )
    return tuple(pvs)


class StockfishWorker:
    """Single synchronous blocking Stockfish 19 UCI subprocess with crash recovery."""

    def __init__(
        self,
        binary_path: Path,
        binary_sha256: str,
        git_commit: str,
        *,
        hash_mb: int = 64,
        syzygy_path: str | None = None,
        syzygy_max_pieces: int = 0,
        command_timeout_s: float = 15.0,
    ) -> None:
        self.binary_path = binary_path
        self.binary_sha256 = binary_sha256
        self.git_commit = git_commit
        self.hash_mb = hash_mb
        self._active_hash_mb = hash_mb
        self.syzygy_path = syzygy_path
        self.syzygy_max_pieces = syzygy_max_pieces
        self.command_timeout_s = command_timeout_s
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self._engine_version = "Stockfish 19"
        self._nnue_name = "embedded-sfnnv16"
        self._last_command = ""
        self._output: queue.Queue[tuple[str, str | None]] = queue.Queue()
        self._readers: tuple[threading.Thread, ...] = ()
        self._closed = False
        self._start_process()

    @property
    def ready(self) -> bool:
        process = self._proc
        return process is not None and process.poll() is None

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc is not None else None

    @property
    def engine_config(self) -> EngineConfiguration:
        return EngineConfiguration(
            engine_name="Stockfish",
            engine_version=self._engine_version,
            git_commit=self.git_commit,
            binary_sha256=self.binary_sha256,
            nnue_name=self._nnue_name,
            threads=1,
            hash_mb=self.hash_mb,
            uci_show_wdl=True,
            syzygy_path=self.syzygy_path,
            syzygy_max_pieces=self.syzygy_max_pieces,
            isolated_hash_reset=True,
        )

    def _reap(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                try:
                    if proc.stdin:
                        proc.stdin.write("quit\n")
                        proc.stdin.flush()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2.0)
            else:
                proc.wait(timeout=0.5)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except Exception:
                pass
        finally:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            for reader in self._readers:
                reader.join(timeout=0.5)
            self._readers = ()

    @staticmethod
    def _read_pipe(stream, source: str, output: queue.Queue) -> None:
        try:
            for line in stream:
                output.put((source, line.strip()))
        except (OSError, ValueError):
            return
        finally:
            output.put((source, None))

    def _start_process(self) -> None:
        self._reap()
        self._proc = subprocess.Popen(
            [str(self.binary_path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        self._output = queue.Queue()
        self._readers = tuple(
            threading.Thread(
                target=self._read_pipe, args=(stream, source, self._output),
                daemon=True, name=f"sf19-{source}",
            )
            for source, stream in (("stdout", self._proc.stdout), ("stderr", self._proc.stderr))
        )
        for reader in self._readers:
            reader.start()
        try:
            self._send("uci")
            lines = self._read_until("uciok")
            for line in lines:
                if line.startswith("id name "):
                    self._engine_version = line.removeprefix("id name ").strip() or "Stockfish 19"
                elif line.startswith("option name EvalFile ") and " default " in line:
                    self._nnue_name = line.split(" default ", 1)[1].strip() or self._nnue_name
            self._send("setoption name Threads value 1")
            self._send(f"setoption name Hash value {self.hash_mb}")
            self._active_hash_mb = self.hash_mb
            self._send("setoption name UCI_ShowWDL value true")
            if self.syzygy_path:
                self._send(f"setoption name SyzygyPath value {self.syzygy_path}")
                self._send(f"setoption name SyzygyProbeLimit value {self.syzygy_max_pieces}")
            self._send("isready")
            self._read_until("readyok")
        except (OSError, RuntimeError, TimeoutError):
            self._reap()
            raise

    def _send(self, cmd: str) -> None:
        if self._proc is None or self._proc.stdin is None or self._proc.poll() is not None:
            raise RuntimeError("Stockfish subprocess is not running")
        self._last_command = cmd
        self._proc.stdin.write(cmd + "\n")
        self._proc.stdin.flush()

    def _read_until(
        self, sentinel: str, collected: list[str] | None = None, *, cancel: threading.Event | None = None,
    ) -> list[str]:
        """Collect output through sentinel. When cancel is set, stop the search and still drain it."""
        process = self._proc
        if process is None:
            raise RuntimeError("Stockfish subprocess stdout unavailable")
        if collected is None:
            collected = []
        diagnostics: list[str] = []
        deadline = time.monotonic() + self.command_timeout_s
        while True:
            if cancel is not None and cancel.is_set():
                self._send("stop")
                cancel = None
            remaining = max(0.0, deadline - time.monotonic())
            try:
                source, line = self._output.get(
                    timeout=remaining if cancel is None else min(remaining, _CANCEL_POLL_SECONDS)
                )
            except queue.Empty:
                if time.monotonic() < deadline:
                    continue
                raise TimeoutError(
                    f"Stockfish timed out waiting for {sentinel!r} after {self._last_command!r}; "
                    f"stderr={diagnostics[-5:]!r}"
                ) from None
            if line is None:
                if source == "stderr":
                    continue
                self._readers[-1].join(timeout=min(0.1, max(0.0, deadline - time.monotonic())))
                while not self._output.empty():
                    stream, diagnostic = self._output.get_nowait()
                    if stream == "stderr" and diagnostic is not None:
                        diagnostics.append(diagnostic)
                raise RuntimeError(
                    f"Stockfish exited (rc={process.poll()}) after {self._last_command!r}; "
                    f"stdout={collected[-3:]!r}; stderr={diagnostics[-5:]!r}"
                )
            if source == "stderr":
                diagnostics.append(line)
            else:
                collected.append(line)
            if _CRITICAL_RE.search(line):
                raise RuntimeError(
                    f"Stockfish emitted CRITICAL ERROR ({line}) after {self._last_command!r}; "
                    f"stderr={diagnostics[-5:]!r}"
                )
            if source == "stdout" and (line == sentinel or line.startswith(sentinel + " ")):
                return collected
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"Stockfish timed out waiting for {sentinel!r} after {self._last_command!r}; "
                    f"stderr={diagnostics[-5:]!r}"
                )

    def _recover(self, error: Exception) -> str:
        detail = str(error)
        _LOG.error("%s", detail)
        try:
            self._start_process()
        except (OSError, RuntimeError, TimeoutError) as restart_error:
            _LOG.error("Stockfish respawn failed: %s", restart_error)
            detail += f"; respawn failed: {restart_error}"
        return detail

    def run_raw_command_for_crash_test(self, raw_uci_command: str) -> SearchResult:
        """Send an arbitrary UCI command (for crash-recovery verification) and recover cleanly."""
        with self._lock:
            search_id = identity_digest("raw_cmd", raw_uci_command, time.monotonic_ns())
            try:
                self._send(raw_uci_command)
                self._send("isready")
                self._last_command = raw_uci_command
                self._read_until("readyok")
            except (OSError, RuntimeError, TimeoutError) as exc:
                detail = self._recover(exc)
                return SearchResult(
                    search_id=search_id,
                    root_history_id=identity_digest("crash_test"),
                    root_position_id=identity_digest("crash_test_pos"),
                    restricted_root_move=None,
                    engine_config=self.engine_config,
                    node_budget=1,
                    nodes_searched=0,
                    multipv_requested=1,
                    phase=1,
                    lines=(),
                    status="INCOMPLETE",
                    error_detail=detail,
                )
            return SearchResult(
                search_id=search_id,
                root_history_id=identity_digest("crash_test"),
                root_position_id=identity_digest("crash_test_pos"),
                restricted_root_move=None,
                engine_config=self.engine_config,
                node_budget=1,
                nodes_searched=0,
                multipv_requested=1,
                phase=1,
                lines=(),
                status="COMPLETE",
                error_detail=None,
            )

    def search(
        self,
        history: PositionHistory,
        *,
        node_budget: int,
        multipv: int = 1,
        restricted_root_move: str | None = None,
        clear_hash: bool = False,
        phase: Literal[1, 2, 3, 4, 5] = 1,
        root_side: Side | None = None,
        cancel: threading.Event | None = None,
        hash_mb: int | None = None,
    ) -> SearchResult:
        """Execute one coherent synchronous UCI search, reaping/respawning cleanly on crash.

        hash_mb resizes the one shared hash table for this search, so memory never adds up.
        Setting cancel stops the engine and raises SearchCancelled. The partial result is dropped.
        """
        with self._lock:
            if self._closed:
                raise RuntimeError("Stockfish worker is closed")
            if cancel is not None and cancel.is_set():
                raise SearchCancelled("cancelled before the search started")
            eff_root: Side = root_side if root_side is not None else history.current_position.turn
            if phase in (3, 5):
                if multipv != 1:
                    raise ValueError("Confirmation requires MultiPV=1")
                clear_hash = True
            size = self.hash_mb if hash_mb is None else hash_mb
            if size < 1:
                raise ValueError("Stockfish hash must be positive")
            config = self.engine_config.model_copy(update={"hash_mb": size})
            search_id = identity_digest(
                history.history_id, eff_root, restricted_root_move, node_budget, multipv,
                clear_hash, phase, self.binary_sha256, size, self.syzygy_path,
            )
            num_legal = len(history.current_position.legal_moves_uci)
            if node_budget < 1 or multipv < 1:
                raise ValueError("UCI budgets and MultiPV must be positive")
            if restricted_root_move is not None and restricted_root_move not in history.current_position.legal_moves_uci:
                raise ValueError("Illegal restricted root move")
            if num_legal == 0:
                return SearchResult(
                    search_id=search_id,
                    root_history_id=history.history_id,
                    root_position_id=history.current_position.position_id,
                    restricted_root_move=restricted_root_move,
                    engine_config=config,
                    node_budget=max(1, node_budget),
                    nodes_searched=0,
                    multipv_requested=max(1, multipv),
                    phase=phase,
                    lines=(),
                    status="COMPLETE",
                    error_detail=None,
                )

            eff_multipv = 1 if restricted_root_move is not None else min(multipv, num_legal)
            raw_lines: list[str] = []
            if node_budget < MIN_SEARCH_NODES:
                return SearchResult(
                    search_id=search_id, root_history_id=history.history_id,
                    root_position_id=history.current_position.position_id,
                    restricted_root_move=restricted_root_move, engine_config=config,
                    node_budget=node_budget, nodes_searched=0, multipv_requested=eff_multipv,
                    phase=phase, lines=(), status="BUDGET_EXHAUSTED",
                    error_detail="BELOW_MINIMUM_UCI_NODE_BUDGET",
                )
            try:
                if self._proc is None or self._proc.poll() is not None:
                    self._start_process()
                if size != self._active_hash_mb:
                    self._send(f"setoption name Hash value {size}")
                    self._active_hash_mb = size
                if clear_hash:
                    self._send("setoption name Clear Hash")
                self._send(f"setoption name MultiPV value {eff_multipv}")
                self._send("isready")
                self._read_until("readyok")
                self._send(uci_position_command(history))
                go_cmd = f"go nodes {node_budget}"
                if restricted_root_move is not None:
                    go_cmd += f" searchmoves {restricted_root_move}"
                self._send(go_cmd)
                self._read_until("bestmove", raw_lines, cancel=cancel)
            except (OSError, RuntimeError, TimeoutError) as exc:
                detail = self._recover(exc)
                return SearchResult(
                    search_id=search_id,
                    root_history_id=history.history_id,
                    root_position_id=history.current_position.position_id,
                    restricted_root_move=restricted_root_move,
                    engine_config=config,
                    node_budget=max(1, node_budget),
                    nodes_searched=_reported_nodes(raw_lines),
                    multipv_requested=eff_multipv,
                    phase=phase,
                    lines=(),
                    status="INCOMPLETE",
                    error_detail=f"uci_reported_lower_bound; {detail}",
                )

            if cancel is not None and cancel.is_set():
                raise SearchCancelled("search stopped")

            events: list[SearchEvent] = []
            max_nodes = _reported_nodes(raw_lines)
            for idx, line in enumerate(raw_lines):
                try:
                    ev = parse_uci_info_line(line, search_id=search_id, event_index=idx)
                except ValueError:
                    events.clear()
                    break
                if ev is not None:
                    events.append(ev)

            lines = assemble_coherent_snapshot(
                events,
                expected_lines=eff_multipv,
                history=history,
                root_side=eff_root,
                search_id=search_id,
            )
            if restricted_root_move and lines and lines[0].moves_uci[0] != restricted_root_move:
                lines = ()
            status: Literal["COMPLETE", "INCOMPLETE", "CRASHED", "BUDGET_EXHAUSTED"] = (
                "COMPLETE" if lines else "INCOMPLETE"
            )
            error_detail = None if lines else "no coherent exact UCI iteration received"
            if not max_nodes and not lines:
                error_detail = "uci_reported_lower_bound; bestmove arrived without a UCI node update"
            if 20 * (max_nodes - node_budget) > node_budget:
                status = "BUDGET_EXHAUSTED"
                error_detail = "UCI_NODE_OVERSHOOT_LIMIT"
                lines = ()
            return SearchResult(
                search_id=search_id,
                root_history_id=history.history_id,
                root_position_id=history.current_position.position_id,
                restricted_root_move=restricted_root_move,
                engine_config=config,
                node_budget=node_budget,
                nodes_searched=max_nodes,
                multipv_requested=eff_multipv,
                phase=phase,
                lines=lines,
                status=status,
                error_detail=error_detail,
            )

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._reap()


class StockfishPool:
    """Persistent synchronous UCI worker pool dispatched via ThreadPoolExecutor + asyncio.to_thread."""

    def __init__(
        self,
        *,
        pool_size: int = 1,
        hash_mb: int = 64,
        syzygy_path: str | None = None,
        syzygy_max_pieces: int = 0,
        artifact_dir: Path | None = None,
        command_timeout_s: float = 15.0,
    ) -> None:
        if pool_size < 1:
            raise ValueError("pool_size must be >= 1")
        binary_path, digest, commit = resolve_verified_stockfish_binary(artifact_dir)
        self.binary_path = binary_path
        self.binary_sha256 = digest
        self.git_commit = commit
        self.pool_size = pool_size
        if syzygy_path is not None:
            if any(character in syzygy_path for character in "\r\n;"):
                raise ValueError("Expected one verified Syzygy directory")
            if not verify_syzygy_directory(Path(syzygy_path)):
                raise ValueError("No verified Syzygy tables to mount")
        self._workers: list[StockfishWorker] = []
        try:
            for _ in range(pool_size):
                self._workers.append(StockfishWorker(
                    binary_path, digest, commit, hash_mb=hash_mb,
                    syzygy_path=syzygy_path, syzygy_max_pieces=syzygy_max_pieces,
                    command_timeout_s=command_timeout_s,
                ))
        except (OSError, RuntimeError, TimeoutError):
            for worker in self._workers:
                worker.close()
            raise
        self._available: queue.Queue[StockfishWorker] = queue.Queue()
        for worker in self._workers:
            self._available.put(worker)
        self._executor = ThreadPoolExecutor(
            max_workers=pool_size,
            thread_name_prefix="sf19-uci",
        )
        self._async_semaphore: asyncio.Semaphore | None = None

    @property
    def engine_config(self) -> EngineConfiguration:
        return self._workers[0].engine_config

    @property
    def ready(self) -> bool:
        return bool(self._workers) and all(worker.ready for worker in self._workers)

    def worker_pids(self) -> tuple[int | None, ...]:
        return tuple(w.pid for w in self._workers)

    def search_sync(
        self,
        history: PositionHistory,
        *,
        node_budget: int,
        multipv: int = 1,
        restricted_root_move: str | None = None,
        clear_hash: bool = False,
        phase: Literal[1, 2, 3, 4, 5] = 1,
        root_side: Side | None = None,
        cancel: threading.Event | None = None,
        hash_mb: int | None = None,
    ) -> SearchResult:
        while True:
            if cancel is not None and cancel.is_set():
                raise SearchCancelled("cancelled while waiting for a worker")
            try:
                worker = self._available.get(timeout=None if cancel is None else _CANCEL_POLL_SECONDS)
                break
            except queue.Empty:
                continue
        try:
            return worker.search(
                history,
                node_budget=node_budget,
                multipv=multipv,
                restricted_root_move=restricted_root_move,
                clear_hash=clear_hash,
                phase=phase,
                root_side=root_side,
                cancel=cancel,
                hash_mb=hash_mb,
            )
        finally:
            self._available.put(worker)

    async def search_async(
        self,
        history: PositionHistory,
        *,
        node_budget: int,
        multipv: int = 1,
        restricted_root_move: str | None = None,
        clear_hash: bool = False,
        phase: Literal[1, 2, 3, 4, 5] = 1,
        root_side: Side | None = None,
    ) -> SearchResult:
        """Dispatch synchronous UCI search through ThreadPoolExecutor guarded by asyncio.Semaphore."""
        if self._async_semaphore is None:
            self._async_semaphore = asyncio.Semaphore(self.pool_size)
        async with self._async_semaphore:
            loop = asyncio.get_running_loop()
            return await loop.run_in_executor(
                self._executor,
                lambda: self.search_sync(
                    history,
                    node_budget=node_budget,
                    multipv=multipv,
                    restricted_root_move=restricted_root_move,
                    clear_hash=clear_hash,
                    phase=phase,
                    root_side=root_side,
                ),
            )

    def close(self) -> None:
        self._executor.shutdown(wait=True)
        for worker in self._workers:
            worker.close()

    def __enter__(self) -> StockfishPool:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def _eval_rank_key(
    eval_score: EvaluationScore | None,
    utility_interval: tuple[float, float],
) -> tuple[float, float, int, int, float, int]:
    """Lexicographic ordering key for confirmed reference action a_ref (Algorithm 3)."""
    low, high = utility_interval
    mate_tier = 0
    mate_pref = 0
    if (
        eval_score is not None
        and eval_score.eval_type in {EvalType.TERMINAL_CHECKMATE, EvalType.PROVEN_BOUNDED_MATE}
        and eval_score.mate_delivering is not None
        and eval_score.mate_in_moves is not None
    ):
        if eval_score.mate_delivering:
            mate_tier = 1
            mate_pref = -eval_score.mate_in_moves  # shorter winning mate preferred
        else:
            mate_tier = -1
            mate_pref = eval_score.mate_in_moves  # longer losing mate preferred
    e_sf = 0.5
    cp_tie = 0
    if eval_score is not None:
        e_val, _ = compute_e_sf_from_score(eval_score)
        if e_val is not None:
            e_sf = e_val
        elif eval_score.expected_score is not None:
            e_sf = eval_score.expected_score
        # Finite scores stay below 20,000. At equal expected scores, a searched mate or tablebase
        # result ranks outside them, and a shorter win or a longer loss ranks higher.
        if eval_score.eval_type == EvalType.ENGINE_FINITE_EVALUATION and eval_score.cp is not None:
            cp_tie = eval_score.cp
        elif eval_score.eval_type == EvalType.ENGINE_MATE_ESTIMATE and eval_score.mate_in_moves is not None:
            distance = 100_000 - eval_score.mate_in_moves
            cp_tie = distance if eval_score.mate_delivering else -distance
        elif eval_score.eval_type == EvalType.ENGINE_TABLEBASE_ENCODING and eval_score.tb_wdl is not None:
            cp_tie = 25_000 * eval_score.tb_wdl
    return (low, high, mate_tier, mate_pref, e_sf, cp_tie)


def search_budget_observations(results: Sequence[SearchResult]) -> tuple[dict[str, object], ...]:
    """Audit rows for every search that was dispatched."""
    return tuple(
        {
            "search_id": result.search_id,
            "requested_nodes": result.node_budget,
            "reported_nodes": result.nodes_searched,
            "overshoot_nodes": max(0, result.nodes_searched - result.node_budget),
            "node_count_kind": "uci_reported_lower_bound",
            "interrupted": bool(
                result.error_detail and result.error_detail.startswith("uci_reported_lower_bound")
            ),
            "status": result.status,
        }
        for result in results
        if not (
            result.status == "BUDGET_EXHAUSTED" and result.error_detail in {
                "BUDGET_EXHAUSTED", "BELOW_MINIMUM_UCI_NODE_BUDGET",
            }
        )
    )


@dataclass(frozen=True)
class AdaptiveDecisionAnalysis:
    """Outputs of the 5-phase adaptive Stockfish 19 orchestration."""

    decision_id: str
    reference_action_id: str
    candidates: tuple[CandidateMove, ...]
    search_results: tuple[SearchResult, ...]
    stability: SearchStability
    regret_board: RegretBounds | None
    regret_decision: RegretBounds | None
    nodes_spent: int
    budget_exhausted: bool
    exact_notices: tuple[str, ...] = ()

    @property
    def search_budget_observations(self) -> tuple[dict[str, object], ...]:
        return search_budget_observations(self.search_results)


def run_adaptive_decision_analysis(
    pool: StockfishPool,
    history: PositionHistory,
    *,
    rule_config: RuleConfiguration = DEFAULT_RULE_CONFIGURATION,
    profile: Profile | None = None,
    played_move_uci: str | None = None,
    syzygy: SyzygyProber | None = None,
    player_proposed_uci: Sequence[str] = (),
    hypothesis_probes_uci: Sequence[str] = (),
    max_confirm_candidates: int = 4,
    node_cap: int | None = None,
    screening: SearchResult | None = None,
) -> AdaptiveDecisionAnalysis:
    """Run Algorithm 3 (5-phase adaptive Stockfish 19 search) on a single decision."""
    cfg_profile = profile if profile is not None else load_settings().profiles.profiles["fast"]
    decision_cap = cfg_profile.max_nodes_per_game
    if node_cap is not None:
        decision_cap = min(decision_cap, node_cap)
    if decision_cap < 0 or max_confirm_candidates < 1:
        raise ValueError("Invalid search budget or candidate count")
    decision_id = identity_digest("decision", history.history_id)
    root_side = history.current_position.turn
    legal_actions = enumerate_decision_actions(history, rule_config)
    exact_prober = syzygy if syzygy is not None else SyzygyProber()

    search_results: list[SearchResult] = []
    nodes_spent = 0
    budget_exhausted = False

    def exhausted(phase: Literal[1, 3, 4, 5], requested: int, move: str | None = None) -> SearchResult:
        return SearchResult(
            search_id=identity_digest("budget", history.history_id, phase, move, requested),
            root_history_id=history.history_id, root_position_id=history.current_position.position_id,
            restricted_root_move=move, engine_config=pool.engine_config, node_budget=requested,
            nodes_searched=0, multipv_requested=cfg_profile.multipv if phase == 1 else 1,
            phase=phase, lines=(), status="BUDGET_EXHAUSTED", error_detail="BUDGET_EXHAUSTED",
        )

    # Phase 1 can already have been paid for by the full-game screening pass.
    if screening is not None:
        if (screening.root_history_id != history.history_id
                or screening.root_position_id != history.current_position.position_id
                or screening.engine_config != pool.engine_config or screening.phase != 1
                or screening.restricted_root_move is not None
                or screening.node_budget > cfg_profile.baseline_nodes
                or any(line.evaluation.perspective != "DECISION_MAKER" for line in screening.lines)):
            raise ValueError("Incompatible baseline search")
        baseline = screening
    elif decision_cap < MIN_SEARCH_NODES:
        baseline = exhausted(1, cfg_profile.baseline_nodes)
    else:
        baseline = pool.search_sync(
            history, node_budget=min(cfg_profile.baseline_nodes, decision_cap),
            multipv=cfg_profile.multipv, clear_hash=False, phase=1, root_side=root_side,
        )
    search_results.append(baseline)
    nodes_spent = baseline.nodes_searched
    budget_exhausted = search_stops_session(baseline) or decision_cap - nodes_spent < MIN_SEARCH_NODES

    # Phase 2: Candidate discovery
    candidates = discover_candidates(
        history,
        legal_actions=legal_actions,
        played_move_uci=played_move_uci,
        baseline_search=baseline,
        player_proposed_uci=player_proposed_uci,
        hypothesis_probes_uci=hypothesis_probes_uci,
    )

    # Exact utility intervals for every legal action (board moves + draw claims)
    board_intervals: dict[str, tuple[float, float]] = {}
    decision_intervals: dict[str, tuple[float, float]] = {}
    exact_evals: dict[str, EvaluationScore] = {}
    exact_notices: set[str] = set()
    for act in legal_actions:
        if act.kind in (DecisionActionKind.CLAIM_DRAW_NOW, DecisionActionKind.CLAIM_DRAW_BY_INTENDED_MOVE):
            decision_intervals[act.action_id] = (0.5, 0.5)
            exact_evals[act.action_id] = EvaluationScore(
                eval_type=EvalType.AVAILABLE_DRAW_CLAIM,
                perspective="DECISION_MAKER",
                cp=None,
                mate_in_moves=None,
                mate_delivering=None,
                wdl=None,
                expected_score=0.5,
                tb_wdl=None,
                tb_dtz=None,
                tb_rounding_ambiguous=False,
                bound_type="EXACT",
                evidence_tag=EvidenceTag(
                    source=Source.CHESS_RULES, status=Status.VERIFIED, scope=Scope.SPECIFIC_ACTION,
                    quantifier=Quantifier.EXISTS, conditions=(act.claim_reason.value,),
                ),
            )
        elif act.move_uci is not None:
            child_hist = advance_history(history, act.move_uci)
            child_exact = exact_prober.adjudicate(
                child_hist, rule_config, root_side=root_side, perspective="DECISION_MAKER"
            )
            interval = child_exact.utility_bounds
            if child_exact.notice and interval[0] != interval[1]:
                exact_notices.add(child_exact.notice)
            if interval[0] == interval[1]:
                exact_evals[act.action_id] = child_exact.evaluation
            # A legal mating reply is a constructive loss witness even without tables.
            # Never derive exact utility from the engine mate estimate.
            if interval == (0.0, 1.0):
                board = board_from_history(child_hist)
                for reply in list(board.generate_legal_moves()):
                    if not board.gives_check(reply):
                        continue
                    board.push(reply)
                    mate = board.is_checkmate()
                    board.pop()
                    if mate:
                        proof = prove_forced_mate(child_hist, horizon_plies=1, rule_config=rule_config)
                        if proof.verdict == ProofVerdict.PROVED and verify_proof_certificate(child_hist, proof).passed:
                            interval = (0.0, 0.0)
                            mate = adjudicate_fide_terminal_score(
                                advance_history(child_hist, reply.uci()), rule_config, root_side=root_side,
                            )
                            if mate is not None:
                                exact_evals[act.action_id] = mate.evaluation.model_copy(update={
                                    "eval_type": EvalType.PROVEN_BOUNDED_MATE,
                                    "mate_in_moves": 1,
                                    "evidence_tag": EvidenceTag(
                                        source=Source.EXHAUSTIVE_PROOF, scope=Scope.SPECIFIC_ACTION,
                                        status=Status.VERIFIED, quantifier=Quantifier.EXISTS,
                                    ),
                                })
                        break
            board_intervals[act.action_id] = interval
            decision_intervals[act.action_id] = interval

    # Phase 3. Baseline rank chooses what to investigate, never the confirmed score.
    rank = {pv.moves_uci[0]: pv.multipv_rank for pv in baseline.lines if pv.moves_uci}
    plays = {a.action_id: a for a in legal_actions if a.kind == DecisionActionKind.PLAY_MOVE}
    ordered = sorted(
        (c for c in candidates if c.action.action_id in plays),
        key=lambda c: (not c.is_played_move, rank.get(c.action.move_uci, len(rank) + 1),
                       c.action.action_id),
    )
    unit = cfg_profile.confirmation_nodes
    confirmed: dict[str, SearchResult] = {}
    challenger_id = None

    def isolated_round(ids: list[str], phase: Literal[3, 5], budget: int) -> dict[str, SearchResult]:
        nonlocal nodes_spent, budget_exhausted
        results = {}
        for aid in ids:
            move = plays[aid].move_uci
            if budget_exhausted or decision_cap - nodes_spent < max(budget, MIN_SEARCH_NODES):
                search_results.append(exhausted(phase, budget, move))
                budget_exhausted = True
                break
            result = pool.search_sync(history, node_budget=budget, multipv=1,
                                      restricted_root_move=move, clear_hash=True,
                                      phase=phase, root_side=root_side)
            search_results.append(result)
            nodes_spent += result.nodes_searched
            budget_exhausted = search_stops_session(result) or decision_cap - nodes_spent < MIN_SEARCH_NODES
            if (result.status == "COMPLETE" and len(result.lines) == 1
                    and result.lines[0].moves_uci[:1] == (move,)
                    and result.lines[0].evaluation.bound_type == "EXACT"):
                results[aid] = result
        return results

    if plays and not budget_exhausted:
        if nodes_spent + unit <= decision_cap:
            challenger = pool.search_sync(history, node_budget=unit, multipv=1,
                                          clear_hash=True, phase=3, root_side=root_side)
            search_results.append(challenger)
            nodes_spent += challenger.nodes_searched
            budget_exhausted = search_stops_session(challenger) or decision_cap - nodes_spent < MIN_SEARCH_NODES
            if challenger.status == "COMPLETE" and challenger.lines and challenger.lines[0].moves_uci:
                challenger_id = "play:" + challenger.lines[0].moves_uci[0]
        else:
            search_results.append(exhausted(3, unit))
            budget_exhausted = True

    ids = [c.action.action_id for c in ordered[:max_confirm_candidates]]
    if challenger_id in plays:
        known = next((i for i, c in enumerate(candidates) if c.action.action_id == challenger_id), None)
        if known is None:
            candidates.append(CandidateMove(
                action=plays[challenger_id], discovery_sources=("unrestricted_challenger",),
                baseline_eval=None, confirmed_eval=None, confirmed_search_id=None, pv=None,
                is_played_move=False,
            ))
        else:
            candidates[known] = candidates[known].model_copy(update={"discovery_sources": tuple(sorted(
                {*candidates[known].discovery_sources, "unrestricted_challenger"}))})
        if challenger_id not in ids:
            ids.append(challenger_id)
    if not budget_exhausted:
        confirmed = isolated_round(ids, 3, unit)

    def scores(batch: dict[str, SearchResult]) -> dict[str, EvaluationScore]:
        return {aid: result.lines[0].evaluation for aid, result in batch.items()}

    phase_evals = [scores(confirmed)] if confirmed else []
    if len(confirmed) >= 2 and len(confirmed) == len(ids):
        leader = max(confirmed, key=lambda aid: _eval_rank_key(
            confirmed[aid].lines[0].evaluation, decision_intervals[aid]))
        played = f"play:{played_move_uci}"
        pair = list(dict.fromkeys([leader, played if played in confirmed else challenger_id]))
        pair = [aid for aid in pair if aid in confirmed]
        # Phase 4. Search replies at the actual child history, separate from root scores.
        # Reserve enough for a complete matched escalation before optional reply probes.
        unresolved = any(decision_intervals[aid][0] != decision_intervals[aid][1] for aid in ids)
        escalate = unresolved and (len(pair) > 1 or leader != challenger_id)
        reserve = 2 * unit * len(ids) if escalate else 0
        for aid in pair:
            if budget_exhausted or decision_cap - nodes_spent < reserve + max(cfg_profile.baseline_nodes, MIN_SEARCH_NODES):
                break
            child = advance_history(history, plays[aid].move_uci)
            if not enumerate_decision_actions(child, rule_config):
                continue
            reply = pool.search_sync(child, node_budget=cfg_profile.baseline_nodes,
                                     multipv=cfg_profile.multipv, clear_hash=True,
                                     phase=4, root_side=root_side)
            search_results.append(reply)
            nodes_spent += reply.nodes_searched
            budget_exhausted = search_stops_session(reply) or decision_cap - nodes_spent < MIN_SEARCH_NODES

        # Phase 5. Only promote a complete matched round, never mixed budgets.
        if escalate:
            if not budget_exhausted and nodes_spent + reserve <= decision_cap:
                deeper = isolated_round(ids, 5, 2 * unit)
                if len(deeper) == len(ids):
                    confirmed = deeper
                    phase_evals.append(scores(deeper))
            else:
                budget_exhausted = True
                search_results.append(exhausted(5, 2 * unit, plays[leader].move_uci))

    search_evals = scores(confirmed)
    confirmed_evals = search_evals | exact_evals
    confirmed_search_ids = {aid: r.search_id for aid, r in confirmed.items()}
    confirmed_pvs = {aid: r.lines[0] for aid, r in confirmed.items()}
    # An unrestricted score is a discovery signal. A contradiction requires
    # comparable restricted evaluations and can only affect the search verdict.
    challenger_outperformed = False
    if challenger_id in search_evals and len(phase_evals) >= 2:
        initial, final = phase_evals[0], phase_evals[-1]
        initial_ref = max(initial, key=lambda aid: _eval_rank_key(initial[aid], decision_intervals[aid]))
        if initial_ref != challenger_id:
            challenger_outperformed = (
                _eval_rank_key(final[challenger_id], decision_intervals[challenger_id])
                > _eval_rank_key(final[initial_ref], decision_intervals[initial_ref])
            )
    for snapshot in phase_evals:
        for aid, exact_eval in exact_evals.items():
            snapshot.setdefault(aid, exact_eval)

    # Pick fixed confirmed reference a_ref lexicographically
    all_confirmed_ids = sorted(confirmed_evals.keys())
    if all_confirmed_ids:
        ref_action_id = max(
            all_confirmed_ids,
            key=lambda aid: _eval_rank_key(
                confirmed_evals.get(aid),
                decision_intervals.get(aid, (0.0, 1.0)),
            ),
        )
    else:
        ref_action_id = "none"

    # Update CandidateMove records with confirmed evals
    updated_candidates: list[CandidateMove] = []
    for c in candidates:
        aid = c.action.action_id
        updated_candidates.append(
            c.model_copy(
                update={
                    "confirmed_eval": confirmed_evals.get(aid),
                    "confirmed_search_id": None if aid in exact_evals else confirmed_search_ids.get(aid),
                    "pv": confirmed_pvs.get(aid) or c.pv,
                }
            )
        )

    target_action_id = (
        f"play:{played_move_uci}"
        if played_move_uci is not None and f"play:{played_move_uci}" in decision_intervals
        else ref_action_id
    )

    stability = evaluate_search_stability(
        decision_id,
        ref_action_id=ref_action_id,
        target_action_id=target_action_id,
        phase_evals=phase_evals,
        phase_results=[r for r in search_results if r.phase in (3, 5)],
        utility_intervals=decision_intervals,
    )

    board_ref = max(
        (aid for aid in confirmed_evals if aid in board_intervals),
        key=lambda aid: _eval_rank_key(confirmed_evals[aid], board_intervals[aid]),
        default=None,
    )
    regret_board = (
        compute_regret_bounds(
            target_action_id,
            action_scope="BOARD_MOVE_ONLY",
            utility_intervals=board_intervals,
            reference_action_id=board_ref,
            ref_eval=search_evals.get(board_ref),
            action_eval=search_evals.get(target_action_id),
            challenger_outperformed=challenger_outperformed,
        )
        if target_action_id in board_intervals
        else None
    )
    regret_decision = (
        compute_regret_bounds(
            target_action_id,
            action_scope="COMPLETE_DECISION",
            utility_intervals=decision_intervals,
            reference_action_id=ref_action_id if ref_action_id in confirmed_evals else None,
            ref_eval=search_evals.get(ref_action_id),
            action_eval=search_evals.get(target_action_id),
            challenger_outperformed=challenger_outperformed,
        )
        if target_action_id in decision_intervals
        else None
    )

    return AdaptiveDecisionAnalysis(
        decision_id=decision_id,
        reference_action_id=ref_action_id,
        candidates=tuple(updated_candidates),
        search_results=tuple(search_results),
        stability=stability,
        regret_board=regret_board,
        regret_decision=regret_decision,
        nodes_spent=nodes_spent,
        budget_exhausted=budget_exhausted,
        exact_notices=tuple(sorted(exact_notices)),
    )


__all__ = [
    "AdaptiveDecisionAnalysis",
    "SearchCancelled",
    "StockfishPool",
    "StockfishWorker",
    "MIN_SEARCH_NODES",
    "search_stops_session",
    "assemble_coherent_snapshot",
    "parse_uci_info_line",
    "resolve_verified_stockfish_binary",
    "run_adaptive_decision_analysis",
    "search_budget_observations",
    "uci_position_command",
    "validate_pv_on_fresh_board",
]
