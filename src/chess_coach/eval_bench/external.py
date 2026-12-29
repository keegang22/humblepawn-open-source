"""Evaluation of separately supplied adjudications and human game samples."""

from __future__ import annotations

from collections import Counter
import hashlib
import io
import json
import math
from pathlib import Path
from typing import Annotated, Literal

import chess
import chess.pgn
from pydantic import BaseModel, ConfigDict, Field

from chess_coach.eval_bench import (
    evaluate_maia3_calibration, fit_temperature_scaling, near_duplicate_position_hash,
)
from chess_coach.eval_bench.metrics import intervals


class InputRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


Identifier = Annotated[str, Field(min_length=1)]
Probability = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
Severity = Literal["none", "subtle", "critical"]


class AdjudicatedClaim(InputRecord):
    claim_id: Identifier
    kind: Literal["fact", "causal"]
    supported: bool
    independent_ratings: tuple[bool, bool] | None = None


class AdjudicatedDecision(InputRecord):
    decision_id: Identifier
    game_id: Identifier
    player_id: Identifier
    expert_severity: Severity
    predicted_severity: Severity | None
    explanation_expected: bool
    claims: tuple[AdjudicatedClaim, ...]
    confidence: Probability | None
    contrast_relevant: bool | None = None


class Adjudication(InputRecord):
    kind: Literal["external_adjudication"]
    source: Identifier
    decisions: Annotated[tuple[AdjudicatedDecision, ...], Field(min_length=1)]


def _ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def _risk_coverage(decisions):
    """Group ties, and measure coverage against every externally sampled decision."""
    bins = Counter()
    unsupported = Counter()
    for decision in decisions:
        bins[decision.confidence] += len(decision.claims)
        unsupported[decision.confidence] += sum(not claim.supported for claim in decision.claims)
    selected = errors = 0
    points = []
    answered = Counter(decision.confidence for decision in decisions if decision.claims)
    covered = 0
    area = 0.0
    for confidence in sorted(answered, reverse=True):
        selected += bins[confidence]
        errors += unsupported[confidence]
        covered += answered[confidence]
        risk = errors / selected
        area += answered[confidence] / len(decisions) * risk
        points.append({"coverage": covered / len(decisions), "risk": risk,
                       "claims": selected, "confidence": confidence})
    return {"points": points, "aurc": area if points else None,
            "observed_coverage": covered / len(decisions)}


def _statistics(decisions):
    claims = [claim for decision in decisions for claim in decision.claims]
    facts = [claim for claim in claims if claim.kind == "fact"]
    causal = [claim for claim in claims if claim.kind == "causal"]
    expected = [decision for decision in decisions if decision.explanation_expected]
    critical = [decision for decision in decisions if decision.expert_severity == "critical"]
    clean = [decision for decision in decisions if decision.expert_severity == "none"]
    rated = [claim.independent_ratings for claim in claims if claim.independent_ratings is not None]
    relevant = [decision.contrast_relevant for decision in decisions if decision.contrast_relevant is not None]
    abstentions = [decision for decision in decisions if not decision.claims]
    agreement = _ratio(sum(left == right for left, right in rated), len(rated))
    chance = None
    if rated:
        left_rate, right_rate = (sum(column) / len(rated) for column in zip(*rated, strict=True))
        chance = left_rate * right_rate + (1 - left_rate) * (1 - right_rate)
    risk = _risk_coverage(decisions)
    return {
        "factual_precision": _ratio(sum(claim.supported for claim in facts), len(facts)),
        "causal_precision": _ratio(sum(claim.supported for claim in causal), len(causal)),
        "unsupported_claim_rate": _ratio(sum(not claim.supported for claim in facts), len(facts)),
        "unsupported_relationship_rate": _ratio(sum(not claim.supported for claim in causal), len(causal)),
        "contrastive_explanatory_relevance": _ratio(sum(relevant), len(relevant)),
        "severity_agreement": sum(d.predicted_severity == d.expert_severity for d in decisions) / len(decisions),
        "explanation_coverage": _ratio(sum(bool(decision.claims) for decision in expected), len(expected)),
        "abstention_rate": len(abstentions) / len(decisions),
        "appropriate_abstention_rate": _ratio(sum(not d.explanation_expected for d in abstentions), len(abstentions)),
        "critical_error_false_negative_rate": _ratio(
            sum(decision.predicted_severity != "critical" for decision in critical), len(critical),
        ),
        "subtle_error_false_positive_rate": _ratio(
            sum(decision.predicted_severity == "subtle" for decision in clean), len(clean),
        ),
        "inter_rater_agreement": agreement,
        "cohens_kappa": _ratio(agreement - chance, 1 - chance) if chance is not None else None,
        "aurc": risk["aurc"],
    }


def evaluate_adjudicated(path: Path):
    raw = path.read_bytes()
    source = Adjudication.model_validate_json(raw)
    return evaluate_adjudication(source, hashlib.sha256(raw).hexdigest())


def evaluate_adjudication(source: Adjudication, input_sha256: str, *, participants_by_game=None):
    decisions = source.decisions
    if len({decision.decision_id for decision in decisions}) != len(decisions):
        raise ValueError("duplicate adjudicated decision ID")
    for decision in decisions:
        if bool(decision.claims) != (decision.confidence is not None):
            raise ValueError("confidence is required exactly when a decision publishes claims")
        if len({claim.claim_id for claim in decision.claims}) != len(decision.claims):
            raise ValueError("duplicate claim ID in adjudicated decision")
    records = [{"game_id": decision.game_id, "player_id": decision.player_id} for decision in decisions]
    if participants_by_game is not None:
        for row in records:
            row["player_ids"] = participants_by_game[row["game_id"]]
    return {
        "kind": source.kind, "input_sha256": input_sha256,
        "games": len({row["game_id"] for row in records}), "decisions": len(decisions),
        "claims": sum(len(decision.claims) for decision in decisions),
        "metrics": _statistics(decisions), "risk_coverage": _risk_coverage(decisions),
        "cluster_bootstrap_95pct": intervals(records, lambda indices: _statistics([decisions[i] for i in indices])),
    }


class HumanGame(InputRecord):
    game_id: Identifier
    white_id: Identifier
    black_id: Identifier
    platform: Identifier
    time_control: Identifier
    decision_plies: Annotated[tuple[Annotated[int, Field(ge=0)], ...], Field(min_length=1)]


class HumanSplit(InputRecord):
    pgn_sha256: Annotated[str, Field(pattern="^[0-9a-f]{64}$")]
    games: Annotated[tuple[HumanGame, ...], Field(min_length=1)]


class HumanCorpus(InputRecord):
    kind: Literal["external_human_pgn"]
    source: Identifier
    dev: HumanSplit
    held_out: HumanSplit


def _pgn_sample(path, split, *, position_hashes=None):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != split.pgn_sha256:
        raise ValueError("PGN digest differs from the external provenance declaration")
    handle = io.StringIO(raw.decode("utf-8-sig"))
    rows = []
    participants = set()
    game_ids = set()
    for metadata in split.games:
        game = chess.pgn.read_game(handle)
        if game is None or game.errors or game.headers["Result"] not in {"1-0", "0-1", "1/2-1/2"}:
            raise ValueError("expected parsed, completed human games in declared order")
        if game.headers.get("GameId") != metadata.game_id:
            raise ValueError("PGN GameId differs from the external provenance declaration")
        if game.headers.get("TimeControl") != metadata.time_control:
            raise ValueError("PGN TimeControl differs from the external provenance declaration")
        if metadata.game_id in game_ids or metadata.white_id == metadata.black_id:
            raise ValueError("duplicate game or duplicated player within a game")
        game_ids.add(metadata.game_id)
        participants.update((metadata.white_id, metadata.black_id))
        try:
            ratings = {chess.WHITE: int(game.headers["WhiteElo"]), chess.BLACK: int(game.headers["BlackElo"])}
        except (KeyError, ValueError) as exc:
            raise ValueError("both human ratings are required in the PGN headers") from exc
        if any(not 100 <= value <= 3500 for value in ratings.values()):
            raise ValueError("human rating is outside the supported range")
        initial = game.board()
        if type(initial) is not chess.Board or initial.chess960 or not initial.is_valid():
            raise ValueError("human calibration requires valid standard-chess PGN")
        moves = list(game.mainline_moves())
        plies = set(metadata.decision_plies)
        if len(plies) != len(metadata.decision_plies) or max(plies) >= len(moves):
            raise ValueError("duplicate or out-of-range decision ply")
        board = initial.copy()
        if position_hashes is not None:
            position_hashes.add(near_duplicate_position_hash(board.fen()))
        for ply, move in enumerate(moves):
            if ply in plies:
                rows.append((metadata, ratings, board.copy(), move))
            board.push(move)
            if position_hashes is not None:
                position_hashes.add(near_duplicate_position_hash(board.fen()))
    if chess.pgn.read_game(handle) is not None:
        raise ValueError("undeclared PGN games")
    return rows, game_ids, participants


def calibrate_human_pgn(provenance: Path, dev_pgn: Path, held_out_pgn: Path):
    raw = provenance.read_bytes()
    source = HumanCorpus.model_validate_json(raw)
    dev, dev_games, dev_players = _pgn_sample(dev_pgn, source.dev)
    held, held_games, held_players = _pgn_sample(held_out_pgn, source.held_out)
    dev_positions = {near_duplicate_position_hash(board.fen()) for _, _, board, _ in dev}
    held_positions = {near_duplicate_position_hash(board.fen()) for _, _, board, _ in held}
    if dev_games & held_games or dev_players & held_players or dev_positions & held_positions:
        raise ValueError("human dev and held-out splits overlap by game, player or position")

    from chess_coach.ingest import ingest_fen
    from chess_coach.maia import Maia3Engine

    maia = Maia3Engine(model_variant="maia3-5m")

    def predict(sample):
        for meta, ratings, board, played in sample:
            history = ingest_fen(board.root().fen(), moves=[move.uci() for move in board.move_stack],
                                 is_ephemeral=True).histories[-1]
            rating = ratings[board.turn]
            policy = maia.predict(history, self_elo=rating, oppo_elo=ratings[not board.turn],
                                  is_hypothetical_elo=False)
            log_probs = policy.raw_legal_log_probs
            if (policy.status != "AVAILABLE" or log_probs is None
                    or set(log_probs) != {move.uci() for move in board.legal_moves}
                    or not all(math.isfinite(value) for value in log_probs.values())):
                raise ValueError("real Maia-3 legal policy is unavailable for a human decision")
            material_pieces = sum(len(board.pieces(piece, side)) for piece in range(2, 6) for side in chess.COLORS)
            yield {
                "game_id": meta.game_id, "player_id": meta.white_id if board.turn else meta.black_id,
                "player_ids": (meta.white_id, meta.black_id),
                "rating_band": f"{rating // 200 * 200}-{rating // 200 * 200 + 199}",
                "platform": meta.platform, "time_control": meta.time_control,
                "phase": "opening" if board.ply() < 16 else "endgame" if material_pieces <= 6 else "middlegame",
                "history_context": "prefix" if board.move_stack else "initial",
                "played_move_uci": played.uci(), "raw_legal_log_probs": log_probs,
            }

    dev_records = list(predict(dev))
    temperature = fit_temperature_scaling([(row["raw_legal_log_probs"], row["played_move_uci"])
                                           for row in dev_records])
    held_records = list(predict(held))
    raw_metrics = evaluate_maia3_calibration(held_records)
    calibrated = evaluate_maia3_calibration(held_records, temperature=temperature)
    # For one observed move per position, KL from the empirical one-hot target equals log loss.
    raw_metrics["one_hot_kl"] = raw_metrics["nll"]
    calibrated["one_hot_kl"] = calibrated["nll"]
    return {
        "kind": source.kind, "sha256": hashlib.sha256(raw).hexdigest(),
        "dev_pgn_sha256": source.dev.pgn_sha256, "held_out_pgn_sha256": source.held_out.pgn_sha256,
        "dev_games": len(dev_games), "held_out_games": len(held_games),
        "dev_decisions": len(dev_records), "held_out_decisions": len(held_records),
        "raw": raw_metrics, "calibrated": calibrated,
    }
