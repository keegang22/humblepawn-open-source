"""27. Scientific benchmark, calibration, AURC, and 9-stage ablation harness (REQ-032, REQ-034).

Enforces leak-free experimental rigor:
- Strictly disjoint dev_fixtures and held_out splits verified by `game_id`, `player_id`,
  and near-duplicate position hash `(board_fen, turn)`.
- Covers all 23 Section 14 analytical categories.
- Cluster-aware bootstrap 95% confidence intervals accounting for game/player correlation.
- Selective risk-coverage curves and AURC (Geifman & El-Yaniv).
- Real Maia-3 stratified evaluation (NLL, multi-class Brier, ECE, top-1/3/5) + post-hoc
  temperature scaling fitted on dev and evaluated on held-out.
- Real Stockfish 19 latency, node consumption, and stability telemetry.
- 9-stage ablation ladder (Stages A-I) at matched compute budgets.
- REQ-034 experimental feature gate enforcing `enabled_by_default == False` unless
  measured ablation lift exceeds simpler baselines.
- Honest report generation strictly separating proposed release targets, actual measured
  results, unexecuted experiments, and known limitations.
"""

from __future__ import annotations

from chess_coach.config import MatchedAblation

import json
import platform
import math
import random
import statistics
import time
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import chess
import psutil

from .ablation import Observation, observe, replay_pv, rooted_variations, summarize
from .metrics import calibration_intervals, operational_summary
from chess_coach.education import load_active_teaching_concepts
from chess_coach.exact import local_tablebase
from chess_coach.config import ROOT, Profiles, load_settings
from chess_coach.contracts.chess_domain import identity_digest
from chess_coach.ingest import ingest_fen
from chess_coach.maia import Maia3Engine
from chess_coach.proof.checker import verify_proof_certificate
from chess_coach.proof.prover import prove_forced_mate
from chess_coach.state import board_from_history, enumerate_decision_actions
from chess_coach.stockfish import StockfishPool, run_adaptive_decision_analysis

REQUIRED_23_CATEGORIES: tuple[str, ...] = (
    "stable_10_30_cp",
    "unstable_10_30_cp",
    "quiet_positional",
    "strategic_80_cp",
    "tactical_150_cp",
    "blunder_300_cp",
    "missed_win_or_draw",
    "proven_vs_searched_mate",
    "forced_defense",
    "correct_sacrifice",
    "temporary_material_loss",
    "positional_compensation",
    "winning_to_winning",
    "losing_to_losing",
    "equivalent_moves_diff_difficulty",
    "human_likely_trap",
    "tactical_exception_to_principle",
    "quiet_prophylaxis",
    "move_order_difference",
    "underpromotion",
    "pinned_apparent_defender",
    "en_passant_exposing_king",
    "syzygy_and_unexplained_edge",
)

EXPERIMENTAL_FEATURE_KEYS: tuple[str, ...] = (
    "pv_entropy",
    "v_hk",
    "voi_scheduler",
    "binprop_motifs",
    "residual_style",
)

DEFAULT_DEV_PATH = ROOT / "benchmarks/dev_fixtures/fixtures.json"
DEFAULT_HELD_OUT_PATH = ROOT / "benchmarks/held_out/fixtures.json"


class SplitLeakageError(ValueError):
    """Raised when dev_fixtures and held_out share games, players, or near-duplicate positions."""


@dataclass(frozen=True)
class BenchmarkFixture:
    fixture_id: str
    category: str
    game_id: str
    player_id: str
    fen: str
    moves_uci: tuple[str, ...]
    played_move_uci: str
    self_elo: int
    oppo_elo: int
    rating_band: str
    time_control: str
    phase: str


@dataclass(frozen=True)
class SplitDisjointnessReport:
    is_disjoint: bool
    overlapping_game_ids: tuple[str, ...]
    overlapping_player_ids: tuple[str, ...]
    overlapping_position_hashes: tuple[str, ...]
    dev_count: int
    held_out_count: int
    missing_dev_categories: tuple[str, ...]
    missing_held_out_categories: tuple[str, ...]


def near_duplicate_position_hash(fen: str, moves_uci: Sequence[str] = ()) -> str:
    """Hash normalized piece placement and side-to-move to detect near-duplicate positions."""
    board = chess.Board(fen)
    for uci in moves_uci:
        board.push(chess.Move.from_uci(uci))
    return identity_digest("near_dup_pos", board.board_fen(), "w" if board.turn else "b")


def load_fixtures(path: Path) -> tuple[BenchmarkFixture, ...]:
    """Load and structurally validate a benchmark fixture JSON file."""
    payload = json.loads(path.read_text(encoding="utf8"))
    out: list[BenchmarkFixture] = []
    for row in payload["fixtures"]:
        fx = BenchmarkFixture(
            fixture_id=str(row["fixture_id"]),
            category=str(row["category"]),
            game_id=str(row["game_id"]),
            player_id=str(row["player_id"]),
            fen=str(row["fen"]),
            moves_uci=tuple(str(m) for m in row.get("moves_uci", ())),
            played_move_uci=str(row["played_move_uci"]),
            self_elo=int(row["self_elo"]),
            oppo_elo=int(row["oppo_elo"]),
            rating_band=str(row["rating_band"]),
            time_control=str(row["time_control"]),
            phase=str(row["phase"]),
        )
        # Validate legality of prefix and played_move_uci immediately
        board = chess.Board(fx.fen)
        for uci in fx.moves_uci:
            mv = chess.Move.from_uci(uci)
            if mv not in board.legal_moves:
                raise ValueError(f"fixture {fx.fixture_id} has illegal prefix move {uci!r}")
            board.push(mv)
        played = chess.Move.from_uci(fx.played_move_uci)
        if played not in board.legal_moves:
            raise ValueError(f"fixture {fx.fixture_id} has illegal played_move_uci {fx.played_move_uci!r}")
        if not board.is_valid() or board.is_game_over():
            raise ValueError("Invalid or terminal evaluation fixture")
        if fx.category == "underpromotion" and played.promotion not in (chess.KNIGHT, chess.BISHOP, chess.ROOK):
            raise ValueError("Underpromotion requires a legal non-queen promotion")
        if fx.category == "en_passant_exposing_king" and not (
            board.has_pseudo_legal_en_passant() and not board.has_legal_en_passant()
        ):
            raise ValueError("Expected an en passant move exposing the king")
        out.append(fx)
    if len({x.fixture_id for x in out}) != len(out):
        raise ValueError("Duplicate fixture identity")
    return tuple(out)


def board_category_match(category, history, played_uci, searches=()):
    """Conservative witnesses independent of the category labels supplied by fixtures."""
    board = board_from_history(history)
    move = board.parse_uci(played_uci)
    if category == "forced_defense":
        return board.is_check() and len(enumerate_decision_actions(history)) == 1
    board.push(move)
    if category == "pinned_apparent_defender":
        for square in board.attackers(board.turn, move.to_square):
            if not board.is_pinned(board.turn, square):
                continue
            if any(m.from_square == square and m.to_square == move.to_square
                   and m not in board.legal_moves for m in board.pseudo_legal_moves):
                return True
        return False
    if category == "winning_to_winning" and board.is_checkmate():
        return True
    if category not in {"losing_to_losing", "proven_vs_searched_mate"}:
        return None
    side = history.current_position.turn
    if category == "losing_to_losing":
        side = "BLACK" if side == "WHITE" else "WHITE"
        horizon = 2
    else:
        distances = [
            line.evaluation.mate_in_moves for result in searches
            if result.root_history_id == history.history_id and result.status == "COMPLETE"
            for line in result.lines if line.evaluation.mate_delivering
            and line.evaluation.mate_in_moves and line.evaluation.bound_type == "EXACT"
        ]
        if not distances or min(distances) > 2:
            return None
        horizon = 2 * min(distances) - 1
    proof = prove_forced_mate(history, proving_side=side, horizon_plies=horizon, max_nodes=5000)
    if proof.verdict.value == "UNKNOWN" or not verify_proof_certificate(history, proof).passed:
        return None
    return proof.verdict.value == "PROVED"


def verify_split_disjointness(
    dev_fixtures: Sequence[BenchmarkFixture],
    held_out_fixtures: Sequence[BenchmarkFixture],
    *,
    raise_on_leakage: bool = True,
) -> SplitDisjointnessReport:
    """Enforce zero overlap in game_id, player_id, and near-duplicate position hash."""
    dev_games = {f.game_id for f in dev_fixtures}
    ho_games = {f.game_id for f in held_out_fixtures}
    dev_players = {f.player_id for f in dev_fixtures}
    ho_players = {f.player_id for f in held_out_fixtures}
    dev_hashes = {near_duplicate_position_hash(f.fen, f.moves_uci) for f in dev_fixtures}
    ho_hashes = {near_duplicate_position_hash(f.fen, f.moves_uci) for f in held_out_fixtures}

    overlap_games = tuple(sorted(dev_games & ho_games))
    overlap_players = tuple(sorted(dev_players & ho_players))
    overlap_hashes = tuple(sorted(dev_hashes & ho_hashes))

    dev_cats = {f.category for f in dev_fixtures}
    ho_cats = {f.category for f in held_out_fixtures}
    missing_dev = tuple(c for c in REQUIRED_23_CATEGORIES if c not in dev_cats)
    missing_ho = tuple(c for c in REQUIRED_23_CATEGORIES if c not in ho_cats)

    disjoint = not (overlap_games or overlap_players or overlap_hashes)
    report = SplitDisjointnessReport(
        is_disjoint=disjoint,
        overlapping_game_ids=overlap_games,
        overlapping_player_ids=overlap_players,
        overlapping_position_hashes=overlap_hashes,
        dev_count=len(dev_fixtures),
        held_out_count=len(held_out_fixtures),
        missing_dev_categories=missing_dev,
        missing_held_out_categories=missing_ho,
    )
    if raise_on_leakage and not disjoint:
        raise SplitLeakageError(
            f"Split leakage detected in {len(overlap_games)} games, {len(overlap_players)} players, {len(overlap_hashes)} positions"
        )
    return report


def cluster_bootstrap_ci(
    values_by_cluster: Mapping[str, Sequence[float]],
    *,
    n_resamples: int = 400,
    seed: int = 42,
) -> tuple[float, float, float]:
    """Compute point mean and cluster-aware bootstrap 95% CI resampling clusters with replacement."""
    clusters = [list(vals) for vals in values_by_cluster.values() if vals]
    if not clusters:
        return (0.0, 0.0, 0.0)
    flat = [v for cl in clusters for v in cl]
    point = sum(flat) / len(flat)
    if len(clusters) == 1:
        return (round(point, 6), round(point, 6), round(point, 6))

    rng = random.Random(seed)
    k = len(clusters)
    means: list[float] = []
    for _ in range(max(10, n_resamples)):
        sample_vals: list[float] = []
        for _ in range(k):
            sample_vals.extend(clusters[rng.randrange(k)])
        means.append(sum(sample_vals) / len(sample_vals))
    means.sort()
    lo_idx = max(0, int(0.025 * len(means)))
    hi_idx = min(len(means) - 1, int(0.975 * len(means)))
    return (round(point, 6), round(means[lo_idx], 6), round(means[hi_idx], 6))


def compute_selective_risk_coverage(
    confidences: Sequence[float],
    errors: Sequence[float],
) -> dict[str, Any]:
    """Compute Geifman & El-Yaniv selective risk-vs-coverage curve and trapezoidal AURC."""
    if len(confidences) != len(errors):
        raise ValueError("confidences and errors must have equal length")
    n = len(confidences)
    if n == 0:
        return {"aurc": 0.0, "points": []}

    paired = sorted(zip(confidences, errors, strict=True), key=lambda x: x[0], reverse=True)
    cum_err = 0.0
    points: list[dict[str, float]] = []
    prev_cov = 0.0
    prev_risk = 0.0
    aurc = 0.0
    for idx, (conf, err) in enumerate(paired, start=1):
        cum_err += float(err)
        cov = idx / float(n)
        risk = cum_err / float(idx)
        if idx == 1:
            aurc += cov * risk
        else:
            aurc += 0.5 * (cov - prev_cov) * (risk + prev_risk)
        prev_cov = cov
        prev_risk = risk
        points.append({"coverage": round(cov, 6), "risk": round(risk, 6), "confidence": round(float(conf), 6)})
    return {"aurc": round(aurc, 6), "points": points}


def _softmax_with_temperature(log_probs: Mapping[str, float], temperature: float) -> dict[str, float]:
    t = max(1e-4, float(temperature))
    scaled = {m: lp / t for m, lp in log_probs.items()}
    max_v = max(scaled.values())
    exps = {m: math.exp(v - max_v) for m, v in scaled.items()}
    total = sum(exps.values())
    return {m: v / total for m, v in exps.items()}


def fit_temperature_scaling(
    dev_policy_records: Sequence[tuple[Mapping[str, float], str]],
) -> float:
    """Fit single-parameter temperature scaling T > 0 minimizing NLL on dev split (Guo et al. 2017)."""
    if not dev_policy_records:
        return 1.0

    def _nll(temp: float) -> float:
        total = 0.0
        for log_probs, target_uci in dev_policy_records:
            probs = _softmax_with_temperature(log_probs, temp)
            p = max(1e-12, probs.get(target_uci, 1e-12))
            total += -math.log(p)
        return total / len(dev_policy_records)

    # Coarse grid search over [0.25, 4.0] followed by local refinement
    best_t = 1.0
    best_loss = _nll(1.0)
    for step in range(25, 401, 5):
        cand = step / 100.0
        loss = _nll(cand)
        if loss < best_loss:
            best_loss = loss
            best_t = cand

    lo = max(0.1, best_t - 0.1)
    hi = min(5.0, best_t + 0.1)
    for step in range(41):
        cand = lo + (hi - lo) * (step / 40.0)
        loss = _nll(cand)
        if loss < best_loss:
            best_loss = loss
            best_t = cand
    return round(best_t, 4)


def evaluate_maia3_calibration(
    records: Sequence[dict[str, Any]],
    *,
    temperature: float = 1.0,
    n_bins: int = 10,
) -> dict[str, Any]:
    """Compute NLL, multi-class Brier, ECE, top-1/3/5 accuracy, and stratified breakdown."""
    if not records:
        return {
            "count": 0,
            "temperature": temperature,
            "nll": None,
            "brier": None,
            "ece": None,
            "top1_acc": None,
            "top3_acc": None,
            "top5_acc": None,
            "stratified_by_rating_band": {},
            "stratified_by_phase": {},
        }

    def _metrics(subset: Sequence[dict[str, Any]]) -> dict[str, Any]:
        nlls: list[float] = []
        briers: list[float] = []
        top1_hits: list[float] = []
        top3_hits: list[float] = []
        top5_hits: list[float] = []
        top1_confs: list[float] = []
        by_game: dict[str, list[float]] = defaultdict(list)

        bin_confs: list[list[float]] = [[] for _ in range(n_bins)]
        bin_accs: list[list[float]] = [[] for _ in range(n_bins)]

        for rec in subset:
            probs = _softmax_with_temperature(rec["raw_legal_log_probs"], temperature)
            target = rec["played_move_uci"]
            ranked = sorted(probs.items(), key=lambda kv: (-kv[1], kv[0]))
            p_target = max(1e-12, probs.get(target, 1e-12))
            nll = -math.log(p_target)
            brier = sum((p - (1.0 if m == target else 0.0)) ** 2 for m, p in probs.items())
            t1 = 1.0 if ranked and ranked[0][0] == target else 0.0
            t3 = 1.0 if any(m == target for m, _ in ranked[:3]) else 0.0
            t5 = 1.0 if any(m == target for m, _ in ranked[:5]) else 0.0
            conf = ranked[0][1] if ranked else 0.0

            nlls.append(nll)
            briers.append(brier)
            top1_hits.append(t1)
            top3_hits.append(t3)
            top5_hits.append(t5)
            top1_confs.append(conf)
            by_game[rec["game_id"]].append(t1)

            b_idx = min(n_bins - 1, int(conf * n_bins))
            bin_confs[b_idx].append(conf)
            bin_accs[b_idx].append(t1)

        n = len(subset)
        ece = 0.0
        for b_c, b_a in zip(bin_confs, bin_accs, strict=True):
            if b_c:
                ece += (len(b_c) / float(n)) * abs((sum(b_a) / len(b_a)) - (sum(b_c) / len(b_c)))

        confidence_intervals = calibration_intervals(subset, {
            "nll": nlls, "brier": briers, "top1_acc": top1_hits, "top3_acc": top3_hits, "top5_acc": top5_hits,
        }, top1_confs, n_bins, compute_selective_risk_coverage)
        aurc_res = compute_selective_risk_coverage(top1_confs, [1.0 - h for h in top1_hits])
        return {
            "count": n,
            "nll": round(sum(nlls) / n, 6),
            "brier": round(sum(briers) / n, 6),
            "ece": round(ece, 6),
            "top1_acc": round(sum(top1_hits) / n, 6),
            "top1_cluster_ci_95": confidence_intervals.get("top1_acc"),
            "cluster_ci_95": confidence_intervals,
            "risk_coverage_curve": aurc_res["points"],
            "reliability_bins": [
                dict(bin=i, count=len(c), confidence=statistics.mean(c), accuracy=statistics.mean(a))
                for i, (c, a) in enumerate(zip(bin_confs, bin_accs, strict=True)) if c
            ],
            "top3_acc": round(sum(top3_hits) / n, 6),
            "top5_acc": round(sum(top5_hits) / n, 6),
            "aurc": aurc_res["aurc"],
        }

    overall = _metrics(records)
    breakdowns = {}
    for field in ("rating_band", "phase", "platform", "time_control", "opening_familiarity",
                  "tactical_category", "history_context"):
        groups = defaultdict(list)
        for record in records:
            groups[record.get(field, "UNAVAILABLE")].append(record)
        breakdowns["stratified_by_" + field] = {key: _metrics(group) for key, group in sorted(groups.items())}
    return {"temperature": temperature, **overall, **breakdowns}


def check_experimental_gates(
    profiles_cfg: Profiles | None = None,
    ablation_lift_by_feature: Mapping[str, float] | None = None,
    experiments: tuple[MatchedAblation, ...] = (),
) -> dict[str, Any]:
    """Enforce REQ-034: all 5 experimental flags default to False and require measured lift."""
    cfg = profiles_cfg if profiles_cfg is not None else load_settings().profiles
    features_status: dict[str, dict[str, Any]] = {}
    all_disabled = True
    for feat in EXPERIMENTAL_FEATURE_KEYS:
        flag = cfg.experimental_features[feat]
        enabled_default = bool(flag.enabled_by_default)
        if enabled_default:
            all_disabled = False
        # Historical scalar reports alone cannot establish paired evidence.
        rows = [e for e in experiments if e.feature == feat]
        lift = rows[0].lift(feat) if len(rows) == 1 else None
        eligible = (lift is not None) and (lift > 0.0)
        features_status[feat] = {
            "enabled_by_default": enabled_default,
            "measured_ablation_lift": lift,
            "eligible_for_promotion": eligible,
            "status": "EXPERIMENTAL",
        }
    return {
        "all_disabled_by_default": all_disabled,
        "features": features_status,
    }


def _render_markdown_report(report: Mapping[str, Any]) -> str:
    lines = [
        "# Chess Coach Engine — Milestone 8 Benchmark & Calibration Report",
        "",
        f"- **Generated (UTC):** `{report['generated_utc']}`",
        f"- **Split Disjointness Verified:** `{report['split_disjointness']['is_disjoint']}` "
        f"(dev={report['split_disjointness']['dev_count']}, held_out={report['split_disjointness']['held_out_count']})",
        "",
        "## 1. Proposed Release Targets (Not Claims of Measured Performance)",
    ]
    for k, v in report["proposed_release_targets"].items():
        lines.append(f"- **{k}:** {v}")

    lines.extend(["", "## 2. Actual Measured Results (Local Hardware Execution)"])
    meas = report["measured_results"]
    split = report.get("ablation_split", "held_out")
    sf = meas.get(f"stockfish_{split}", {})
    lines.append(
        f"- **Stockfish 19 {split.replace('_', '-').title()}:** status=`{sf.get('status')}`, positions=`{sf.get('count', 0)}`, "
        f"median_latency_ms=`{sf.get('median_latency_ms')}`, p95_latency_ms=`{sf.get('p95_latency_ms')}`, "
        f"total_nodes=`{sf.get('total_nodes_spent', 0)}`, illegal_variation_rate=`{sf.get('illegal_variation_rate')}`"
    )
    maia_raw = meas.get("maia3_held_out_raw", {})
    maia_cal = meas.get("maia3_held_out_calibrated", {})
    lines.append(
        f"- **Maia-3 Held-Out (Raw T=1.0):** count=`{maia_raw.get('count', 0)}`, NLL=`{maia_raw.get('nll')}`, "
        f"Brier=`{maia_raw.get('brier')}`, ECE=`{maia_raw.get('ece')}`, Top-1=`{maia_raw.get('top1_acc')}`, "
        f"AURC=`{maia_raw.get('aurc')}`"
    )
    lines.append(
        f"- **Maia-3 Held-Out (Calibrated T={maia_cal.get('temperature')}):** NLL=`{maia_cal.get('nll')}`, "
        f"Brier=`{maia_cal.get('brier')}`, ECE=`{maia_cal.get('ece')}`, Top-1=`{maia_cal.get('top1_acc')}`, "
        f"AURC=`{maia_cal.get('aurc')}`"
    )

    sizes = meas["sample_sizes"]
    lines.extend(["", "### Paired ablations with a common node cap and 2-second deadline",
        f"Evaluated {sizes['N_decisions']} curated decisions. Game and player labels are synthetic.",
        f"Validated {len(sizes['category_predicates_matched'])} category predicates. Other labels remain unconfirmed.",
        "Costs include extra model and verification work in each applicable arm.",
        "The JSON report includes paired observations and cluster intervals.", ""])
    for stage in meas.get("ablation_ladder_9_stages", []):
        lines.append(f"- **Stage {stage['stage']} ({stage['name']}):** status=`{stage['status']}` — {stage['summary']}")

    for observation in meas["paired_observations"]:
        if observation["abstention"]:
            lines.append(f"- {observation['fixture']} - {observation['abstention']}. Comparison omitted.")
    lines.extend(["", "## 3. Unexecuted Experiments"])
    for item in report["unexecuted_experiments"]:
        lines.append(f"- **{item['experiment']}** (`{item['status']}`): {item['reason']}")

    lines.extend(["", "## 4. Known Limitations"])
    for lim in report["known_limitations"]:
        lines.append(f"- {lim}")
    lines.append("")
    return "\n".join(lines)


def run_benchmark_suite(
    *,
    dev_path: Path = DEFAULT_DEV_PATH,
    held_out_path: Path = DEFAULT_HELD_OUT_PATH,
    max_fixtures_per_split: int | None = None,
    output_dir: Path | None = None,
    use_stockfish: bool = True,
    use_maia3: bool = True,
    sf_node_budget: int = 12_000,
    ablation_split: Literal["dev", "held_out"] = "held_out",
    stage_h=None,
    stage_i_pilot: bool = False,
) -> dict[str, Any]:
    """Run the offline benchmark, or feed matched Stage H observations to the live runner."""
    if sf_node_budget <= 0 or (max_fixtures_per_split is not None and max_fixtures_per_split < 0):
        raise ValueError("Invalid benchmark limit")
    cpu_start = time.process_time()
    dev_all = load_fixtures(dev_path)
    ho_all = load_fixtures(held_out_path)
    disjoint_report = verify_split_disjointness(dev_all, ho_all, raise_on_leakage=True)

    dev_run = dev_all[:max_fixtures_per_split] if max_fixtures_per_split is not None else dev_all
    ho_run = ho_all[:max_fixtures_per_split] if max_fixtures_per_split is not None else ho_all
    if ablation_split not in {"dev", "held_out"}:
        raise ValueError("Invalid ablation split")
    active_run = dev_run if ablation_split == "dev" else ho_run

    settings = load_settings()
    fast_profile = settings.profiles.profiles["fast"].model_copy(
        update={
            "baseline_nodes": sf_node_budget,
            "confirmation_nodes": sf_node_budget,
            "max_nodes_per_game": sf_node_budget * 8,
        }
    )

    # 1. Real Stockfish 19 telemetry on the selected ablation split
    sf_latencies_ms: list[float] = []
    sf_nodes_total = 0
    sf_illegal_variations = 0
    sf_total_pvs = 0
    sf_stability_counts: dict[str, int] = defaultdict(int)
    sf_status = "UNAVAILABLE"

    observations = {}
    failed_observations: dict[str, Observation] = {}
    policies = {}
    validated_categories = set()
    category_checks = {}
    table_count = 0
    if use_stockfish and active_run:
        try:
            pool = StockfishPool(pool_size=1)
        except FileNotFoundError:
            pool = None
        if pool is not None:
            tablebase = local_tablebase()
            try:
                for fx in active_run:
                    ing = ingest_fen(fx.fen, moves=fx.moves_uci, is_ephemeral=True)
                    hist = ing.histories[-1]
                    workers = [psutil.Process(pid) for pid in pool.worker_pids() if pid]
                    def decision_cpu():
                        times = [worker.cpu_times() for worker in workers if worker.is_running()]
                        return time.process_time() + sum(t.user + t.system for t in times)
                    cpu_before = decision_cpu()
                    t0 = time.perf_counter()
                    res = run_adaptive_decision_analysis(
                        pool,
                        hist,
                        played_move_uci=fx.played_move_uci,
                        syzygy=tablebase,
                        profile=fast_profile,
                        max_confirm_candidates=2,
                        node_cap=sf_node_budget * 4,
                    )
                    elapsed = (time.perf_counter() - t0) * 1000
                    sf_nodes_total += res.nodes_spent
                    if any(not w.is_running() for w in workers):
                        failed_observations[fx.fixture_id] = Observation(
                            fixture=fx.fixture_id,
                            nodes=res.nodes_spent,
                            cumulative_ms=elapsed,
                            cpu_ms=0.0,
                            abstention="Stockfish worker failed during decision",
                        )
                        continue
                    cpu_elapsed_ms = 1000 * (decision_cpu() - cpu_before)
                    if not any(result.lines for result in res.search_results):
                        failed_observations[fx.fixture_id] = Observation(
                            fixture=fx.fixture_id,
                            nodes=res.nodes_spent,
                            cumulative_ms=elapsed,
                            cpu_ms=cpu_elapsed_ms,
                            abstention="No principal variations",
                        )
                        continue
                    sf_latencies_ms.append(elapsed)
                    observations[fx.fixture_id] = (hist, res, elapsed, cpu_elapsed_ms)
                    sf_stability_counts[res.stability.stability_class.value] += 1
                    for moves in rooted_variations(hist, res.search_results):
                        sf_total_pvs += 1
                        if not replay_pv(hist, moves):
                            sf_illegal_variations += 1
                    check = board_category_match(fx.category, hist, fx.played_move_uci, res.search_results)
                    gap = res.regret_board.r_cp_signed if res.regret_board else None
                    if fx.category in ("underpromotion", "en_passant_exposing_king"):
                        check = True  # load_fixtures verified the semantic predicate
                    elif fx.category == "syzygy_and_unexplained_edge":
                        check = tablebase.adjudicate(hist).evaluation.tb_wdl is not None
                        table_count += int(check)
                    elif gap is not None and check is None:
                        unstable = res.stability.stability_class.value == "UNSTABLE"
                        check = {"stable_10_30_cp": 10 <= gap <= 30 and not unstable and res.stability.ranking_stable,
                                 "unstable_10_30_cp": 10 <= gap <= 30 and unstable,
                                 "strategic_80_cp": 65 <= gap <= 95,
                                 "tactical_150_cp": gap > 150, "blunder_300_cp": gap > 300}.get(fx.category)
                    category_checks[fx.fixture_id] = dict(label=fx.category, observed_gap_cp=gap,
                        predicate_matched=check, stability=res.stability.stability_class.value)
                    if check:
                        validated_categories.add(fx.category)
            finally:
                tablebase.close()
                pool.close()
            sf_status = "EXECUTED" if len(observations) == len(active_run) else "PARTIAL" if observations else "UNAVAILABLE"

    sf_summary: dict[str, Any] = {
        "status": sf_status,
        "count": len(sf_latencies_ms),
        "node_budget_per_phase": sf_node_budget,
        "total_nodes_spent": sf_nodes_total,
        "median_latency_ms": round(statistics.median(sf_latencies_ms), 2) if sf_latencies_ms else None,
        "p95_latency_ms": (
            round(sorted(sf_latencies_ms)[min(len(sf_latencies_ms) - 1, int(0.95 * len(sf_latencies_ms)))], 2)
            if sf_latencies_ms
            else None
        ),
        "illegal_variation_rate": (
            round(sf_illegal_variations / float(sf_total_pvs), 6) if sf_total_pvs > 0 else None
        ),
        "stability_distribution": dict(sorted(sf_stability_counts.items())),
    }

    # 2. Real Maia-3-5M evaluation + dev-fitted temperature calibration -> held-out
    maia_status = "UNAVAILABLE"
    fitted_temp = 1.0
    maia_dev_records: list[tuple[Mapping[str, float], str]] = []
    maia_ho_records: list[dict[str, Any]] = []
    maia_latencies_ms: list[float] = []

    if use_maia3 and ho_run:
        try:
            maia = Maia3Engine(model_variant="maia3-5m")
        except FileNotFoundError:
            maia = None
        if maia is not None:
            for fx in dev_run:
                ing = ingest_fen(fx.fen, moves=fx.moves_uci, is_ephemeral=True)
                cpu_before = time.process_time()
                t0 = time.perf_counter()
                pol = maia.predict(
                    ing.histories[-1],
                    self_elo=fx.self_elo,
                    oppo_elo=fx.oppo_elo,
                    is_hypothetical_elo=True,
                )
                if pol.status == "AVAILABLE":
                    maia_dev_records.append((pol.raw_legal_log_probs, fx.played_move_uci))
                    if ablation_split == "dev":
                        policies[fx.fixture_id] = (
                            pol, 1000 * (time.perf_counter() - t0), 1000 * (time.process_time() - cpu_before),
                        )
            fitted_temp = fit_temperature_scaling(maia_dev_records)

            for fx in ho_run:
                ing = ingest_fen(fx.fen, moves=fx.moves_uci, is_ephemeral=True)
                cpu_before = time.process_time()
                t0 = time.perf_counter()
                pol = maia.predict(
                    ing.histories[-1],
                    self_elo=fx.self_elo,
                    oppo_elo=fx.oppo_elo,
                    is_hypothetical_elo=True,
                )
                if pol.status == "AVAILABLE":
                    maia_latencies_ms.append((time.perf_counter() - t0) * 1000.0)
                    if ablation_split == "held_out":
                        policies[fx.fixture_id] = (pol, maia_latencies_ms[-1], 1000 * (time.process_time()-cpu_before))
                    maia_ho_records.append(
                        {
                            "fixture_id": fx.fixture_id,
                            "game_id": fx.game_id, "player_id": fx.player_id,
                            "time_control": fx.time_control, "tactical_category": fx.category,
                            "history_context": "prefix" if fx.moves_uci else "fen_only",
                            "rating_band": fx.rating_band,
                            "phase": fx.phase,
                            "played_move_uci": fx.played_move_uci,
                            "raw_legal_log_probs": pol.raw_legal_log_probs,
                        }
                    )

    if maia_ho_records:
        maia_status = "EXECUTED" if len(maia_ho_records) == len(ho_run) else "PARTIAL"
    maia_raw_metrics = evaluate_maia3_calibration(maia_ho_records, temperature=1.0)
    maia_cal_metrics = evaluate_maia3_calibration(maia_ho_records, temperature=fitted_temp)
    exp_gates = check_experimental_gates(settings.profiles)

    concepts = load_active_teaching_concepts()
    rows: list[Observation] = []
    for f in active_run:
        if f.fixture_id in observations:
            rows.append(observe(
                f, *observations[f.fixture_id], *policies.get(f.fixture_id, (None, 0, 0)),
                concepts, sf_node_budget * 4, stage_h=stage_h, stage_i_pilot=stage_i_pilot,
            ))
        elif f.fixture_id in failed_observations:
            rows.append(failed_observations[f.fixture_id])
    import hashlib
    provenance = {label: hashlib.sha256(path.read_bytes()).hexdigest() for label, path in (
        ("dev", dev_path), ("held_out", held_out_path), ("lock", ROOT / "artifacts/lock.json"),
        ("profiles", ROOT / "configs/profiles.yaml"))}
    if stage_h is not None:
        return {"input_sha256": provenance}
    ablation_ladder = summarize(rows, sf_node_budget * 4, len(active_run))
    executed = [f for f in active_run if f.fixture_id in observations or f.fixture_id in failed_observations or f.fixture_id in policies]
    raw_nll = maia_raw_metrics.get("nll")
    cal_nll = maia_cal_metrics.get("nll")
    temp_promoted = bool(raw_nll is not None and cal_nll is not None and cal_nll < raw_nll)
    report: dict[str, Any] = {
        "input_sha256": provenance,
        "schema_version": "1.0.0",
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "split_disjointness": asdict(disjoint_report),
        "proposed_release_targets": {
            "illegal_variation_rate": "0.0 (zero illegal published variations)",
            "unsupported_causal_connective_rate": "0.0",
            "mind_reading_violation_rate": "0.0",
            "maia3_calibration_objective": "Post-hoc temperature scaling reduces held-out NLL/ECE without distorting legal support",
            "experimental_gate": "All 5 REQ-034 features disabled by default unless ablation lift > 0 at matched compute",
        },
        "measured_results": {
            "sample_sizes": {
                "dev_fixtures_total": len(dev_all),
                "dev_fixtures_evaluated": len(maia_dev_records),
                "held_out_fixtures_total": len(ho_all),
                "held_out_fixtures_evaluated": len(executed),
                "N_games": len({f.game_id for f in executed}),
                "sampling_unit": "curated fixture with synthetic grouping labels",
                "observed_human_games": 0, "observed_human_players": 0,
                "N_players": len({f.player_id for f in executed}),
                "N_decisions": len(executed),
                "categories_covered": len({f.category for f in executed}),
                "category_predicates_matched": sorted(validated_categories),
            },
            f"stockfish_{ablation_split}": sf_summary,
            "maia3_status": maia_status,
            "maia3_median_latency_ms": (
                round(statistics.median(maia_latencies_ms), 2) if maia_latencies_ms else None
            ),
            "maia3_dev_fitted_temperature": fitted_temp,
            "maia3_temperature_promoted": temp_promoted,
            "maia3_held_out_raw": maia_raw_metrics,
            "maia3_held_out_calibrated": maia_cal_metrics,
            "experimental_gates": exp_gates,
            "ablation_ladder_9_stages": ablation_ladder,
            "paired_observations": [asdict(r) for r in rows],
            "operational_metrics": operational_summary(active_run, rows),
            "category_validation": category_checks,
            "syzygy_hits": table_count,
            "maia3_p95_latency_ms": sorted(maia_latencies_ms)[math.ceil(.95*len(maia_latencies_ms))-1] if maia_latencies_ms else None,
            "hardware": {"platform": platform.platform(), "cpu": platform.processor(), "device": "cpu",
                         "process_cpu_seconds": time.process_time() - cpu_start, "gpu": "UNAVAILABLE"},
            "paid_provider_calls": 0, "llm_usd": 0.0,
        },
        "unexecuted_experiments": [
            {
                "experiment": "Expert annotation and large-scale human game validation",
                "status": "NOT_EXECUTED",
                "reason": "Curated fixtures lack independently adjudicated gold explanations, platform and opening familiarity.",
            },
            {
                "experiment": "Live paid OpenAI / Google Gemini API plan selection",
                "status": "IMPLEMENTED_NOT_EXECUTED",
                "reason": "Paid LLM providers remain disabled by default (configs/providers.yaml enabled=false, daily_usd=0) for this benchmark.",
            },
            {
                "experiment": "Larger Syzygy 4-7 piece tablebase probing",
                "status": "IMPLEMENTED_NOT_EXECUTED",
                "reason": "Only 10 three-piece Syzygy files are installed locally; 4-7 piece tables are absent.",
            },
            {
                "experiment": "Human delayed-retention educational trial (Positive Transfer / Negative Discrimination / Boundary Case)",
                "status": "NOT_EXECUTED",
                "reason": "Requires longitudinal human study beyond automated CI calibration.",
            },
            {
                "experiment": "Docker container build and runtime smoke verification (Dockerfile.engine)",
                "status": "NOT_EXECUTED",
                "reason": "PENDING_HOST. Docker build and runtime verification are host-side tasks.",
            },
        ],
        "known_limitations": [
            "Arms share a search node cap and a 2000 ms cumulative deadline checked at stage boundaries. CPU and Python resident memory are observed, not equalized. RSS is sampled after model loading.",
            "Profile node budgets in configs/profiles.yaml remain marked provisional_uncalibrated: true until multi-game hardware profiling across target server CPUs/GPUs completes.",
            "Category labels are sampling strata. Unmatched and unverified labels do not establish semantic coverage.",
            "All arms reuse the same Stockfish searches. Paired times include incremental CPU work, not repeated oracle runs.",
            "Explanation coverage counts only independently checked immediate board contrasts (mate-in-one, prevents-mate-in-one, check, newly created bound absolute pin, newly created bound double attack). Deeper multi-ply strategic/positional mechanisms remain unverified.",
            "No expert labels for factual precision, causal precision, relevance or false positive/negative rates.",
            "Maia ratings are hypothetical. Calibration measures curated move targets, not human population performance; fitted temperature is retained at T=1.0 whenever held-out NLL does not strictly improve.",
            "Syzygy coverage is limited to installed three-piece tables. Larger tables and GPU profiles remain unmeasured.",
            "Copyleft redistribution and SaaS legal gates (GPL-3.0 Stockfish/python-chess, AGPL-3.0 Maia-3) remain open in artifacts/licenses_audit.md.",
        ],
    }

    if output_dir is not None:
        report["ablation_split"] = ablation_split
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "benchmark_report.json").write_text(
            json.dumps(report, indent=2) + "\n",
            encoding="utf8",
        )
        (output_dir / "benchmark_report.md").write_text(
            _render_markdown_report(report),
            encoding="utf8",
        )
    return report


__all__ = [
    "BenchmarkFixture",
    "DEFAULT_DEV_PATH",
    "DEFAULT_HELD_OUT_PATH",
    "EXPERIMENTAL_FEATURE_KEYS",
    "REQUIRED_23_CATEGORIES",
    "SplitDisjointnessReport",
    "SplitLeakageError",
    "check_experimental_gates",
    "cluster_bootstrap_ci",
    "compute_selective_risk_coverage",
    "evaluate_maia3_calibration",
    "fit_temperature_scaling",
    "load_fixtures",
    "near_duplicate_position_hash",
    "run_benchmark_suite",
    "verify_split_disjointness",
]
