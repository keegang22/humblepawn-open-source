"""Aggregate persistent user Win% leaks across phases, openings, motifs, clocks, and rolling windows."""

from __future__ import annotations

import json
import logging
import sqlite3
from collections import defaultdict
from typing import Any

from backend.app.analysis.history import Recurrence, accuracy_history
from backend.app.db import _user_scope_clause, adapt_query
from backend.app.importers import apply_range_spec, classify_time_control
from backend.app.schemas import (
    GamePhase,
    LeakBucketStat,
    LeakRollingComparison,
    LeaksAnalyticsResponse,
    OpeningLeakStat,
    PlatformScope,
    PositionDossier,
    RangeSpec,
    Side,
    TimeControlCategory,
)

TACTICAL_MOTIF_ALLOWLIST: frozenset[str] = frozenset(
    {
        "fork",
        "pin",
        "skewer",
        "discovered_attack",
        "double_check",
        "hanging_piece",
        "sacrifice",
        "back_rank_mate",
        "smothered_mate",
        "forced_mate",
        "missed_mate",
        "promotion",
        "en_passant",
        "advanced_pawn",
    }
)

POSITIONAL_WEAKNESS_ALLOWLIST: frozenset[str] = frozenset(
    {
        "legal_move_mobility",
        "king_safety",
        "pawn_structure",
        "open_files",
        "knight_outposts",
        "development_lead",
        "controlled_squares_space",
    }
)


def _classify_clock_bucket(clock_seconds: float | None) -> str:
    """Bucket remaining clock time into <60s ('low'), >=60s ('normal'), or 'unknown'."""
    if clock_seconds is None:
        return "unknown"
    return "low" if float(clock_seconds) < 60.0 else "normal"


def _extract_dossier_details(
    dossier_json: str | None,
    ply: int,
    opening_name: str | None,
) -> tuple[Side, list[str], list[str], str]:
    """Extract (mover, tactical_motifs, positional_weaknesses, resolved_opening) with strict taxonomy."""
    default_mover: Side = "white" if ply % 2 == 1 else "black"
    resolved_opening = (opening_name or "").strip() or "Unknown Opening"
    if not dossier_json:
        return default_mover, [], [], resolved_opening

    try:
        raw: dict[str, Any] = json.loads(dossier_json)
        dossier = PositionDossier.model_validate(raw)
    except (ValueError, TypeError):
        logging.getLogger(__name__).warning("Invalid dossier. Omitted unverified categories at ply %d", ply)
        return default_mover, [], [], resolved_opening

    mover: Side = dossier.mover
    if not opening_name and dossier.opening_name:
        resolved_opening = dossier.opening_name

    tactical_motifs = list(
        dict.fromkeys(
            m.name for m in dossier.tactical_motifs if m.name in TACTICAL_MOTIF_ALLOWLIST
        )
    )

    positional_weaknesses = list(
        dict.fromkeys(
            f.name
            for f in dossier.positional_factors
            if f.name in POSITIONAL_WEAKNESS_ALLOWLIST and (not f.favors_mover or f.delta < 0)
        )
    )
    if not positional_weaknesses and dossier.top_concepts:
        positional_weaknesses = list(
            dict.fromkeys(
                c for c in dossier.top_concepts if c in POSITIONAL_WEAKNESS_ALLOWLIST
            )
        )

    return mover, tactical_motifs, positional_weaknesses, resolved_opening


def _to_bucket_list(agg: dict[str, list[float]]) -> list[LeakBucketStat]:
    stats: list[LeakBucketStat] = []
    for key, drops in agg.items():
        total = round(sum(drops), 4)
        count = len(drops)
        avg = round(total / count, 4) if count else 0.0
        stats.append(
            LeakBucketStat(
                key=key,
                total_win_pct_lost=total,
                occurrences=count,
                avg_win_pct_lost=avg,
            )
        )
    stats.sort(key=lambda item: (-item.total_win_pct_lost, -item.occurrences, item.key))
    return stats


def compute_leaks_analytics(
    conn: sqlite3.Connection,
    *,
    rolling_window: int = 20,
    user_id: str | None = None,
    platform_scope: PlatformScope = "combined",
    time_controls: list[TimeControlCategory] | None = None,
    range_spec: RangeSpec | None = None,
) -> LeaksAnalyticsResponse:
    """Aggregate Win% lost by phase, opening, tactical motif, positional weakness, clock, and rolling trend."""
    scope_g, params_g = _user_scope_clause("g", user_id)
    scope_cm, params_cm = _user_scope_clause("cm", user_id)

    analyzed_rows = conn.execute(
        adapt_query(
            f"""
            SELECT
                g.game_id,
                g.source,
                g.time_control,
                g.created_at,
                g.user_color,
                ga.white_accuracy,
                ga.black_accuracy,
                ga.ply_summaries_json
            FROM games g
            LEFT JOIN game_analysis ga ON ga.game_id = g.game_id
            WHERE {scope_g} AND g.is_ephemeral = 0 AND g.is_seed = 0
              AND (ga.game_id IS NOT NULL OR EXISTS (
                SELECT 1 FROM critical_moments cm
                WHERE cm.game_id = g.game_id AND {scope_cm}
                  AND cm.is_ephemeral = 0 AND cm.is_seed = 0
              ))
            ORDER BY g.created_at DESC, g.game_id DESC
            """
        ),
        [*params_g, *params_cm],
    ).fetchall()

    tc_filter = set(time_controls) if time_controls else None
    filtered_rows = []
    for row in analyzed_rows:
        if range_spec and not range_spec.includes(row["created_at"]):
            continue
        src = str(row["source"] or "").lower()
        if platform_scope == "chesscom" and src != "chesscom":
            continue
        if platform_scope == "lichess" and src != "lichess":
            continue
        if tc_filter is not None:
            tc_cat = classify_time_control(row["time_control"])
            # Keep unknown time controls only when all 4 categories are selected.
            if tc_cat not in tc_filter and (tc_cat is not None or len(tc_filter) < 4):
                continue
        filtered_rows.append(dict(row))

    if range_spec is not None:
        filtered_rows = apply_range_spec(filtered_rows, range_spec)
        filtered_rows.sort(key=lambda g: (g["created_at"], g["game_id"]), reverse=True)

    analyzed_game_ids = [str(r["game_id"]) for r in filtered_rows]
    selected_id_set = set(analyzed_game_ids)
    recent_ids = set(analyzed_game_ids[:rolling_window])
    earlier_ids = set(analyzed_game_ids[rolling_window:])

    history, q, r = accuracy_history(filtered_rows)
    overall_avg_accuracy = (
        round(sum(point.raw_accuracy for point in history) / len(history), 2) if history else None
    )
    recurrence = Recurrence()
    for game in filtered_rows:
        recurrence.observe_game(game)

    moment_rows = conn.execute(
        adapt_query(
            f"""
            SELECT
                cm.game_id,
                cm.ply,
                cm.win_pct_drop,
                cm.label,
                cm.game_phase,
                cm.clock_seconds,
                cm.dossier_json,
                g.user_color,
                g.opening_eco,
                g.opening_name
            FROM critical_moments cm
            JOIN games g ON g.game_id = cm.game_id
            WHERE {scope_g}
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

    by_phase: dict[str, list[float]] = defaultdict(list)
    by_opening: dict[str, list[float]] = defaultdict(list)
    by_opening_side: dict[tuple[str | None, str, Side], list[float]] = defaultdict(list)
    by_motif: dict[str, list[float]] = defaultdict(list)
    by_positional_weakness: dict[str, list[float]] = defaultdict(list)
    by_clock: dict[str, list[float]] = defaultdict(list)

    # Track per-(game_phase, motif) losses split across recent vs earlier games
    leak_recent: dict[tuple[GamePhase, str], list[float]] = defaultdict(list)
    leak_earlier: dict[tuple[GamePhase, str], list[float]] = defaultdict(list)
    leak_all: dict[tuple[GamePhase, str], list[float]] = defaultdict(list)

    total_moments = 0
    total_win_lost = 0.0

    for row in moment_rows:
        game_id = str(row["game_id"])
        if game_id not in selected_id_set:
            continue
        ply = int(row["ply"])
        drop = max(0.0, float(row["win_pct_drop"] or 0.0))
        phase_str = str(row["game_phase"])
        phase: GamePhase = (
            phase_str
            if phase_str in ("opening", "middlegame", "endgame")
            else "middlegame"
        )  # type: ignore[assignment]
        clock_val = float(row["clock_seconds"]) if row["clock_seconds"] is not None else None
        user_color = row["user_color"]
        mover, tactical_motifs, positional_weaknesses, opening_name = _extract_dossier_details(
            row["dossier_json"], ply, row["opening_name"]
        )

        if user_color in ("white", "black") and mover != user_color:
            continue

        # All user-side dossiers record phase coverage; only errors feed leak buckets.
        if user_color in ("white", "black"):
            recurrence.observe_moment(
                game_id, phase, [*tactical_motifs, *positional_weaknesses],
                row["label"] in ("inaccuracy", "mistake", "blunder"),
            )
        total_moments += 1
        total_win_lost += drop

        by_phase[phase].append(drop)
        by_opening[opening_name].append(drop)
        eco_code = (str(row["opening_eco"]).strip() if row["opening_eco"] else None) or None
        by_opening_side[(eco_code, opening_name, mover)].append(drop)
        by_clock[_classify_clock_bucket(clock_val)].append(drop)

        for motif in tactical_motifs:
            by_motif[motif].append(drop)
        for weakness in positional_weaknesses:
            by_positional_weakness[weakness].append(drop)
        if row["label"] in ("inaccuracy", "mistake", "blunder"):
            for category in (*tactical_motifs, *positional_weaknesses):
                leak_pair = (phase, category)
                leak_all[leak_pair].append(drop)
                if game_id in recent_ids:
                    leak_recent[leak_pair].append(drop)
                elif game_id in earlier_ids:
                    leak_earlier[leak_pair].append(drop)

    posteriors = recurrence.ranked()
    ranked_leaks = [
        ((item.game_phase, item.motif), leak_all[item.game_phase, item.motif])
        for item in posteriors[:3]
    ]

    recent_count = len(recent_ids)
    earlier_count = len(earlier_ids)
    top_leaks_rolling: list[LeakRollingComparison] = []

    for (phase, motif), all_drops in ranked_leaks:
        rec_drops = leak_recent.get((phase, motif), [])
        ear_drops = leak_earlier.get((phase, motif), [])

        rec_total = round(sum(rec_drops), 4)
        ear_total = round(sum(ear_drops), 4)
        rec_avg = round(rec_total / recent_count, 4) if recent_count > 0 else 0.0
        ear_avg = round(ear_total / earlier_count, 4) if earlier_count > 0 else 0.0
        delta = round(rec_avg - ear_avg, 4)

        if earlier_count == 0:
            trend = "insufficient_history"
        elif delta <= -0.5:
            trend = "improving"
        elif delta >= 0.5:
            trend = "worsening"
        else:
            trend = "stable"

        top_leaks_rolling.append(
            LeakRollingComparison(
                leak_key=f"{phase}:{motif}",
                game_phase=phase,
                motif=motif,
                total_win_pct_lost=round(sum(all_drops), 4),
                total_occurrences=len(all_drops),
                recent_games_count=recent_count,
                recent_win_pct_lost=rec_total,
                recent_avg_per_game=rec_avg,
                recent_occurrences=len(rec_drops),
                earlier_games_count=earlier_count,
                earlier_win_pct_lost=ear_total,
                earlier_avg_per_game=ear_avg,
                earlier_occurrences=len(ear_drops),
                delta_per_game=delta,
                trend=trend,  # type: ignore[arg-type]
            )
        )

    opening_leaks: list[OpeningLeakStat] = []
    for (eco_code, op_name, op_side), drops in by_opening_side.items():
        total_op = round(sum(drops), 4)
        count_op = len(drops)
        opening_leaks.append(
            OpeningLeakStat(
                eco=eco_code,
                opening_name=op_name,
                side=op_side,
                total_win_pct_lost=total_op,
                occurrences=count_op,
                avg_win_pct_lost=round(total_op / count_op, 4) if count_op else 0.0,
            )
        )
    opening_leaks.sort(
        key=lambda item: (-item.total_win_pct_lost, -item.occurrences, item.opening_name, item.side)
    )

    return LeaksAnalyticsResponse(
        total_games_analyzed=len(analyzed_game_ids),
        overall_avg_accuracy=overall_avg_accuracy,
        accuracy_history=history, process_variance=q, measurement_variance=r,
        leak_posteriors=posteriors,
        total_critical_moments=total_moments,
        total_win_pct_lost=round(total_win_lost, 4),
        by_game_phase=_to_bucket_list(by_phase),
        by_opening=_to_bucket_list(by_opening),
        opening_leaks=opening_leaks,
        by_motif=_to_bucket_list(by_motif),
        by_positional_weakness=_to_bucket_list(by_positional_weakness),
        by_clock_bucket=_to_bucket_list(by_clock),
        top_leaks_rolling=top_leaks_rolling,
    )


class LocalLeakDescription(str):
    """Fresh owner-scoped analytics evidence. JSON round trips discard this provenance."""


def get_top_leak_descriptions(
    conn: sqlite3.Connection,
    *,
    limit: int = 3,
    user_id: str | None = None,
) -> list[str]:
    """Return concise top rating leak summaries for injection into Gemini coaching prompts."""
    analytics = compute_leaks_analytics(conn, user_id=user_id)
    descriptions: list[str] = []
    for item in analytics.leak_posteriors[:limit]:
        games = item.error_games + item.success_games
        description = LocalLeakDescription(
            f"{item.game_phase} {item.motif} recorded in {item.error_games}/{games} games "
            f"(posterior mean {item.posterior_error_rate:.0%}, one-sided 95% lower bound {item.lower_bound_95:.0%})"
        )
        descriptions.append(description)
    return descriptions
