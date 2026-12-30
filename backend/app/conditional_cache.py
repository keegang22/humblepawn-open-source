"""Remember validators and bodies so an unchanged download is confirmed instead of repeated.

Entries live in process memory only, so nothing about a player is written to disk and a restart
starts empty. The total size is bounded and the least recently used entry leaves first.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from threading import Lock

import httpx


@dataclass(frozen=True, slots=True)
class _Entry:
    etag: str | None
    last_modified: str | None
    content: bytes
    content_type: str


class ConditionalCache:
    def __init__(self, max_bytes: int) -> None:
        self.max_bytes = max_bytes
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self._size = 0
        self._lock = Lock()

    def request_headers(self, url: str) -> tuple[dict[str, str], _Entry | None]:
        """Validators to send, with the entry that a 304 answer would stand for."""
        with self._lock:
            entry = self._entries.get(url)
            if entry is None:
                return {}, None
            self._entries.move_to_end(url)
        headers = {}
        if entry.etag:
            headers["If-None-Match"] = entry.etag
        if entry.last_modified:
            headers["If-Modified-Since"] = entry.last_modified
        return headers, entry

    @staticmethod
    def replay(entry: _Entry, not_modified: httpx.Response) -> httpx.Response:
        return httpx.Response(
            200, content=entry.content, headers={"Content-Type": entry.content_type},
            request=not_modified.request,
        )

    def store(self, url: str, response: httpx.Response) -> None:
        etag = response.headers.get("ETag")
        last_modified = response.headers.get("Last-Modified")
        content = response.content
        with self._lock:
            previous = self._entries.pop(url, None)
            if previous is not None:
                self._size -= len(previous.content)
            # Without a validator there is nothing to ask the server about next time.
            if not (etag or last_modified) or len(content) > self.max_bytes:
                return
            self._entries[url] = _Entry(
                etag, last_modified, content, response.headers.get("Content-Type", "application/json"),
            )
            self._size += len(content)
            while self._size > self.max_bytes:
                _, evicted = self._entries.popitem(last=False)
                self._size -= len(evicted.content)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._size = 0
