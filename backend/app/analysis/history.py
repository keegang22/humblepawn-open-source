"""Compute trends and category recurrence from the exact same filtered games."""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from collections.abc import Sequence
from typing import Any

from backend.app.analysis.bayesian import posterior
from backend.app.analysis.kalman import filter_accuracy, fit_noise
from backend.app.schemas import AccuracyPoint, GamePhase, LeakPosterior

logger = logging.getLogger(__name__)


class Recurrence:
    """One observation per game and phase, even if the same motif occurs twice.

    Success means that this phase was played with no recorded error of this
    category. It does not imply a particular tactic was available or solved.
    """

    def __init__(self) -> None:
        self.coverage: dict[GamePhase, set[str]] = defaultdict(set)
        self.errors: dict[tuple[GamePhase, str], set[str]] = defaultdict(set)

    def observe_game(self, game: dict[str, Any]) -> None:
        color = game["user_color"]
        if not color or not game["ply_summaries_json"]:
            return
        try:
            plies = json.loads(game["ply_summaries_json"])
        except json.JSONDecodeError:
            logger.warning("Invalid saved ply summaries. Using only observed critical moments.")
            return
        for ply in plies:
            phase = ply.get("game_phase")
            if ply.get("mover") == color and phase in ("opening", "middlegame", "endgame"):
                self.coverage[phase].add(game["game_id"])

    def observe_moment(
        self, game_id: str, phase: GamePhase, categories: Sequence[str], error: bool,
    ) -> None:
        # Legacy rows sometimes have no per-ply summaries. Their dossiers
        # establish coverage of this phase only, never of an unseen phase.
        self.coverage[phase].add(game_id)
        if error:
            for category in categories:
                self.errors[phase, category].add(game_id)

    def ranked(self) -> list[LeakPosterior]:
        rows: list[LeakPosterior] = []
        for (phase, motif), games in self.errors.items():
            errors = len(games)
            successes = len(self.coverage[phase] - games)
            result = posterior(errors, successes)
            rows.append(LeakPosterior(
                leak_key=f"{phase}:{motif}", game_phase=phase, motif=motif,
                error_games=errors, success_games=successes,
                posterior_error_rate=result.mean, lower_bound_95=result.lower_95,
            ))
        return sorted(rows, key=lambda row: (-row.lower_bound_95, -row.error_games, row.leak_key))


def accuracy_history(
    newest_first: Sequence[dict[str, Any]],
) -> tuple[list[AccuracyPoint], float | None, float | None]:
    """Only score a known player's side. Never average an opponent into a skill estimate."""
    samples: list[tuple[str, str, float]] = []
    # Reverse newest-first input so the Kalman filter steps chronologically.
    for game in reversed(newest_first):
        side = game["user_color"]
        if side not in ("white", "black"):
            continue
        value = game[f"{side}_accuracy"]
        if value is not None:
            samples.append((game["game_id"], game["created_at"], float(value)))
    observations = [sample[2] for sample in samples]
    q, r = fit_noise(observations)
    filtered = filter_accuracy(observations, q=q, r=r)
    # Hide variance and fitted noise until two user-side games establish a trend.
    enough = len(samples) >= 2
    points = [
        AccuracyPoint(
            game_id=gid, created_at=created, raw_accuracy=raw, estimate=estimate.mean,
            variance=estimate.variance if enough else None,
        )
        for (gid, created, raw), estimate in zip(samples, filtered, strict=True)
    ]
    return points, q if enough else None, r if enough else None
