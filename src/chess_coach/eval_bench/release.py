"""Assemble Gate 7 measurements without mixing evidence across cohorts."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

from chess_coach.config import ROOT
from chess_coach.eval_bench import DEFAULT_HELD_OUT_PATH, load_fixtures
from chess_coach.eval_bench.adjudication import LOCAL, _json_bytes
from chess_coach.eval_bench.metrics import intervals
from chess_coach.eval_bench.stratify import _write_outputs


ARTIFACTS = ROOT / "artifacts"
QUALITY_METRICS = ("factual_precision", "causal_precision", "explanation_coverage", "abstention_rate", "aurc")


def _read(path, name, bindings, *, optional=False):
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        if optional:
            return None
        raise
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be a JSON object")
    bindings[name] = {"path": path.resolve().relative_to(ROOT).as_posix(), "sha256": hashlib.sha256(raw).hexdigest()}
    return value


def _number(value):
    return type(value) in (float, int) and math.isfinite(value) and value >= 0


def _hardware_profiles(args, sources):
    profiles = {name: profile for name, path in (
        ("desktop_cpu", args.cpu_profile), ("desktop_gpu", args.gpu_profile), ("laptop_cpu", args.laptop_profile),
    ) if (profile := _read(path, name, sources, optional=True)) is not None}
    workloads = [{row["sha256"] for row in profile["workloads"]} for profile in profiles.values()]
    if (any(profile["kind"] != "local_hardware_profile" for profile in profiles.values())
            or workloads and any(len(workload) < 2 or workload != workloads[0] for workload in workloads)):
        raise ValueError("hardware profiles must measure the same digest-matched workloads")
    return profiles


def _matched_stage(receipt, benchmark, earlier, stage, fixtures):
    predecessor = "G" if stage == "H" else "H"
    limits = benchmark["measured_results"]["ablation_ladder_9_stages"][0]
    if (receipt["stage"] != stage or receipt["split"] != "held_out"
            or receipt["input_sha256"] != benchmark["input_sha256"]
            or any(receipt[key] != limits[key] for key in ("node_cap_per_decision", "deadline_ms"))):
        raise ValueError(f"Stage {stage} must use the held-out split and matching compute limits")
    outcomes = receipt["paired_decisions"]
    if len({row["decision_id"] for row in outcomes}) != len(outcomes):
        raise ValueError(f"Stage {stage} has duplicate decision IDs")
    if stage == "H":
        if (receipt["mode"] != "LLM_ASSISTED_PLANNING" or not receipt["provider_calls"]
                or receipt.get("stop_reason") or receipt.get("total_cost_usd") is None):
            raise ValueError("Stage H requires a completed, audited paid run")
        cost = Decimal(receipt["total_cost_usd"])
        cap = Decimal(receipt["max_cost_usd"])
        if not (cost.is_finite() and cap.is_finite() and 0 <= cost <= cap):
            raise ValueError("Stage H cost exceeds the authorized cap or is invalid")
    else:
        if receipt.get("mode") != "EXPERIMENTAL" or not receipt.get("feature") or not receipt.get("protocol"):
            raise ValueError("Stage I requires the candidate feature and matched experiment protocol")
    previous_ms = predecessor.lower() + "_ms"
    current_ms = stage.lower() + "_ms"
    deltas = []
    records = []
    for row in outcomes:
        key = row["decision_id"]
        baseline = earlier.get(key)
        if not baseline or not _number(row["nodes"]) or not 0 < row["nodes"] <= limits["node_cap_per_decision"]:
            raise ValueError(f"Stage {stage} contains an unmatched decision or invalid node count")
        if stage == "I" and (row["nodes"] != baseline["nodes"] or row[previous_ms] != baseline[previous_ms]):
            raise ValueError("Stage I must use the captured Stage H observations for the comparison")
        if row[current_ms] is None:
            if row["delivered"] is not False:
                raise ValueError(f"Stage {stage} marks a missing result as delivered")
            continue
        past, current = row[previous_ms], row[current_ms]
        if (row["delivered"] is not True or not _number(past) or not _number(current)
                or not past <= current <= limits["deadline_ms"]):
            raise ValueError(f"Stage {stage} has invalid paired timings")
        if stage == "I":
            cost = row["resource_cost"]
            if (not _number(cost["cost_value"]) or not cost["qualifying_subset_ids"]
                    or not math.isclose(cost["cost_value"], cost["best_overall_value"] - cost["best_qualifying_value"],
                                        abs_tol=1e-12)):
                raise ValueError("Stage I requires a measured candidate-restricted cost")
        deltas.append(current - past)
        fixture = fixtures[key]
        records.append({"game_id": fixture.game_id, "player_id": fixture.player_id})
    if not deltas:
        raise ValueError(f"Stage {stage} has no delivered matched decision")
    return {"attempted": len(outcomes), "delivered": len(deltas), "paired_delta_ms": statistics.mean(deltas),
            "paired_cluster_ci_95": intervals(records, lambda sample: {"delta_ms": statistics.mean(deltas[i] for i in sample)}),
            "node_cap_per_decision": limits["node_cap_per_decision"], "deadline_ms": limits["deadline_ms"]}


def assemble(args):
    sources = {}
    bench = _read(args.benchmark, "offline_ablation", sources)
    capture = _read(args.capture, "production_capture", sources)
    calibration = _read(args.calibration, "human_calibration", sources)
    review = _read(args.adjudication, "adjudicated_labels", sources, optional=True)
    live = _read(args.stage_h, "stage_h", sources, optional=True)
    experimental = _read(args.stage_i, "stage_i", sources, optional=True)
    pilot = _read(args.stage_i_pilot, "stage_i_pilot", sources) if args.stage_i_pilot else None
    profiles = _hardware_profiles(args, sources)
    if (bench["ablation_split"] != "held_out" or not bench["split_disjointness"]["is_disjoint"]
            or capture["kind"] != "held_out_production_capture" or calibration["kind"] != "external_human_pgn"):
        raise ValueError("inputs must be disjoint held-out benchmark, production capture and human calibration receipts")
    if any(calibration[k + "_sha256"] != capture["input_sha256"]["human_" + k] for k in ("dev_pgn", "held_out_pgn")):
        raise ValueError("calibration PGNs differ from the splits checked during capture")
    measured = bench["measured_results"]
    stages = measured["ablation_ladder_9_stages"]
    if [arm["stage"] for arm in stages] != list("ABCDEFGHI") or not all(arm["count"] for arm in stages[:7]):
        raise ValueError("held-out benchmark lacks observed A–G ablation arms")
    fixtures = {fixture.fixture_id: fixture for fixture in load_fixtures(DEFAULT_HELD_OUT_PATH)}
    timings = [row["latency_ms"] for row in capture["decisions"].values()]
    pending = []
    if review and (review.get("kind") != "external_adjudication"
                   or review.get("capture_sha256") != sources["production_capture"]["sha256"]
                   or review.get("decisions") != capture["held_out_decisions"]
                   or review.get("independent_clusters") != capture["independent_clusters"]):
        raise ValueError("adjudication must match this capture and the complete study denominator")
    if not review or any(not _number(review["metrics"].get(metric)) or metric not in review["cluster_bootstrap_95pct"]
                         for metric in QUALITY_METRICS):
        pending.append("Production-bound independent adjudication with defined factual, causal, coverage and AURC measurements")
    paired_h = paired_i = None
    if live:
        paired_h = _matched_stage(live, bench, {key: True for key in fixtures}, "H", fixtures)
        paired_h.update(provider=live["provider"], provider_calls=live["provider_calls"], total_cost_usd=live["total_cost_usd"])
    else:
        pending.append("Stage H paid matched ablation")
    if experimental and live:
        baseline = {row["decision_id"]: row for row in live["paired_decisions"] if row["delivered"]}
        paired_i = _matched_stage(experimental, bench, baseline, "I", fixtures)
        paired_i.update(feature=experimental["feature"], protocol=experimental["protocol"])
    else:
        pending.append("Stage I experimental matched ablation")
    pilot_result = None
    if pilot:
        if pilot["input_sha256"] != bench["input_sha256"] or pilot["ablation_split"] != "held_out":
            raise ValueError("Stage I pilot must use the same held-out curated inputs")
        pilot_measured = pilot["measured_results"]
        pilot_result = {"paired_baseline": "G", "arm": pilot_measured["ablation_ladder_9_stages"][-1],
                        "ready_for_promotion": False}
    complete = not pending
    return {
        "kind": "held_out_release_report" if complete else "held_out_release_progress",
        "held_out_decisions": capture["held_out_decisions"], "outstanding_evidence": pending, "evidence_inputs": sources,
        "measured_results": {
            "human_explanations": {"games": capture["held_out_decisions"], "decisions": capture["held_out_decisions"],
                "independent_clusters": capture["independent_clusters"], "adjudication": review,
                "sampling_ply": capture["sampling_ply"], "capture_input_sha256": capture["input_sha256"],
                "published": capture["published_reports"], "abstained": capture["held_out_decisions"] - capture["published_reports"],
                "latency_p50_ms": statistics.median(timings),
                "latency_p95_ms": statistics.quantiles(timings, n=100, method="inclusive")[94],
                "nodes": sum(row["nodes"] for row in capture["decisions"].values()), "llm_usd": capture["llm_usd"]},
            "human_maia_calibration": calibration,
            "matched_hardware_profiles": profiles,
            "curated_ablation": {"sample_sizes": measured["sample_sizes"], "offline_a_through_g": stages[:7],
                "stage_h": paired_h, "stage_i": paired_i, "stage_i_offline_pilot": pilot_result, "hardware": measured["hardware"],
                "operational_metrics": measured["operational_metrics"], "stockfish": measured["stockfish_held_out"]},
        },
        "proposed_release_targets": bench["proposed_release_targets"],
        "unexecuted_experiments": [
            *pending, "Controlled human transfer, discrimination and delayed-retention studies",
            "PV variation entropy, multi-ply human response, VOI scheduling, BinProp motif discovery and residual style embeddings",
        ],
        "known_limitations": [
            "Human claim review, human policy calibration and curated ablations use separate denominators.",
            "The human explanation corpus uses one archived decision ply with White to move.",
            "The selective prediction score orders engine evidence strength and has no probability calibration.",
            "Paired timing summaries use only arms delivered within their matched deadlines. Attempt counts include censored results.",
        ],
    }


def main(argv):
    parser = argparse.ArgumentParser(prog="python -m chess_coach.eval_bench release-report")
    parser.add_argument("--benchmark", type=Path, default=ARTIFACTS / "benchmark_report.json")
    parser.add_argument("--capture", type=Path, default=LOCAL / "production-capture.json")
    parser.add_argument("--calibration", type=Path, default=ARTIFACTS / "m8b_human_calibration.json")
    parser.add_argument("--adjudication", type=Path, default=ARTIFACTS / "m8b_adjudicated_evaluation.json")
    parser.add_argument("--stage-h", type=Path, default=ARTIFACTS / "m8b_stage_h.json")
    parser.add_argument("--stage-i", type=Path, default=ARTIFACTS / "m8b_stage_i.json")
    parser.add_argument("--stage-i-pilot", type=Path)
    parser.add_argument("--cpu-profile", type=Path, default=ARTIFACTS / "m8a_desktop_profile.json")
    parser.add_argument("--gpu-profile", type=Path, default=ARTIFACTS / "m8b_desktop_gpu_profile.json")
    parser.add_argument("--laptop-profile", type=Path, default=ARTIFACTS / "m8b_laptop_profile.json")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        report = assemble(args)
        _write_outputs({args.output: _json_bytes(report)})
    except (OSError, KeyError, TypeError, ValueError, InvalidOperation) as exc:
        print(f"release-report: {exc}", file=sys.stderr)
        return 1
    print(f"release-report: {report['kind']}, outstanding={len(report['outstanding_evidence'])}")
    return 0
