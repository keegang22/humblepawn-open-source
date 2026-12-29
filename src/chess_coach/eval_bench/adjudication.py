"""Prepare held-out reviewer material and verify completed adjudications."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Literal

import chess
import chess.pgn
from pydantic import TypeAdapter, ValidationError

from chess_coach.config import ROOT
from chess_coach.contracts.chess_domain import identity_digest
from chess_coach.eval_bench import load_fixtures, near_duplicate_position_hash
from chess_coach.eval_bench.external import (
    AdjudicatedClaim, AdjudicatedDecision, Adjudication, HumanCorpus, InputRecord, Severity, _pgn_sample,
    evaluate_adjudication,
)
from chess_coach.eval_bench.metrics import connected_clusters
from chess_coach.eval_bench.stratify import _GameBuilder, _headers, _write_outputs


LOCAL = ROOT / "artifacts/m8b_local"
DEV_FIXTURES = ROOT / "benchmarks/dev_fixtures/fixtures.json"


class BlindDecision(InputRecord):
    fen: str
    moves_uci: tuple[str, ...]
    played_move_uci: str
    expert_severity: Severity | None = None
    explanation_expected: bool | None = None


WORKSHEET = TypeAdapter(dict[str, BlindDecision])


class ClaimJudgment(InputRecord):
    kind: Literal["fact", "causal"] | None = None
    supported: bool | None = None
    independent_ratings: tuple[bool, bool] | None = None


class DecisionJudgment(InputRecord):
    claims: dict[str, ClaimJudgment]
    contrast_relevant: bool | None = None


class ClaimReview(InputRecord):
    capture_sha256: str
    source: str
    decisions: dict[str, DecisionJudgment]


def _input_digests(args):
    return {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in (
        ("study_pgn", args.input), ("human_calibration_provenance", args.provenance),
        ("human_dev_pgn", args.dev_pgn), ("human_held_out_pgn", args.held_out_pgn), ("dev_fixtures", DEV_FIXTURES),
    )}


def _study(input_pgn, provenance, dev_pgn, held_out_pgn, ply):
    corpus = HumanCorpus.model_validate_json(provenance.read_bytes())
    calibration_positions = set()
    _, dev_games, dev_players = _pgn_sample(dev_pgn, corpus.dev, position_hashes=calibration_positions)
    _, held_games, held_players = _pgn_sample(held_out_pgn, corpus.held_out, position_hashes=calibration_positions)
    calibration_games = dev_games | held_games
    calibration_players = dev_players | held_players
    for fixture in load_fixtures(DEV_FIXTURES):
        calibration_games.add(fixture.game_id)
        calibration_players.add(fixture.player_id)
        calibration_positions.add(near_duplicate_position_hash(fixture.fen, fixture.moves_uci))

    if ply < 1:
        raise ValueError("select a positive, predeclared decision ply")
    rows = {}
    organizer = {}
    ratings_by_decision = {}
    participants = {}
    positions = set()
    with input_pgn.open(encoding="utf-8-sig") as stream:
        while (game := chess.pgn.read_game(stream, Visitor=_GameBuilder)) is not None:
            headers = _headers(game)
            if headers is None:
                raise ValueError("study PGN requires completed standard rated human Lichess games with original headers")
            game_id, _, players, ratings = headers
            if game_id in calibration_games:
                raise ValueError("study overlaps calibration by game ID")
            if calibration_players.intersection(players):
                raise ValueError("study overlaps calibration by player ID")
            if game_id in participants:
                raise ValueError("duplicate study game ID")
            moves = tuple(game.mainline_moves())
            if len(moves) <= ply:
                raise ValueError("study game has no move at the predeclared ply")
            board = game.board()
            for move in moves[:ply]:
                board.push(move)
            fen = board.fen()
            position = near_duplicate_position_hash(fen)
            if position in calibration_positions:
                raise ValueError("study decision overlaps a calibration position")
            if position in positions:
                raise ValueError("duplicate normalized study decision position")
            positions.add(position)
            decision_id = identity_digest("blind-adjudication", game_id, ply)
            rows[decision_id] = BlindDecision(
                fen=fen, moves_uci=tuple(move.uci() for move in moves[:ply]), played_move_uci=moves[ply].uci(),
            )
            organizer[decision_id] = {
                "game_id": game_id, "player_id": players[0] if board.turn == chess.WHITE else players[1],
            }
            ratings_by_decision[decision_id] = ratings if board.turn == chess.WHITE else ratings[::-1]
            participants[game_id] = players
    clusters = connected_clusters([
        {"game_id": game_id, "player_ids": players} for game_id, players in participants.items()
    ])
    if len(clusters) < 2:
        raise ValueError("study needs at least two independent game/player clusters for bootstrap intervals")
    return rows, organizer, participants, len(clusters), ratings_by_decision


def _capture(args, rows, ratings_by_decision, cluster_count):
    from contextlib import closing
    import threading
    from time import perf_counter

    from starlette.datastructures import State

    from chess_coach.api.responses import PositionResponse
    from chess_coach.api.routes_analysis import AnalyzePositionRequest, _analyze_position_sync
    from chess_coach.config import load_settings
    from chess_coach.eval_bench.profile import MeasuredStockfishPool
    from chess_coach.exact import local_tablebase

    captures = {}
    claim_review = {}
    with MeasuredStockfishPool() as pool, closing(local_tablebase()) as tablebase:
        state = State({"settings": load_settings(), "stockfish_pool": pool, "tablebase": tablebase,
                       "stockfish_init_lock": threading.Lock(), "maia_init_lock": threading.Lock()})
        for decision_id, row in rows.items():
            self_elo, oppo_elo = ratings_by_decision[decision_id]
            request = AnalyzePositionRequest(fen=chess.STARTING_FEN, moves_uci=list(row.moves_uci),
                                             played_move_uci=row.played_move_uci, self_elo=self_elo, oppo_elo=oppo_elo)
            started = perf_counter()
            nodes_before = pool.nodes
            result = PositionResponse.model_validate(_analyze_position_sync(request, state))
            elapsed_ms = (perf_counter() - started) * 1000
            if chess.Board(result.fen).fen() != row.fen:
                raise RuntimeError("production replay disagrees with the held-out position")
            if result.degradation_tier != "FULL_DETERMINISTIC" or result.objective is None:
                raise RuntimeError(f"held-out decision {decision_id} unavailable: {', '.join(result.degradations)}")

            captures[decision_id] = {
                "ranking_verdict": result.ranking_verdict.value,
                "severity": result.objective.severity.as_dict(),
                "latency_ms": elapsed_ms, "nodes": pool.nodes - nodes_before,
                "search_statuses": result.objective.search_statuses, "degradations": result.degradations,
                "dependency_fingerprint": result.dependency_fingerprint,
                "coaching": result.coaching.model_dump(mode="json") if result.coaching else None,
            }
            claim_review[decision_id] = {
                "fen": row.fen, "moves_uci": row.moves_uci, "played_move_uci": row.played_move_uci,
                "sections": result.coaching.report.sections if result.coaching else [],
            }

    capture = {
        "kind": "held_out_production_capture", "profile": "fast", "tier": "FULL_DETERMINISTIC",
        "sampling_ply": args.ply, "independent_clusters": cluster_count,
        "input_sha256": _input_digests(args),
        "held_out_decisions": len(captures), "published_reports": sum(bool(row["coaching"]) for row in captures.values()),
        "paid_provider_calls": 0, "llm_usd": 0, "decisions": captures,
    }
    _write_outputs({args.output: _json_bytes(capture),
                    args.output.with_name(args.output.stem + ".claim-review.json"): _json_bytes(claim_review)})
    return capture["published_reports"]


def _claim_targets(row):
    coaching = row["coaching"]
    if not coaching:
        return set()
    return {clause["claim_id"] for section in coaching["report"]["sections"]
            if section["section"] in {"summary", "mechanism"} for clause in section["clauses"]}


def _study_capture(args, rows):
    raw = args.capture.read_bytes()
    capture = json.loads(raw)
    if (capture["kind"] != "held_out_production_capture" or capture["input_sha256"] != _input_digests(args)
            or capture["sampling_ply"] != args.ply or capture["decisions"].keys() != rows.keys()):
        raise ValueError("production capture does not match the held-out study")
    return capture["decisions"], hashlib.sha256(raw).hexdigest()


# Both rankings are predeclared for evaluation. The risk score is ordinal and is not a probability.
SEVERITY = {"NONE": "none", "NEGLIGIBLE": "none", "SUBTLE": "subtle", "MODERATE": "subtle",
            "SEVERE": "critical", "DECISIVE": "critical", "PROVEN_LOSS": "critical", "DECISIVE_PROVEN_LOSS": "critical",
            "UNKNOWN": None}
RISK_ORDER = {"UNAVAILABLE": 0.0, "UNRESOLVED": 1 / 3, "PRACTICALLY_CLOSE": 2 / 3,
              "STABLE_SEARCH_PREFERENCE": 2 / 3, "PROVEN_OUTCOME_DIFFERENCE": 1.0}


def _evaluate_study(args, rows, organizer, participants, cluster_count, captures, capture_sha256):
    reviewed_raw = args.reviewed.read_bytes()
    reviewed = WORKSHEET.validate_json(reviewed_raw)
    judgments_raw = args.claim_judgments.read_bytes()
    judgments = ClaimReview.model_validate_json(judgments_raw)
    if (not judgments.source.strip() or judgments.capture_sha256 != capture_sha256
            or rows.keys() != reviewed.keys() or rows.keys() != judgments.decisions.keys()):
        raise ValueError("review provenance, capture digest and all exported decision IDs are required")

    decisions = []
    for key, row in rows.items():
        blind = reviewed[key]
        if blind.model_copy(update={"expert_severity": None, "explanation_expected": None}) != row:
            raise ValueError("review worksheet contains a changed board, history or played move")
        if blind.expert_severity is None or blind.explanation_expected is None:
            raise ValueError("complete the severity and explanation-needed labels on every blind decision")
        capture_row = captures[key]
        judgment = judgments.decisions[key]
        targets = _claim_targets(capture_row)
        if targets != judgment.claims.keys() or bool(targets) != (judgment.contrast_relevant is not None):
            raise ValueError("review every displayed claim exactly once and rate contrastive relevance on each report")
        claims = []
        for claim_id, rating in judgment.claims.items():
            if rating.kind is None or rating.supported is None:
                raise ValueError("complete kind and support judgments for every displayed claim")
            if (rating.independent_ratings is not None
                    and rating.independent_ratings == (not rating.supported, not rating.supported)):
                raise ValueError("resolved claim support disagrees with both independent ratings")
            claims.append(AdjudicatedClaim(claim_id=claim_id, **rating.model_dump()))
        decisions.append(AdjudicatedDecision(
            decision_id=key, **organizer[key], expert_severity=blind.expert_severity,
            explanation_expected=blind.explanation_expected, claims=tuple(claims),
            predicted_severity=SEVERITY[capture_row["severity"]["objective_deterioration"]],
            confidence=RISK_ORDER[capture_row["ranking_verdict"]] if targets else None,
            contrast_relevant=judgment.contrast_relevant,
        ))
    source = Adjudication(kind="external_adjudication", source=judgments.source, decisions=tuple(decisions))
    report = evaluate_adjudication(source, hashlib.sha256(source.model_dump_json().encode()).hexdigest(),
                                   participants_by_game=participants)
    report.update({"capture_sha256": capture_sha256, "independent_clusters": cluster_count,
                   "review_procedure": judgments.source,
                   "reviewed_worksheet_sha256": hashlib.sha256(reviewed_raw).hexdigest(),
                   "claim_judgments_sha256": hashlib.sha256(judgments_raw).hexdigest(),
                   "risk_order": RISK_ORDER, "unclassified_predictions": sum(d.predicted_severity is None for d in decisions)})
    return report


def _validate(args, rows, organizer, participants, cluster_count):
    reviewed_raw = args.reviewed.read_bytes()
    reviewed = WORKSHEET.validate_json(reviewed_raw)
    raw = args.adjudicated.read_bytes()
    source = Adjudication.model_validate_json(raw)
    decision_ids = {entry.decision_id for entry in source.decisions}
    if rows.keys() != reviewed.keys() or rows.keys() != decision_ids:
        raise ValueError("review worksheet and adjudication must contain exactly the exported study decisions")

    for entry in source.decisions:
        decision_id = entry.decision_id
        review = reviewed[decision_id]
        if review.model_copy(update={"expert_severity": None, "explanation_expected": None}) != rows[decision_id]:
            raise ValueError("review worksheet contains a changed board, history or played move")
        if entry.game_id != organizer[decision_id]["game_id"] or entry.player_id != organizer[decision_id]["player_id"]:
            raise ValueError("adjudication game or player does not match the study PGN")
        if entry.expert_severity != review.expert_severity or entry.explanation_expected is not review.explanation_expected:
            raise ValueError("adjudication labels do not match the completed blind worksheet")

    report = evaluate_adjudication(source, hashlib.sha256(raw).hexdigest(), participants_by_game=participants)
    required = {"factual_precision", "causal_precision", "explanation_coverage", "aurc"}
    if not required <= report["cluster_bootstrap_95pct"].keys():
        raise ValueError("study needs defined factual precision, causal precision, explanation coverage and AURC intervals")
    report["independent_clusters"] = cluster_count
    report["reviewed_worksheet_sha256"] = hashlib.sha256(reviewed_raw).hexdigest()
    return report


def _json_bytes(data):
    return (json.dumps(data, indent=2, allow_nan=False) + "\n").encode("utf-8")


def main(argv):
    mode = argv[0]
    parser = argparse.ArgumentParser(prog=f"python -m chess_coach.eval_bench {mode}")
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--ply", type=int, default=16)
    parser.add_argument("--provenance", type=Path, default=LOCAL / "human-provenance.json")
    parser.add_argument("--dev-pgn", type=Path, default=LOCAL / "human-dev.pgn")
    parser.add_argument("--held-out-pgn", type=Path, default=LOCAL / "human-held-out.pgn")
    parser.add_argument("--output", type=Path, required=True)
    if mode == "validate-adjudication":
        parser.add_argument("--reviewed", type=Path, required=True)
        parser.add_argument("--adjudicated", type=Path, default=LOCAL / "adjudicated-labels.json")
    if mode in {"export-claim-judgments", "evaluate-study"}:
        parser.add_argument("--capture", type=Path, default=LOCAL / "production-capture.json")
    if mode == "evaluate-study":
        parser.add_argument("--reviewed", type=Path, required=True)
        parser.add_argument("--claim-judgments", type=Path, required=True)
    args = parser.parse_args(argv[1:])
    try:
        rows, organizer, participants, cluster_count, ratings = _study(
            args.input, args.provenance, args.dev_pgn, args.held_out_pgn, args.ply,
        )
        if mode == "export-adjudication":
            binding_path = args.output.with_name(args.output.stem + ".organizer.json")
            _write_outputs({
                args.output: WORKSHEET.dump_json(rows, indent=2) + b"\n",
                binding_path: _json_bytes(organizer),
            })
        elif mode == "capture-adjudication":
            published = _capture(args, rows, ratings, cluster_count)
            print(f"{mode}: decisions={len(rows)} published={published} independent_clusters={cluster_count}")
        elif mode in {"export-claim-judgments", "evaluate-study"}:
            captures, digest = _study_capture(args, rows)
            if mode == "export-claim-judgments":
                worksheet = ClaimReview(capture_sha256=digest, source="", decisions={
                    key: DecisionJudgment(claims={claim: ClaimJudgment() for claim in sorted(_claim_targets(row))})
                    for key, row in captures.items()
                })
                _write_outputs({args.output: worksheet.model_dump_json(indent=2).encode() + b"\n"})
                print(f"{mode}: decisions={len(rows)} claims={sum(len(row.claims) for row in worksheet.decisions.values())}")
            else:
                report = _evaluate_study(args, rows, organizer, participants, cluster_count, captures, digest)
                _write_outputs({args.output: _json_bytes(report)})
                print(f"{mode}: decisions={report['decisions']} claims={report['claims']}")
        else:
            _write_outputs({args.output: _json_bytes(_validate(args, rows, organizer, participants, cluster_count))})
    except ValidationError as exc:
        locations = [
            ".".join(str(part) if part in BlindDecision.model_fields or isinstance(part, int) else "[field]"
                     for part in item["loc"])
            for item in exc.errors(include_input=False, include_context=False)
        ]
        print(f"{mode}: invalid schema at {', '.join(locations)}", file=sys.stderr)
        return 1
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"{mode}: {exc}", file=sys.stderr)
        return 1
    return 0
