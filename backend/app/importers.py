"""PGN parsing and rate-limited Chess.com/Lichess game import with time-control and range filtering."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import sqlite3
import time
from email.utils import parsedate_to_datetime
from threading import Lock
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, TypeVar

import chess.pgn
import httpx
from dotenv import dotenv_values

from backend.app.analysis.openings import identify_opening
from backend.app.conditional_cache import ConditionalCache
from backend.app.config import USER_AGENT, chesscom_user_agent
from backend.app.db import upsert_game
from backend.app.paths import ENV_FILE
from backend.app.schemas import (
    ImportedGame,
    ImportedMove,
    PlatformScope,
    RangeSpec,
    TimeControlCategory,
)

logger = logging.getLogger(__name__)
T = TypeVar("T")

BACKEND_ENV_PATH = ENV_FILE

CHESSCOM_BASE_URL = "https://api.chess.com/pub"
CHESSCOM_USER_AGENT = chesscom_user_agent()
CHESSCOM_BACKOFF_SECONDS = (4.0, 8.0, 16.0)
# Finished months never change, and Chess.com answers 304 to their validators.
CHESSCOM_CACHE = ConditionalCache(max_bytes=16 * 1024 * 1024)

LICHESS_BASE_URL = "https://lichess.org"
LICHESS_USER_AGENT = USER_AGENT
LICHESS_429_WAIT_SECONDS = 60.0
LICHESS_TRANSIENT_BACKOFF_SECONDS = (1.0, 2.0, 4.0)

MAX_PGN_BYTES = 256 * 1024


def _compute_game_id(headers: chess.pgn.Headers, uci_moves: list[str]) -> str:
    """Compute a deterministic SHA-256 game ID from normalized headers and UCI moves."""
    normalized = "|".join(
        [
            headers.get("White", "").strip().lower(),
            headers.get("Black", "").strip().lower(),
            headers.get("Date", "").strip(),
            headers.get("Result", "").strip(),
            " ".join(uci_moves),
        ]
    )
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _infer_user_color(
    white: str,
    black: str,
    username: str | None,
) -> Literal["white", "black"] | None:
    if not username:
        return None
    target = username.strip().lower()
    if white.strip().lower() == target:
        return "white"
    if black.strip().lower() == target:
        return "black"
    return None


def _pgn_timestamp(headers: chess.pgn.Headers) -> str:
    day = headers.get("UTCDate") or headers.get("Date")
    if day and "?" not in day:
        try:
            time_part = headers.get("UTCTime") or "00:00:00"
            stamp = datetime.fromisoformat(f"{day.replace('.', '-')}T{time_part}")
            return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()
        except ValueError:
            logger.warning("Invalid date in PGN. Using import time.")
    return datetime.now(timezone.utc).isoformat()


def parse_pgn(
    pgn_text: str,
    *,
    source: str = "pgn",
    username: str | None = None,
    user_color: Literal["white", "black"] | None = None,
    game_id: str | None = None,
    time_control: str | None = None,
    opening_eco: str | None = None,
    opening_name: str | None = None,
) -> ImportedGame:
    """Parse a raw PGN string via python-chess, extracting moves, clocks, evals, and opening."""
    if not pgn_text or not pgn_text.strip():
        raise ValueError("PGN text is empty")
    if len(pgn_text.encode("utf-8")) > MAX_PGN_BYTES:
        raise ValueError(f"PGN exceeds maximum size of {MAX_PGN_BYTES} bytes")

    stream = io.StringIO(pgn_text)
    game = chess.pgn.read_game(stream)
    if game is None or game.errors or stream.read().strip():
        raise ValueError("Expected one valid PGN game")

    headers = game.headers
    white = headers.get("White", "Unknown")
    black = headers.get("Black", "Unknown")
    result = headers.get("Result", "*")
    resolved_time_control = time_control or headers.get("TimeControl")

    board = game.board()
    if not board.is_valid():
        raise ValueError("Invalid PGN starting position")
    moves: list[ImportedMove] = []
    uci_moves: list[str] = []

    for ply, node in enumerate(game.mainline(), start=1):
        move = node.move
        if move not in board.legal_moves or board.is_game_over():
            raise ValueError("Invalid PGN move sequence")
        san = board.san(move)
        uci = move.uci()
        board.push(move)
        uci_moves.append(uci)

        pov_score = node.eval()
        eval_cp: int | None = None
        eval_mate: int | None = None
        if pov_score is not None:
            white_score = pov_score.white()
            eval_mate = white_score.mate()
            if eval_mate is None:
                eval_cp = white_score.score()

        moves.append(
            ImportedMove(
                ply=ply,
                uci=uci,
                san=san,
                clock_seconds=node.clock(),
                eval_cp=eval_cp,
                eval_mate=eval_mate,
            )
        )

    if board.is_game_over() and result not in ("*", board.result()):
        raise ValueError("PGN result conflicts with the final position")
    detected_eco = opening_eco or headers.get("ECO")
    detected_name = opening_name or headers.get("Opening")
    if not detected_eco or not detected_name:
        matched_opening = identify_opening(game)
        if matched_opening is not None:
            detected_eco = detected_eco or matched_opening.eco
            detected_name = detected_name or matched_opening.name

    resolved_color = user_color or _infer_user_color(white, black, username)
    resolved_id = game_id or _compute_game_id(headers, uci_moves)

    return ImportedGame(
        game_id=resolved_id,
        source=source,
        pgn=pgn_text.strip(),
        white=white,
        black=black,
        user_color=resolved_color,
        result=result,
        time_control=resolved_time_control,
        opening_eco=detected_eco,
        opening_name=detected_name,
        created_at=_pgn_timestamp(headers),
        moves=moves,
    )


def is_demo_game(game: ImportedGame) -> bool:
    return any(
        name.strip().casefold() in {"morphy", "paul morphy", "morphy, paul", "opponenta", "opponentb"}
        for name in (game.white, game.black)
    )


def save_imported_game(
    conn: sqlite3.Connection,
    game: ImportedGame,
    *,
    user_id: str | None = None,
    is_ephemeral: bool = False,
    is_seed: bool = False,
) -> str:
    """Persist an ImportedGame to the SQLite games table and return its game_id."""
    if (is_ephemeral or is_seed or re.match(r"^(?:(?:u|guest)_[^_]+_)?temp_", game.game_id)
            or (user_id is not None and is_demo_game(game))):
        raise ValueError("Temporary and seed games cannot be saved")
    record = game.to_db_dict()
    record["user_id"] = user_id
    record["is_ephemeral"] = int(bool(is_ephemeral))
    record["is_seed"] = int(bool(is_seed))
    upsert_game(conn, record, import_only=True)
    return game.game_id


def _load_lichess_token(env_path: Path | str | None = None) -> str | None:
    """Read optional LICHESS_TOKEN from backend/.env or environment."""
    path = Path(env_path) if env_path is not None else BACKEND_ENV_PATH
    if path.exists():
        values = dotenv_values(path)
        token = values.get("LICHESS_TOKEN")
        if token and token.strip():
            return token.strip()
    env_token = os.getenv("LICHESS_TOKEN")
    return env_token.strip() if env_token and env_token.strip() else None


class LichessUserNotFoundError(Exception):
    """Raised only when Lichess profile lookup confirms a missing user."""


_HOST_LOCKS = {host: Lock() for host in ("api.chess.com", "lichess.org")}
_COOLDOWNS: dict[str, float] = {}


def retry_delay(header: str | None, fallback: float) -> float:
    if header:
        try:
            seconds = float(header) if header.isdecimal() else parsedate_to_datetime(header).timestamp() - time.time()
            return max(fallback, seconds)
        except (ValueError, TypeError, OverflowError, OSError):
            return fallback
    return fallback


def _get_with_retry(
    client: httpx.Client,
    url: str,
    *,
    headers: dict[str, str],
    params: dict[str, Any] | None = None,
    backoff_schedule: tuple[float, ...],
    sleep_fn: Callable[[float], None],
    rate_limit_delay: float | None = None,
    retry_transient_errors: bool = False,
    check_cancel: Callable[[], None] | None = None,
) -> httpx.Response:
    """Retry transient network, server, and rate-limit failures before raising."""
    for attempt in range(len(backoff_schedule) + 1):
        try:
            host = httpx.URL(url).host
            with _HOST_LOCKS.get(host, Lock()):
                remaining = _COOLDOWNS.get(host, 0) - time.monotonic()
                if check_cancel:
                    check_cancel()
                if remaining > 0 and (sleep_fn is time.sleep or check_cancel):
                    if remaining > 61:
                        raise httpx.HTTPStatusError("Platform cooling down", request=httpx.Request("GET", url),
                                                    response=httpx.Response(429))
                    sleep_fn(remaining)
                if check_cancel:
                    check_cancel()
                cacheable = url.startswith(CHESSCOM_BASE_URL) and params is None
                validators, cached = CHESSCOM_CACHE.request_headers(url) if cacheable else ({}, None)
                resp = client.get(url, headers={**headers, **validators}, params=params)
                if cacheable and resp.status_code == 304 and cached is not None:
                    return CHESSCOM_CACHE.replay(cached, resp)
                if cacheable and resp.status_code == 200:
                    CHESSCOM_CACHE.store(url, resp)
                if resp.status_code == 429:
                    fallback = rate_limit_delay or backoff_schedule[min(attempt, len(backoff_schedule) - 1)]
                    delay = retry_delay(resp.headers.get("Retry-After"), fallback)
                    if sleep_fn is time.sleep or check_cancel:
                        _COOLDOWNS[host] = time.monotonic() + delay
        except httpx.RequestError:
            if not retry_transient_errors or attempt >= len(backoff_schedule):
                raise
            sleep_fn(backoff_schedule[attempt])
            continue

        if resp.status_code == 429:
            if attempt >= len(backoff_schedule):
                resp.raise_for_status()
            if delay > 61:
                resp.raise_for_status()
            sleep_fn(delay)
            continue
        if resp.status_code >= 500:
            if not retry_transient_errors or attempt >= len(backoff_schedule):
                resp.raise_for_status()
            sleep_fn(backoff_schedule[attempt])
            continue

        resp.raise_for_status()
        return resp

    raise RuntimeError("Retry loop exited without a response")


def list_chesscom_archives(
    username: str,
    client: httpx.Client | None = None,
    *,
    sleep_fn: Callable[[float], None] | None = None,
) -> list[str]:
    """List monthly archive URLs for a Chess.com player (oldest to newest)."""
    clean_user = username.strip().lower()
    if not clean_user:
        raise ValueError("Chess.com username must not be empty")

    resolved_sleep = sleep_fn if sleep_fn is not None else time.sleep
    url = f"{CHESSCOM_BASE_URL}/player/{clean_user}/games/archives"
    headers = {"User-Agent": CHESSCOM_USER_AGENT}

    if client is not None:
        resp = _get_with_retry(
            client, url, headers=headers, backoff_schedule=CHESSCOM_BACKOFF_SECONDS, sleep_fn=resolved_sleep
        )
        return list(resp.json().get("archives", []))

    with httpx.Client(timeout=20.0) as owned_client:
        resp = _get_with_retry(
            owned_client, url, headers=headers, backoff_schedule=CHESSCOM_BACKOFF_SECONDS, sleep_fn=resolved_sleep
        )
        return list(resp.json().get("archives", []))


def classify_time_control(
    time_control: str | None,
    speed: str | None = None,
) -> TimeControlCategory | None:
    """Classify a PGN/API time control string or speed label into rapid/blitz/bullet/classical."""
    if speed:
        lowered_speed = speed.strip().lower()
        if lowered_speed in ("rapid", "blitz", "bullet", "classical"):
            return lowered_speed  # type: ignore[return-value]
        if lowered_speed == "ultrabullet":
            return "bullet"
        if lowered_speed in ("daily", "correspondence"):
            return "classical"

    if not time_control:
        return None
    raw = time_control.strip()
    if not raw or raw in ("-", "?"):
        return None
    if "/" in raw:
        return "classical"

    parts = raw.split("+", 1)
    try:
        initial = int(parts[0])
        increment = int(parts[1]) if len(parts) > 1 else 0
    except ValueError:
        return None

    # Standard 40-move game heuristic matching Lichess/Chess.com speed buckets.
    est_seconds = initial + (40 * increment)
    if est_seconds < 180:
        return "bullet"
    if est_seconds < 600:
        return "blitz"
    if est_seconds < 1800:
        return "rapid"
    return "classical"


def apply_range_spec(items: Sequence[T], range_spec: RangeSpec) -> list[T]:
    """Slice a newest-first sequence according to a 1-based inclusive RangeSpec."""
    seq = list(items)
    if not seq:
        return []
    if range_spec.mode == "all":
        return seq
    if range_spec.mode == "last_n":
        return seq[: range_spec.end]
    if range_spec.mode == "first_n":
        oldest_first = list(reversed(seq))
        return oldest_first[: range_spec.end]

    start_idx = range_spec.start - 1
    end_idx = range_spec.end
    if range_spec.anchor == "first_played":
        oldest_first = list(reversed(seq))
        return oldest_first[start_idx:end_idx]
    return seq[start_idx:end_idx]


def fetch_chesscom_games(
    username: str,
    limit: int = 20,
    client: httpx.Client | None = None,
    *,
    sleep_fn: Callable[[float], None] | None = None,
    time_controls: Sequence[TimeControlCategory] | None = None,
    stop_after: int | None = None,
    max_archives: int | None = None,
) -> list[ImportedGame]:
    """Fetch a player's standard chess games from Chess.com PubAPI (newest-first)."""
    if limit <= 0:
        return []

    tc_filter = set(time_controls) if time_controls else None
    resolved_sleep = sleep_fn if sleep_fn is not None else time.sleep
    clean_user = username.strip().lower()
    headers = {"User-Agent": CHESSCOM_USER_AGENT}
    cap = stop_after if stop_after is not None else limit

    def _run(http: httpx.Client) -> list[ImportedGame]:
        archives = list_chesscom_archives(clean_user, client=http, sleep_fn=resolved_sleep)
        imported: list[ImportedGame] = []
        # Strictly serial newest-month-first iteration per Chess.com PubAPI rate rules.
        if max_archives is not None:
            archives = archives[-max_archives:]
        for archive_url in reversed(archives):
            resp = _get_with_retry(
                http,
                archive_url,
                headers=headers,
                backoff_schedule=CHESSCOM_BACKOFF_SECONDS,
                sleep_fn=resolved_sleep,
            )
            for raw_game in reversed(resp.json().get("games", [])):
                if raw_game.get("rules") != "chess" or not raw_game.get("pgn"):
                    continue
                tc_cat = classify_time_control(
                    raw_game.get("time_control"),
                    raw_game.get("time_class"),
                )
                if tc_filter is not None and tc_cat not in tc_filter:
                    continue
                parsed = parse_pgn(
                    raw_game["pgn"],
                    source="chesscom",
                    username=clean_user,
                    time_control=raw_game.get("time_control"),
                )
                end_time = raw_game.get("end_time")
                if end_time is not None:
                    try:
                        created_iso = datetime.fromtimestamp(
                            float(end_time), tz=timezone.utc
                        ).isoformat()
                        parsed = parsed.model_copy(update={"created_at": created_iso})
                    except (TypeError, ValueError, OverflowError, OSError):
                        logger.warning("Invalid Chess.com end time. Retaining PGN date.")
                imported.append(parsed)
                if cap > 0 and len(imported) >= cap:
                    return imported
        return imported

    if client is not None:
        return _run(client)
    with httpx.Client(timeout=30.0) as owned_client:
        return _run(owned_client)


def fetch_lichess_games(
    username: str,
    limit: int = 20,
    *,
    env_path: Path | str | None = None,
    client: httpx.Client | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    time_controls: Sequence[TimeControlCategory] | None = None,
) -> list[ImportedGame]:
    """Fetch a player's recent games from Lichess API with clocks, evals, and opening."""
    if limit <= 0:
        return []

    resolved_sleep = sleep_fn if sleep_fn is not None else time.sleep
    clean_user = username.strip()
    if not clean_user:
        raise ValueError("Lichess username must not be empty")

    profile_url = f"{LICHESS_BASE_URL}/api/user/{clean_user}"
    url = f"{LICHESS_BASE_URL}/api/games/user/{clean_user}"
    params: dict[str, Any] = {
        "max": limit,
        "pgnInJson": "true",
        "clocks": "true",
        "evals": "true",
        "opening": "true",
    }
    if time_controls:
        params["perfType"] = ",".join(dict.fromkeys(time_controls))
    headers = {
        "Accept": "application/x-ndjson",
        "User-Agent": LICHESS_USER_AGENT,
    }
    token = _load_lichess_token(env_path=env_path)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    profile_headers = {**headers, "Accept": "application/json"}

    def _run(http: httpx.Client) -> list[ImportedGame]:
        try:
            _get_with_retry(
                http,
                profile_url,
                headers=profile_headers,
                backoff_schedule=LICHESS_TRANSIENT_BACKOFF_SECONDS,
                sleep_fn=resolved_sleep,
                rate_limit_delay=LICHESS_429_WAIT_SECONDS,
                retry_transient_errors=True,
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise LichessUserNotFoundError(clean_user) from exc
            raise
        resp = _get_with_retry(
            http,
            url,
            headers=headers,
            params=params,
            backoff_schedule=LICHESS_TRANSIENT_BACKOFF_SECONDS,
            sleep_fn=resolved_sleep,
            rate_limit_delay=LICHESS_429_WAIT_SECONDS,
            retry_transient_errors=True,
        )
        imported: list[ImportedGame] = []
        tc_filter = set(time_controls) if time_controls else None
        for line in resp.text.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            payload = json.loads(stripped)
            pgn_text = payload.get("pgn")
            if not pgn_text:
                continue
            opening = payload.get("opening") or {}
            clock = payload.get("clock") or {}
            tc = f"{clock['initial']}+{clock['increment']}" if "initial" in clock and "increment" in clock else None
            tc_cat = classify_time_control(tc, payload.get("speed") or payload.get("perf"))
            if tc_filter is not None and tc_cat not in tc_filter:
                continue
            parsed = parse_pgn(
                pgn_text,
                source="lichess",
                username=clean_user,
                game_id=payload.get("id"),
                time_control=tc,
                opening_eco=opening.get("eco"),
                opening_name=opening.get("name"),
            )
            last_move_at = payload.get("lastMoveAt") or payload.get("createdAt")
            if last_move_at is not None:
                try:
                    created_iso = datetime.fromtimestamp(
                        float(last_move_at) / 1000.0, tz=timezone.utc
                    ).isoformat()
                    parsed = parsed.model_copy(update={"created_at": created_iso})
                except (TypeError, ValueError, OverflowError, OSError):
                    logger.warning("Invalid Lichess timestamp. Retaining PGN date.")
            imported.append(parsed)
        return imported

    if client is not None:
        return _run(client)
    with httpx.Client(timeout=30.0) as owned_client:
        return _run(owned_client)


def _needs_full_history(range_spec: RangeSpec) -> bool:
    return bool(range_spec.from_date or range_spec.to_date) or range_spec.mode in ("all", "first_n") or (
        range_spec.mode == "custom" and range_spec.anchor == "first_played"
    )


def fetch_games_for_scope(
    *,
    platform_scope: PlatformScope,
    chesscom_username: str | None = None,
    lichess_username: str | None = None,
    time_controls: Sequence[TimeControlCategory] | None = None,
    range_spec: RangeSpec | None = None,
    client: httpx.Client | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    max_per_platform: int = 200,
    max_archives: int | None = None,
) -> list[ImportedGame]:
    """Fetch, filter, merge (if combined), and slice games according to platform scope and RangeSpec."""
    spec = range_spec or RangeSpec()
    tc_list = list(time_controls) if time_controls else ["rapid", "blitz", "bullet", "classical"]
    # Fetch full cap when date or oldest-first filters prevent stopping at spec.end.
    per_platform_cap = max_per_platform if _needs_full_history(spec) else min(max_per_platform, spec.end)

    collected: list[ImportedGame] = []
    if platform_scope in ("chesscom", "combined") and chesscom_username and chesscom_username.strip():
        collected.extend(
            fetch_chesscom_games(
                chesscom_username.strip(),
                limit=per_platform_cap,
                client=client,
                sleep_fn=sleep_fn,
                time_controls=tc_list,
                stop_after=per_platform_cap,
                max_archives=max_archives,
            )
        )
    if platform_scope in ("lichess", "combined") and lichess_username and lichess_username.strip():
        collected.extend(
            fetch_lichess_games(
                lichess_username.strip(),
                limit=per_platform_cap,
                client=client,
                sleep_fn=sleep_fn,
                time_controls=tc_list,
            )
        )

    collected = [g for g in collected if g.moves and spec.includes(g.created_at)]
    collected.sort(key=lambda g: (g.created_at, g.game_id), reverse=True)
    return apply_range_spec(collected, spec)


def _epoch_seconds_to_iso(value: Any) -> str | None:
    """Convert a platform epoch timestamp to UTC ISO-8601, or None when invalid."""
    try:
        return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _archive_month(archive_url: str) -> tuple[int, int] | None:
    """Extract (year, month) from a Chess.com monthly archive URL, if present."""
    parts = archive_url.rstrip("/").split("/")
    if len(parts) < 2:
        return None
    try:
        return int(parts[-2]), int(parts[-1])
    except ValueError:
        return None


def count_games_for_scope(
    *,
    platform_scope: PlatformScope,
    chesscom_username: str | None = None,
    lichess_username: str | None = None,
    time_controls: Sequence[TimeControlCategory] | None = None,
    range_spec: RangeSpec | None = None,
    client: httpx.Client | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    max_archives: int | None = None,
    max_per_platform: int = 200,
) -> tuple[int, int]:
    """Count matching games from raw platform JSON metadata only.

    Applies serial requests per host, standard-chess rules, per-platform cap,
    and date bounds as the batch import, but never parses PGNs or identifies
    openings, so archive previews finish quickly instead of timing out at the
    gateway. Returns (selected, total_available) newest-first.
    """
    spec = range_spec or RangeSpec()
    if spec.mode == "last_n":
        max_per_platform = min(max_per_platform, spec.end)
    tc_filter = set(time_controls) if time_controls else None
    resolved_sleep = sleep_fn if sleep_fn is not None else time.sleep
    chesscom_dates: list[str] = []
    lichess_dates: list[str] = []

    def _count_chesscom(http: httpx.Client) -> None:
        clean_user = str(chesscom_username).strip().lower()
        headers = {"User-Agent": CHESSCOM_USER_AGENT}
        archives = list_chesscom_archives(clean_user, client=http, sleep_fn=resolved_sleep)
        if max_archives is not None:
            archives = archives[-max_archives:]
        # Strictly serial newest-month-first iteration per Chess.com PubAPI rate rules.
        for archive_url in reversed(archives):
            month = _archive_month(archive_url)
            if month is not None:
                # Archives are monthly and newest-first, so date bounds bound the walk.
                if spec.to_date and month > (spec.to_date.year, spec.to_date.month):
                    continue
                if spec.from_date and month < (spec.from_date.year, spec.from_date.month):
                    break
            resp = _get_with_retry(
                http,
                archive_url,
                headers=headers,
                backoff_schedule=CHESSCOM_BACKOFF_SECONDS,
                sleep_fn=resolved_sleep,
            )
            fallback_day = f"{month[0]:04d}-{month[1]:02d}-01" if month else None
            for raw_game in reversed(resp.json().get("games", [])):
                if raw_game.get("rules") != "chess":
                    continue
                tc_cat = classify_time_control(
                    raw_game.get("time_control"), raw_game.get("time_class")
                )
                if tc_filter is not None and tc_cat not in tc_filter:
                    continue
                created = _epoch_seconds_to_iso(raw_game.get("end_time"))
                if created is None and fallback_day:
                    created = f"{fallback_day}T00:00:00+00:00"
                if created is None:
                    continue
                if not spec.includes(created):
                    continue
                chesscom_dates.append(created)
                if len(chesscom_dates) >= max_per_platform:
                    return

    def _count_lichess(http: httpx.Client) -> None:
        clean_user = str(lichess_username).strip()
        profile_url = f"{LICHESS_BASE_URL}/api/user/{clean_user}"
        url = f"{LICHESS_BASE_URL}/api/games/user/{clean_user}"
        # Lightweight metadata request: no clocks, evals, or opening payloads.
        params: dict[str, Any] = {"max": max_per_platform, "moves": "false"}
        if tc_filter:
            params["perfType"] = ",".join(dict.fromkeys(tc_filter))
        headers = {"Accept": "application/x-ndjson", "User-Agent": LICHESS_USER_AGENT}
        token = _load_lichess_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        profile_headers = {**headers, "Accept": "application/json"}
        try:
            _get_with_retry(
                http,
                profile_url,
                headers=profile_headers,
                backoff_schedule=LICHESS_TRANSIENT_BACKOFF_SECONDS,
                sleep_fn=resolved_sleep,
                rate_limit_delay=LICHESS_429_WAIT_SECONDS,
                retry_transient_errors=True,
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise LichessUserNotFoundError(clean_user) from exc
            raise
        resp = _get_with_retry(
            http,
            url,
            headers=headers,
            params=params,
            backoff_schedule=LICHESS_TRANSIENT_BACKOFF_SECONDS,
            sleep_fn=resolved_sleep,
            rate_limit_delay=LICHESS_429_WAIT_SECONDS,
            retry_transient_errors=True,
        )
        for line in resp.text.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            payload = json.loads(stripped)
            tc_cat = classify_time_control(None, payload.get("speed") or payload.get("perf"))
            if tc_filter is not None and tc_cat not in tc_filter:
                continue
            last_move_at = payload.get("lastMoveAt") or payload.get("createdAt")
            created = _epoch_seconds_to_iso(
                float(last_move_at) / 1000.0 if last_move_at is not None else None
            )
            if created is None:
                continue
            lichess_dates.append(created)
            if len(lichess_dates) >= max_per_platform:
                return

    def count_platform(counter: Callable[[httpx.Client], None]) -> None:
        if client is not None:
            counter(client)
        else:
            with httpx.Client(timeout=30.0) as owned_client:
                counter(owned_client)

    counters = []
    if platform_scope in ("chesscom", "combined") and chesscom_username and chesscom_username.strip():
        counters.append(_count_chesscom)
    if platform_scope in ("lichess", "combined") and lichess_username and lichess_username.strip():
        counters.append(_count_lichess)
    if len(counters) == 2:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(count_platform, counter) for counter in counters]
            first, second = (future.exception() for future in futures)
            if first and second:
                raise first
            if first:
                chesscom_dates.clear()
            if second:
                lichess_dates.clear()
    elif counters:
        count_platform(counters[0])

    # Newest-first ordering matches the batch import's merge order.
    candidates = sorted(chesscom_dates + lichess_dates, reverse=True)
    candidates = [d for d in candidates if spec.includes(d)]
    return len(apply_range_spec(candidates, spec)), len(candidates)


def count_matching_games_for_scope(
    *,
    platform_scope: PlatformScope,
    chesscom_username: str | None = None,
    lichess_username: str | None = None,
    time_controls: Sequence[TimeControlCategory] | None = None,
    range_spec: RangeSpec | None = None,
    client: httpx.Client | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    max_archives: int | None = None,
    max_lichess: int = 200,
) -> tuple[int, int]:
    """Backward-compatible alias for count_games_for_scope."""
    return count_games_for_scope(
        platform_scope=platform_scope, chesscom_username=chesscom_username,
        lichess_username=lichess_username, time_controls=time_controls,
        range_spec=range_spec, client=client, sleep_fn=sleep_fn,
        max_archives=max_archives, max_per_platform=max_lichess,
    )
