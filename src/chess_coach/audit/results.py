"""Production access to the eight isolated caches, with disk persistence for sealed evidence.

Every namespace is memory-resident and LRU-bounded. Completed searches and sealed
certificates are also written to the content-addressed blob store, so they survive a
restart. A damaged, unreadable or unwritable entry is only ever a miss: caching may
change how long an answer takes, never what it says.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from chess_coach.config import ROOT
from chess_coach.contracts.chess_domain import identity_digest

from . import AuditStore, IsolatedCacheRegistry

_LOG = logging.getLogger(__name__)
_PACKAGE = Path(__file__).resolve().parents[1]
PERSISTED_NAMESPACES = frozenset({"stockfish", "certificates"})
MAX_PERSISTED_ENTRIES = 4096


@lru_cache(maxsize=1)
def code_revision() -> str:
    """Digest this package and its settings, so persisted results never outlive either."""
    digest = hashlib.sha256()
    for path in (*sorted(_PACKAGE.rglob("*.py")), *sorted((ROOT / "configs").glob("*.yaml"))):
        digest.update(path.name.encode())
        digest.update(b"\0" + path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return digest.hexdigest()


class ResultCache:
    """Detached reads and writes over one application's cache registry."""

    def __init__(
        self, registry: IsolatedCacheRegistry, store: AuditStore | None = None,
        *, max_persisted_entries: int = MAX_PERSISTED_ENTRIES,
    ) -> None:
        self.registry = registry
        self._store = store
        self._max_persisted = max_persisted_entries

    def get(self, namespace: str, key: tuple[Any, ...], kind: Any) -> Any | None:
        """Return a private copy of the cached value, or None."""
        value = self.registry.namespace(namespace).get(key)
        if value is not None:
            return deepcopy(value)
        if self._store is None or namespace not in PERSISTED_NAMESPACES:
            return None
        try:
            stored = self._store.cache_get(namespace, (code_revision(), key))
            if stored is None:
                return None
            value = TypeAdapter(kind).validate_json(stored["value"])
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as exc:
            _LOG.warning("Ignored an unreadable %s cache entry (%s)", namespace, type(exc).__name__)
            return None
        self.registry.namespace(namespace).put(
            key, deepcopy(value), dependency_fingerprint=stored.get("dependency_fingerprint"),
        )
        return value

    def put(
        self, namespace: str, key: tuple[Any, ...], value: Any, kind: Any,
        *, dependency_fingerprint: str | None = None,
    ) -> None:
        self.registry.namespace(namespace).put(
            key, deepcopy(value), dependency_fingerprint=dependency_fingerprint,
        )
        if self._store is None or namespace not in PERSISTED_NAMESPACES:
            return
        adapter = TypeAdapter(kind)
        payload = adapter.dump_json(value).decode("utf-8")
        # JSON cannot carry every Python value. Persist only what reads back identically.
        if adapter.validate_json(payload) != value:
            return
        try:
            self._store.cache_put(
                namespace, (code_revision(), key),
                {"value": payload, "dependency_fingerprint": dependency_fingerprint},
                dependency_fingerprint=dependency_fingerprint, max_entries=self._max_persisted,
            )
        except (OSError, sqlite3.Error) as exc:
            _LOG.warning("Could not persist a %s cache entry (%s)", namespace, type(exc).__name__)


def cache_key(components: tuple[Any, ...], **qualifiers: Any) -> tuple[Any, ...]:
    """Extend a Section 12 composite key with whatever else the cached value depends on."""
    return (*components, identity_digest(sorted(qualifiers.items()))) if qualifiers else components


__all__ = ["MAX_PERSISTED_ENTRIES", "PERSISTED_NAMESPACES", "ResultCache", "cache_key", "code_revision"]
