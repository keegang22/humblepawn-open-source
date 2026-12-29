"""Bounded public archive pages for server-side imports."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from threading import Event
from urllib.parse import urlsplit

import httpx

from backend.app.contracts.stats import ArchiveSelection
from backend.app.importers import (
    CHESSCOM_BASE_URL, CHESSCOM_USER_AGENT, CHESSCOM_BACKOFF_SECONDS,
    LICHESS_BASE_URL, LICHESS_TRANSIENT_BACKOFF_SECONDS, LICHESS_429_WAIT_SECONDS,
    _get_with_retry, _load_lichess_token, classify_time_control, parse_pgn,
)


def identity(source, row):
    if source == "lichess":
        return "lichess:" + row["id"]
    path = urlsplit(row["url"]).path.rstrip("/").lower()
    return "chesscom:" + path


def next_boundary(rows, until, size):
    """Overlap the last millisecond, dropping repeats by ID."""
    if len(rows) < size:
        return None
    boundary = min(int(row["createdAt"]) for row in rows) + 1
    if boundary >= until:
        raise ValueError("Archive cursor did not advance")
    return boundary


def eligible(source, row, selection):
    chesscom = source == "chesscom"
    if chesscom and row.get("rules") != "chess":
        return None
    if not chesscom and row.get("variant", "standard") != "standard":
        return None
    speed = classify_time_control(row.get("time_control"), row.get("time_class") or row.get("speed"))
    if speed not in selection.time_controls:
        return None
    seconds = row["end_time"] if chesscom else row["createdAt"] / 1000
    stamp = datetime.fromtimestamp(seconds, timezone.utc)
    if selection.from_date and stamp.date() < selection.from_date:
        return None
    if selection.to_date and stamp.date() > selection.to_date:
        return None
    return stamp.isoformat()


def parse_public(source, user, row, stamp):
    clock = row.get("clock") or {}
    opening = row.get("opening") or {}
    tc = row.get("time_control")
    if "initial" in clock and "increment" in clock:
        tc = f"{clock['initial']}+{clock['increment']}"
    elif row.get("daysPerTurn"):
        tc = f"1/{row['daysPerTurn'] * 86400}"
    game = parse_pgn(row["pgn"], source=source, username=user,
                     game_id=row["id"] if source == "lichess" else None,
                     time_control=tc, opening_eco=opening.get("eco"), opening_name=opening.get("name"))
    return game.model_copy(update={"created_at": stamp})


def archive_months(urls: list[str], selection: ArchiveSelection) -> list[str]:
    months = []
    for archive in urls:
        match = re.fullmatch(r"https://api\.chess\.com/pub/player/[\w-]+/games/(\d{4}/\d{2})", archive)
        if not match:
            raise ValueError("Unexpected archive URL")
        month = match[1]
        if selection.from_date and month < selection.from_date.strftime("%Y/%m"):
            continue
        if selection.to_date and month > selection.to_date.strftime("%Y/%m"):
            continue
        months.append(archive)
    return sorted(set(months), reverse=True)


class Archive:
    def __init__(self, source: str, selection: ArchiveSelection, cursor: dict,
                 stop: Event, emit):
        self.source = source
        self.selection = selection
        self.user = getattr(selection, source + "_username")
        self.cursor = cursor
        self.stop = stop
        self.emit = emit
        self.chesscom = source == "chesscom"
        self.headers = {"User-Agent": CHESSCOM_USER_AGENT}
        if not self.chesscom and (token := _load_lichess_token()):
            self.headers["Authorization"] = f"Bearer {token}"

    def status(self, message, **extra):
        self.emit("platform", {"source": self.source, "message": message, **extra})

    def check(self):
        if self.stop.is_set():
            raise InterruptedError

    def wait(self, delay):
        self.status(f"Retrying in {delay:.0f}s")
        if self.stop.wait(delay):
            raise InterruptedError

    def get(self, http, url, params=None):
        self.check()
        headers = dict(self.headers)
        if params:
            headers["Accept"] = "application/x-ndjson"
        return _get_with_retry(
            http, url, headers=headers, params=params, sleep_fn=self.wait, check_cancel=self.check,
            backoff_schedule=CHESSCOM_BACKOFF_SECONDS if self.chesscom else LICHESS_TRANSIENT_BACKOFF_SECONDS,
            rate_limit_delay=None if self.chesscom else LICHESS_429_WAIT_SECONDS,
            retry_transient_errors=True,
        )

    def months(self, http):
        if "months" not in self.cursor:
            url = f"{CHESSCOM_BASE_URL}/player/{self.user.lower()}/games/archives"
            self.cursor["months"] = archive_months(self.get(http, url).json()["archives"], self.selection)
        return self.cursor["months"]

    def pages(self, http):
        if self.chesscom:
            months = self.months(http)
            for i in range(self.cursor.get("index", 0), len(months)):
                self.status(f"Month {i + 1} of {len(months)}")
                yield sorted(self.get(http, months[i]).json()["games"],
                             key=lambda row: row.get("end_time", 0), reverse=True)
                self.cursor["index"] = i + 1
            return
        end = self.cursor["until"]
        size = max(3, min(100, self.selection.count or 100))
        url = f"{LICHESS_BASE_URL}/api/games/user/{self.user}"
        while end is not None:
            self.status("Reading public games")
            params = {"max": size, "until": end, "sort": "dateDesc",
                      "perfType": ",".join(self.selection.time_controls),
                      "moves": True, "pgnInJson": True, "clocks": True, "evals": True, "opening": True}
            if self.selection.from_date:
                params["since"] = int(datetime.combine(self.selection.from_date, datetime.min.time(),
                                                       timezone.utc).timestamp() * 1000)
            rows = [json.loads(line) for line in self.get(http, url, params).iter_lines() if line]
            yield rows
            end = next_boundary(rows, end, size)
            self.cursor["until"] = end

    def games(self):
        with httpx.Client(timeout=30) as http:
            previous = set()
            for page in self.pages(http):
                current = set()
                for row in page:
                    self.check()
                    snapshot = self.cursor.get("snapshot")
                    if self.chesscom and snapshot is not None and row.get("end_time", 0) > snapshot:
                        continue
                    stamp = eligible(self.source, row, self.selection)
                    if not stamp:
                        continue
                    key = identity(self.source, row)
                    if key not in previous and key not in current:
                        yield stamp, key, row
                    current.add(key)
                previous = current
