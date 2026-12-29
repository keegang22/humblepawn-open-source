"""Cluster bootstrap by connected games and players. No identifiers in reports."""
from collections import defaultdict
import math
import random
import statistics


def connected_clusters(records):
    parent = {}

    def root(k):
        parent.setdefault(k, k)
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    for r in records:
        game = ("game", r["game_id"])
        players = r.get("player_ids", (r.get("player_id"),))
        for player in players:
            if player is not None:
                parent[root(game)] = root(("player", player))
    groups = defaultdict(list)
    for i, r in enumerate(records):
        groups[root(("game", r["game_id"]))].append(i)
    return list(groups.values())


def intervals(records, statistic, samples=400):
    """Recompute non-linear statistics on each paired cluster resample."""
    blocks = connected_clusters(records)
    if len(blocks) < 2:
        return {}
    rng = random.Random(2026)
    values = defaultdict(list)
    for _ in range(samples):
        indices = [i for block in rng.choices(blocks, k=len(blocks)) for i in block]
        for name, value in statistic(indices).items():
            if value is not None:
                values[name].append(value)
    return {name: [round(sorted(vals)[int(len(vals)*p)], 6) for p in (.025, .975)]
            for name, vals in values.items()}


def calibration_intervals(records, series, confidence, n_bins, curve):
    def estimate(indices):
        bins = defaultdict(float)
        for i in indices:
            bins[min(n_bins - 1, int(confidence[i]*n_bins))] += series["top1_acc"][i] - confidence[i]
        return {
            **{name: sum(vals[i] for i in indices)/len(indices) for name, vals in series.items()},
            "ece": sum(map(abs, bins.values()))/len(indices),
            "aurc": curve([confidence[i] for i in indices],
                          [1 - series["top1_acc"][i] for i in indices])["aurc"],
        }
    return intervals(records, estimate)


def operational_summary(fixtures, rows):
    samples = {r.fixture: r for r in rows}
    records = [dict(game_id=f.game_id, player_id=f.player_id, sample=samples.get(f.fixture_id))
               for f in fixtures]

    def measure(indices):
        selected = [records[i]["sample"] for i in indices]
        a = [r.stages["A"] for r in selected if r and "A" in r.stages]
        f = [r.stages["F"] for r in selected if r and "F" in r.stages]
        n = len(indices)
        if not n:
            return {}
        metrics: dict[str, float | None] = dict(
            stage_a_coverage=len(a) / n,
            stage_f_coverage=len(f) / n,
            explicit_abstention_rate=sum(1 for r in selected if r is None or r.abstention is not None) / n,
            nodes_per_decision=sum(r.nodes for r in selected if r) / n,
        )
        if a:
            times = sorted(item["elapsed_ms"] for item in a)
            total_vars = sum(item["variations"] for item in a)
            metrics.update(
                stockfish_p50_ms=statistics.median(times),
                stockfish_p95_ms=times[math.ceil(.95 * len(times)) - 1],
                illegal_variation_rate=(
                    sum(item["illegal"] for item in a) / total_vars if total_vars > 0 else None
                ),
            )
        if f:
            metrics.update(
                certificate_acceptance=sum(item["accepted"] for item in f) / len(f),
                explanation_coverage=sum(item["explained"] for item in f) / n,
                abstention_rate=1.0 - sum(item["explained"] for item in f) / n,
                median_time_to_checked_report_ms=statistics.median(
                    item["elapsed_ms"] for item in f if item["accepted"]
                ) if any(item["accepted"] for item in f) else None,
            )
        else:
            metrics.update(
                explanation_coverage=0.0,
                abstention_rate=1.0,
            )
        return metrics

    def paired(indices):
        means = {}
        for key, prior in zip("ABCDEFG", (None, *"ABCDEF"), strict=True):
            samples = [records[i]["sample"] for i in indices if records[i]["sample"]
                       and key in records[i]["sample"].stages]
            if not samples:
                continue
            values = [sample.stages[key] for sample in samples]
            for metric in values[0]:
                means[f"{key}.{metric}"] = statistics.mean(float(item[metric]) for item in values)
            if prior:
                paired_samples = [row for row in samples if prior in row.stages]
                if paired_samples:
                    means[f"{key}.paired_delta_ms"] = statistics.mean(
                        row.stages[key]["elapsed_ms"] - row.stages[prior]["elapsed_ms"] for row in paired_samples
                    )
        return means

    return {"paired_ci_95": intervals(records, paired), "point": measure(range(len(records))), "cluster_ci_95": intervals(records, measure),
            "independent_clusters": len(connected_clusters(records))}
