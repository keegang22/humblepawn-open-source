"""Prepare deterministic, disjoint human calibration splits from a local Lichess export."""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import chess
import chess.pgn

from chess_coach.config import ROOT
from chess_coach.contracts.chess_domain import identity_digest
from chess_coach.eval_bench import near_duplicate_position_hash
from chess_coach.eval_bench.external import HumanCorpus, HumanGame, HumanSplit


LICHESS_GAME = re.compile(r"https://lichess\.org/([A-Za-z0-9]{8})")
RESULTS = {"1-0", "0-1", "1/2-1/2"}


class _GameBuilder(chess.pgn.GameBuilder):
    def handle_error(self, error):
        self.game.errors.append(error)


@dataclass
class Split:
    games: list[HumanGame] = field(default_factory=list)
    pgns: list[str] = field(default_factory=list)
    players: set[str] = field(default_factory=set)
    positions: set[str] = field(default_factory=set)
    counts: Counter[int] = field(default_factory=Counter)

    def add(self, meta, pgn, band, position):
        self.games.append(meta)
        self.pgns.append(pgn)
        self.players.update((meta.white_id, meta.black_id))
        self.positions.add(position)
        self.counts[band] += 1

    def payload(self):
        raw = ("\n\n".join(self.pgns) + "\n").encode("utf-8")
        return raw, HumanSplit(pgn_sha256=hashlib.sha256(raw).hexdigest(), games=tuple(self.games))


def _headers(game):
    headers = game.headers
    match = LICHESS_GAME.fullmatch(headers.get("Site", ""))
    if not match or game.errors or headers["Result"] not in RESULTS or headers.get("SetUp") or headers.get("FEN"):
        return None
    if headers.get("Variant", "Standard") != "Standard" or any(
        headers.get(tag, "").upper() == "BOT" for tag in ("WhiteTitle", "BlackTitle")
    ):
        return None
    time_control = headers.get("TimeControl", "").strip()
    names = tuple(headers.get(color, "").strip().casefold() for color in ("White", "Black"))
    if not time_control or any(name in {"", "?"} for name in names) or names[0] == names[1]:
        return None
    try:
        ratings = tuple(int(headers[color + "Elo"]) for color in ("White", "Black"))
    except (KeyError, ValueError):
        return None
    if not all(100 <= rating <= 3500 for rating in ratings):
        return None
    players = tuple(identity_digest("lichess-calibration-player", name) for name in names)
    return match[1], time_control, players, ratings


def _place(game, headers, splits, quotas, min_ply):
    game_id, time_control, players, ratings = headers
    moves = list(game.mainline_moves())
    board = game.board()
    for ply, move in enumerate(moves):
        rating = ratings[0] if board.turn == chess.WHITE else ratings[1]
        band = rating // 200 * 200
        if ply >= min_ply and band in quotas:
            position = near_duplicate_position_hash(board.fen())
            for index in sorted(range(2), key=lambda i: splits[i].counts[band]):
                split, other = splits[index], splits[1 - index]
                if (split.counts[band] < quotas[band] and not any(p in other.players for p in players)
                        and position not in split.positions and position not in other.positions):
                    meta = HumanGame(game_id=game_id, white_id=players[0], black_id=players[1],
                                     platform="lichess", time_control=time_control, decision_plies=(ply,))
                    clean = chess.pgn.Game.from_board(game.end().board())
                    clean.headers.update(GameId=game_id, WhiteElo=str(ratings[0]), BlackElo=str(ratings[1]),
                                         Result=game.headers["Result"], TimeControl=time_control)
                    pgn = clean.accept(chess.pgn.StringExporter(headers=True, variations=False, comments=False))
                    split.add(meta, pgn, band, position)
                    return True
        board.push(move)
    return False


def _write_outputs(outputs):
    if any(path.exists() for path in outputs):
        raise FileExistsError("calibration output already exists; use a fresh output directory")
    next(iter(outputs)).parent.mkdir(parents=True, exist_ok=True)
    created = []
    try:
        for path, data in outputs.items():
            with path.open("xb") as handle:
                created.append(path)
                handle.write(data)
    except BaseException:
        for path in created:
            path.unlink()
        raise


def stratify(source_pgn, source_url, output_dir, *, bands, games_per_band, min_ply):
    url = urlsplit(source_url)
    if (url.scheme, url.netloc) != ("https", "database.lichess.org") or not url.path.startswith("/standard/"):
        raise ValueError("source URL must identify a Lichess standard game export")
    if url.query or url.fragment:
        raise ValueError("source URL must omit query and fragment components")
    if (not bands or any(band not in range(0, 3501, 200) for band in bands)
            or games_per_band <= 0 or min_ply < 0):
        raise ValueError("provide valid 200-point band starts, a positive quota and a nonnegative minimum ply")
    if source_pgn.suffix.lower() != ".pgn":
        raise ValueError("expected a local, decompressed UTF-8 .pgn file")
    quotas = dict.fromkeys(bands, games_per_band)
    splits = (Split(), Split())
    selected_games = set()
    target = sum(quotas.values())
    with source_pgn.open(encoding="utf-8-sig") as stream:
        while (game := chess.pgn.read_game(stream, Visitor=_GameBuilder)) is not None:
            headers = _headers(game)
            if headers and headers[0] not in selected_games and _place(game, headers, splits, quotas, min_ply):
                selected_games.add(headers[0])
            if all(len(split.games) == target for split in splits):
                break
    if any(len(split.games) != target for split in splits):
        shortfalls = [
            f"{name}:{band}={split.counts[band]}/{quota}"
            for name, split in zip(("dev", "held_out"), splits, strict=True)
            for band, quota in sorted(quotas.items()) if split.counts[band] < quota
        ]
        raise ValueError("insufficient disjoint games for the requested quotas (" + ", ".join(shortfalls) + ")")
    dev_raw, dev = splits[0].payload()
    held_raw, held_out = splits[1].payload()
    corpus = HumanCorpus(kind="external_human_pgn", source=source_url, dev=dev, held_out=held_out)
    _write_outputs({
        output_dir / "human-dev.pgn": dev_raw,
        output_dir / "human-held-out.pgn": held_raw,
        output_dir / "human-provenance.json": (corpus.model_dump_json(indent=2) + "\n").encode("utf-8"),
    })
    return target


def main(argv):
    parser = argparse.ArgumentParser(prog="python -m chess_coach.eval_bench stratify-pgn")
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--source-url", required=True)
    parser.add_argument("--rating-band", type=int, action="append", required=True)
    parser.add_argument("--games-per-band", type=int, required=True)
    parser.add_argument("--min-ply", type=int, default=16)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "artifacts/m8b_local")
    args = parser.parse_args(argv)
    try:
        count = stratify(args.input, args.source_url, args.output_dir, bands=args.rating_band,
                         games_per_band=args.games_per_band, min_ply=args.min_ply)
    except (OSError, ValueError) as exc:
        print(f"stratify-pgn: {exc}", file=sys.stderr)
        return 1
    print(f"stratify-pgn: dev_games={count} held_out_games={count}")
    return 0
