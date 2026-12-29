"""Run production game analysis serially and measure its local resource use."""

from __future__ import annotations

import hashlib
from pathlib import Path
import platform
import threading
import time

import psutil
from starlette.datastructures import State

from chess_coach.api.routes_analysis import AnalyzeGameRequest, _run_game_job
from chess_coach.api.routes_jobs import AnalysisJob
from chess_coach.config import load_settings
from chess_coach.ingest import ingest_pgn
from chess_coach.stockfish import StockfishPool


class MeasuredStockfishPool(StockfishPool):
    """Count real synchronous UCI calls and the nodes reported by each result."""

    def __init__(self):
        super().__init__(pool_size=1)
        self.calls = 0
        self.nodes = 0

    def search_sync(self, *args, **kwargs):
        self.calls += 1
        result = super().search_sync(*args, **kwargs)
        self.nodes += result.nodes_searched
        return result


def _cpu_name():
    if platform.system() == "Windows":
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            return winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
    return platform.processor() or platform.machine()


def profile_games(paths: list[Path]):
    workloads = []
    histories = set()
    for path in paths:
        pgn = path.read_bytes()
        req = AnalyzeGameRequest(pgn=pgn.decode("utf-8-sig"), stockfish_enabled=True, maia3_enabled=True)
        game = ingest_pgn(req.pgn, is_ephemeral=True)
        if not game.moves_uci or game.context.game_id in histories:
            raise ValueError("profiling requires distinct, nonempty games")
        histories.add(game.context.game_id)
        workloads.append((path.name, hashlib.sha256(pgn).hexdigest(), req, game))
    if len(workloads) < 2:
        raise ValueError("profiling requires two or more games")

    process = psutil.Process()
    wall_start, cpu_start = time.perf_counter(), time.process_time()
    per_game = []
    peak_rss = 0
    stop_sampling = threading.Event()
    with MeasuredStockfishPool() as pool:
        workers = [psutil.Process(pid) for pid in pool.worker_pids() if pid is not None]
        if len(workers) != 1:
            raise RuntimeError("profiling requires exactly one real Stockfish worker")

        def sample():
            nonlocal peak_rss
            try:
                peak_rss = max(peak_rss, sum(proc.memory_info().rss for proc in (process, *workers)))
            except psutil.NoSuchProcess:
                stop_sampling.set()

        def sampler():
            sample()
            while not stop_sampling.wait(0.01):
                sample()

        monitor = threading.Thread(target=sampler, name="profile-rss")
        monitor.start()
        state = State()
        state.settings = load_settings()
        state.stockfish_pool = pool
        state.stockfish_init_lock = threading.Lock()
        state.maia_init_lock = threading.Lock()
        try:
            for filename, digest, request, game in workloads:
                job = AnalysisJob(game.context.game_id, game.context.game_id, True)
                calls, nodes = pool.calls, pool.nodes
                start = time.perf_counter()
                _run_game_job(job, request, state)
                result = job.result
                if stop_sampling.is_set() or pool.worker_pids() != tuple(worker.pid for worker in workers):
                    raise RuntimeError("Stockfish worker changed during profiling")
                if job.status != "COMPLETED" or not result:
                    raise RuntimeError(f"production game analysis failed for {filename}")
                if result["degradation_tier"] != "FULL_DETERMINISTIC":
                    raise RuntimeError(f"required local engines were unavailable for {filename}")
                if result["nodes_spent"] != pool.nodes - nodes or pool.calls == calls:
                    raise RuntimeError(f"UCI telemetry disagrees with game accounting for {filename}")
                per_game.append({
                    "file": filename, "sha256": digest, "decisions": len(result["decisions"]),
                    "wall_s": time.perf_counter() - start, "sf_calls": pool.calls - calls,
                    "nodes": pool.nodes - nodes, "degradation_tier": result["degradation_tier"],
                })
            worker_cpu_s = 0.0
            for worker in workers:
                times = worker.cpu_times()
                worker_cpu_s += times.user + times.system
        finally:
            stop_sampling.set()
            monitor.join()

    return {
        "kind": "local_hardware_profile", "cpu": _cpu_name(), "platform": platform.platform(),
        "physical_cores": psutil.cpu_count(logical=False), "logical_cores": psutil.cpu_count(),
        "ram_bytes": psutil.virtual_memory().total, "mode": str(state.maia3_engine.device),
        "games": len(per_game), "wall_s": time.perf_counter() - wall_start,
        "cpu_s": time.process_time() - cpu_start + worker_cpu_s,
        "peak_rss_mb": peak_rss / 2**20, "rss_sample_interval_s": 0.01,
        "sf_calls": pool.calls, "nodes": pool.nodes, "workloads": per_game,
    }
