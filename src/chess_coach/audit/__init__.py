"""26. Immutable audit logs, reproducibility manifests, SQLite WAL + blob store, and 8 isolated caches.

Implements Section 12 isolated cache namespaces with composite history-aware keys:
1. `rules`:            (canonical_fide_key, halfmove_clock, repetition_count, rule_config_hash, history_id)
2. `stockfish`:        (root_history_id, restricted_move, engine_sha256, nnue_name, threads,
                        hash_mb, multipv, node_budget, syzygy_hash)
3. `maia3`:            (prior_8_fens_hash, self_elo, oppo_elo, model_variant, checkpoint_sha256,
                        calibration_ver)
4. `syzygy`:           (canonical_fide_key, halfmove_clock, syzygy_manifest_sha256)
5. `symbolic`:         (position_id, history_flag, concept_registry_ver, detector_pkg_ver)
6. `certificates`:     (decision_id, candidate_pair, dependency_fingerprint)
7. `edu_plans`:        (certificate_id, player_profile_hash, edu_rule_ver)
8. `rendered_reports`: (plan_id, style_id, detail_level, renderer_ver)

Also provides:
- ContentAddressedBlobStore (SHA-256 verified serialized blobs on disk).
- AuditStore (SQLite WAL, foreign_keys=ON, busy_timeout=5000) storing AnalysisAuditLog records,
  refuted hypotheses from 15_falsification, cache index with cascade fingerprint invalidation,
  and job state metadata.
- Startup artifact checksum verification and global secret redaction integration.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import threading
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Generic, TypeVar

from chess_coach.api.redaction import install_redaction
from chess_coach.config import verify_local
from chess_coach.contracts.audit import AnalysisAuditLog
from chess_coach.contracts.chess_domain import (
    PositionHistory,
    RuleConfiguration,
    identity_digest,
)
from chess_coach.contracts.oracles import EngineConfiguration

T = TypeVar("T")

CACHE_NAMESPACES: tuple[str, ...] = (
    "rules",
    "stockfish",
    "maia3",
    "syzygy",
    "symbolic",
    "certificates",
    "edu_plans",
    "rendered_reports",
)

RulesCacheKey = tuple[tuple[str, str, int, str | None], int, int, str, str]
StockfishCacheKey = tuple[str, str | None, str, str, int, int, int, int, str]
SyzygyCacheKey = tuple[tuple[str, str, int, str | None], int, str]
Maia3CacheKey = tuple[str, int, int, str, str, str]
SymbolicCacheKey = tuple[str, bool, str, str]
CertificatesCacheKey = tuple[str, tuple[str, str], str]
EduPlansCacheKey = tuple[str, str, str]
RenderedReportsCacheKey = tuple[str, str, int, str]


def rule_config_hash(rule_config: RuleConfiguration) -> str:
    """Compute a stable SHA-256 digest of a RuleConfiguration."""
    return identity_digest(rule_config.model_dump(mode="json"))


def make_rules_cache_key(
    history: PositionHistory,
    rule_config: RuleConfiguration,
) -> RulesCacheKey:
    """Build the Section 12 mandatory composite key for the `rules` cache namespace."""
    return (
        history.current_position.canonical_fide_key,
        history.current_position.halfmove_clock,
        history.current_occurrence_count,
        rule_config_hash(rule_config),
        history.history_id,
    )


def make_stockfish_cache_key(
    history: PositionHistory,
    *,
    restricted_move: str | None,
    engine_config: EngineConfiguration,
    multipv: int,
    node_budget: int,
    syzygy_hash: str = "NONE",
) -> StockfishCacheKey:
    """Build the Section 12 mandatory composite key for the `stockfish` cache namespace."""
    return (
        history.history_id,
        restricted_move,
        engine_config.binary_sha256,
        engine_config.nnue_name,
        engine_config.threads,
        engine_config.hash_mb,
        multipv,
        node_budget,
        syzygy_hash,
    )


def make_syzygy_cache_key(
    history: PositionHistory,
    syzygy_manifest_sha256: str,
) -> SyzygyCacheKey:
    """Build the Section 12 mandatory composite key for the `syzygy` cache namespace."""
    return (
        history.current_position.canonical_fide_key,
        history.current_position.halfmove_clock,
        syzygy_manifest_sha256,
    )


def make_maia3_cache_key(
    history: PositionHistory,
    *,
    self_elo: int,
    oppo_elo: int,
    model_variant: str,
    checkpoint_sha256: str,
    calibration_ver: str = "raw",
) -> Maia3CacheKey:
    """Build the Section 12 mandatory composite key for the `maia3` cache namespace."""
    return (
        identity_digest(history.prior_8_fens),
        self_elo,
        oppo_elo,
        model_variant,
        checkpoint_sha256,
        calibration_ver,
    )


def make_symbolic_cache_key(
    position_id: str,
    *,
    history_flag: bool,
    concept_registry_ver: str,
    detector_pkg_ver: str,
) -> SymbolicCacheKey:
    """Build the Section 12 mandatory composite key for the `symbolic` cache namespace."""
    return (position_id, bool(history_flag), concept_registry_ver, detector_pkg_ver)


def make_certificates_cache_key(
    decision_id: str,
    candidate_pair: tuple[str, str],
    dependency_fingerprint: str,
) -> CertificatesCacheKey:
    """Build the Section 12 mandatory composite key for the `certificates` cache namespace."""
    return (decision_id, (candidate_pair[0], candidate_pair[1]), dependency_fingerprint)


def make_edu_plans_cache_key(
    certificate_id: str,
    player_profile_hash: str,
    edu_rule_ver: str,
) -> EduPlansCacheKey:
    """Build the Section 12 mandatory composite key for the `edu_plans` cache namespace."""
    return (certificate_id, player_profile_hash, edu_rule_ver)


def make_rendered_reports_cache_key(
    plan_id: str,
    style_id: str,
    detail_level: int,
    renderer_ver: str,
) -> RenderedReportsCacheKey:
    """Build the Section 12 mandatory composite key for the `rendered_reports` cache namespace."""
    return (plan_id, style_id, int(detail_level), renderer_ver)


class NamespacedLRUCache(Generic[T]):
    """Deterministic in-process LRU cache for an isolated cache namespace."""

    def __init__(self, namespace: str, max_entries: int = 4096) -> None:
        if max_entries <= 0:
            raise ValueError("max_entries must be positive")
        self.namespace = namespace
        self.max_entries = max_entries
        self._store: OrderedDict[str, T] = OrderedDict()
        self._fingerprints: dict[str, str | None] = {}
        self._lock = threading.RLock()
        self.hits = 0
        self.misses = 0

    def _digest(self, key: object) -> str:
        return identity_digest(self.namespace, key)

    def get(self, key: object) -> T | None:
        digest = self._digest(key)
        with self._lock:
            if digest not in self._store:
                self.misses += 1
                return None
            self._store.move_to_end(digest)
            self.hits += 1
            return self._store[digest]

    def put(self, key: object, value: T, *, dependency_fingerprint: str | None = None) -> str:
        digest = self._digest(key)
        with self._lock:
            self._store[digest] = value
            self._fingerprints[digest] = dependency_fingerprint
            self._store.move_to_end(digest)
            while len(self._store) > self.max_entries:
                evicted_key, _ = self._store.popitem(last=False)
                self._fingerprints.pop(evicted_key, None)
        return digest

    def invalidate_fingerprint(self, dependency_fingerprint: str) -> int:
        """Remove all entries stamped with a stale dependency_fingerprint."""
        with self._lock:
            stale = [k for k, fp in self._fingerprints.items() if fp == dependency_fingerprint]
            for k in stale:
                self._store.pop(k, None)
                self._fingerprints.pop(k, None)
            return len(stale)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()
            self._fingerprints.clear()

    def __len__(self) -> int:
        return len(self._store)


class RulesCache(NamespacedLRUCache[T]):
    """Isolated `rules` cache keyed by (canonical_fide_key, halfmove_clock, repetition_count, rule_config_hash, history_id)."""

    def __init__(self, max_entries: int = 4096) -> None:
        super().__init__(namespace="rules", max_entries=max_entries)

    def get_for_history(
        self,
        history: PositionHistory,
        rule_config: RuleConfiguration,
    ) -> T | None:
        return self.get(make_rules_cache_key(history, rule_config))

    def put_for_history(
        self,
        history: PositionHistory,
        rule_config: RuleConfiguration,
        value: T,
    ) -> str:
        return self.put(make_rules_cache_key(history, rule_config), value)


class StockfishCache(NamespacedLRUCache[T]):
    """Isolated `stockfish` cache keyed by root_history_id and full engine/budget tuple."""

    def __init__(self, max_entries: int = 4096) -> None:
        super().__init__(namespace="stockfish", max_entries=max_entries)


class SyzygyCache(NamespacedLRUCache[T]):
    """Isolated `syzygy` cache keyed by (canonical_fide_key, halfmove_clock, syzygy_manifest_sha256)."""

    def __init__(self, max_entries: int = 4096) -> None:
        super().__init__(namespace="syzygy", max_entries=max_entries)


class Maia3Cache(NamespacedLRUCache[T]):
    """Isolated `maia3` cache keyed by prior_8_fens_hash, Elos, variant, checksum, calibration."""

    def __init__(self, max_entries: int = 4096) -> None:
        super().__init__(namespace="maia3", max_entries=max_entries)


class SymbolicCache(NamespacedLRUCache[T]):
    """Isolated `symbolic` cache keyed by (position_id, history_flag, concept_registry_ver, detector_pkg_ver)."""

    def __init__(self, max_entries: int = 4096) -> None:
        super().__init__(namespace="symbolic", max_entries=max_entries)


class CertificatesCache(NamespacedLRUCache[T]):
    """Isolated `certificates` cache keyed by (decision_id, candidate_pair, dependency_fingerprint)."""

    def __init__(self, max_entries: int = 4096) -> None:
        super().__init__(namespace="certificates", max_entries=max_entries)


class EduPlansCache(NamespacedLRUCache[T]):
    """Isolated `edu_plans` cache keyed by (certificate_id, player_profile_hash, edu_rule_ver)."""

    def __init__(self, max_entries: int = 4096) -> None:
        super().__init__(namespace="edu_plans", max_entries=max_entries)


class RenderedReportsCache(NamespacedLRUCache[T]):
    """Isolated `rendered_reports` cache keyed by (plan_id, style_id, detail_level, renderer_ver)."""

    def __init__(self, max_entries: int = 4096) -> None:
        super().__init__(namespace="rendered_reports", max_entries=max_entries)


class IsolatedCacheRegistry:
    """Manages all 8 Section 12 isolated cache namespaces with cross-namespace invalidation."""

    def __init__(self, max_entries_per_namespace: int = 4096) -> None:
        self.rules: RulesCache[Any] = RulesCache(max_entries_per_namespace)
        self.stockfish: StockfishCache[Any] = StockfishCache(max_entries_per_namespace)
        self.maia3: Maia3Cache[Any] = Maia3Cache(max_entries_per_namespace)
        self.syzygy: SyzygyCache[Any] = SyzygyCache(max_entries_per_namespace)
        self.symbolic: SymbolicCache[Any] = SymbolicCache(max_entries_per_namespace)
        self.certificates: CertificatesCache[Any] = CertificatesCache(max_entries_per_namespace)
        self.edu_plans: EduPlansCache[Any] = EduPlansCache(max_entries_per_namespace)
        self.rendered_reports: RenderedReportsCache[Any] = RenderedReportsCache(
            max_entries_per_namespace
        )
        self._by_name: dict[str, NamespacedLRUCache[Any]] = {
            "rules": self.rules,
            "stockfish": self.stockfish,
            "maia3": self.maia3,
            "syzygy": self.syzygy,
            "symbolic": self.symbolic,
            "certificates": self.certificates,
            "edu_plans": self.edu_plans,
            "rendered_reports": self.rendered_reports,
        }

    def namespace(self, name: str) -> NamespacedLRUCache[Any]:
        if name not in self._by_name:
            raise KeyError(f"unknown cache namespace {name!r}; expected one of {CACHE_NAMESPACES}")
        return self._by_name[name]

    def invalidate_fingerprint(self, dependency_fingerprint: str) -> dict[str, int]:
        """Cascade-invalidate every entry matching dependency_fingerprint across all 8 namespaces."""
        return {
            name: cache.invalidate_fingerprint(dependency_fingerprint)
            for name, cache in self._by_name.items()
        }

    def clear_namespace(self, name: str) -> None:
        self.namespace(name).clear()

    def clear_all(self) -> None:
        for cache in self._by_name.values():
            cache.clear()


class ContentAddressedBlobStore:
    """Content-addressed filesystem blob store verifying SHA-256 integrity on every read."""

    def __init__(self, root_dir: Path) -> None:
        self.root_dir = Path(root_dir)
        self.root_dir.mkdir(parents=True, exist_ok=True)

    def _blob_path(self, sha256_hex: str) -> Path:
        if len(sha256_hex) != 64 or any(c not in "0123456789abcdef" for c in sha256_hex):
            raise ValueError(f"invalid SHA-256 digest: {sha256_hex!r}")
        return self.root_dir / sha256_hex[:2] / f"{sha256_hex}.blob"

    def put_bytes(self, payload: bytes) -> str:
        digest = hashlib.sha256(payload).hexdigest()
        dest = self._blob_path(digest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            tmp = dest.with_suffix(".tmp")
            tmp.write_bytes(payload)
            tmp.replace(dest)
        return digest

    def put_json(self, obj: Any) -> str:
        raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
            "utf-8"
        )
        return self.put_bytes(raw)

    def get_bytes(self, sha256_hex: str) -> bytes | None:
        dest = self._blob_path(sha256_hex)
        if not dest.is_file():
            return None
        data = dest.read_bytes()
        actual = hashlib.sha256(data).hexdigest()
        if actual != sha256_hex:
            raise ValueError(
                f"blob corruption detected for {sha256_hex}: actual SHA-256 is {actual}"
            )
        return data

    def get_json(self, sha256_hex: str) -> Any | None:
        data = self.get_bytes(sha256_hex)
        if data is None:
            return None
        return json.loads(data.decode("utf-8"))

    def discard(self, sha256_hex: str) -> None:
        self._blob_path(sha256_hex).unlink(missing_ok=True)

    def exists(self, sha256_hex: str) -> bool:
        return self._blob_path(sha256_hex).is_file()


class AuditStore:
    """SQLite WAL persistence for immutable audit logs, 8-namespace cache index, and refuted hypotheses."""

    def __init__(self, db_path: Path | None = None, blob_dir: Path | None = None) -> None:
        self.db_path = (
            Path(db_path)
            if db_path is not None
            else Path(
                os.environ.get("ENGINE_AUDIT_DB_PATH")
                or Path(tempfile.gettempdir()) / "chess_coach_engine" / "audit.db"
            )
        )
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.blob_store = ContentAddressedBlobStore(
            blob_dir if blob_dir is not None else self.db_path.parent / "blobs"
        )
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.execute("PRAGMA busy_timeout = 5000")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS audit_logs (
                    audit_id TEXT PRIMARY KEY,
                    timestamp_utc TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    dependency_fingerprint TEXT NOT NULL,
                    profile_name TEXT NOT NULL,
                    nodes_spent INTEGER NOT NULL,
                    llm_cost_usd REAL NOT NULL,
                    verification_failures INTEGER NOT NULL,
                    abstentions INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audit_search_budget (
                    audit_id TEXT PRIMARY KEY REFERENCES audit_logs(audit_id) ON DELETE CASCADE,
                    payload_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS cache_entries (
                    namespace TEXT NOT NULL,
                    key_digest TEXT NOT NULL,
                    dependency_fingerprint TEXT,
                    blob_sha256 TEXT NOT NULL,
                    created_utc TEXT NOT NULL,
                    PRIMARY KEY (namespace, key_digest)
                );

                CREATE INDEX IF NOT EXISTS idx_cache_dep_fp
                    ON cache_entries (dependency_fingerprint);

                CREATE TABLE IF NOT EXISTS refuted_hypotheses (
                    record_id TEXT PRIMARY KEY,
                    hypothesis_id TEXT NOT NULL,
                    comparison_id TEXT NOT NULL,
                    proposed_mechanism TEXT NOT NULL,
                    falsification_outcome TEXT NOT NULL,
                    counterexamples_json TEXT NOT NULL,
                    probes_json TEXT NOT NULL,
                    recorded_utc TEXT NOT NULL
                );
                """
            )
            self._conn.commit()

    def pragma_status(self) -> dict[str, Any]:
        with self._lock:
            journal = self._conn.execute("PRAGMA journal_mode").fetchone()[0]
            fk = self._conn.execute("PRAGMA foreign_keys").fetchone()[0]
            busy = self._conn.execute("PRAGMA busy_timeout").fetchone()[0]
        return {"journal_mode": str(journal).lower(), "foreign_keys": int(fk), "busy_timeout": int(busy)}

    def record_audit_log(
        self, log: AnalysisAuditLog, *, search_budget: Sequence[Mapping[str, object]] = (),
    ) -> None:
        payload = log.model_dump_json()
        budget_payload = json.dumps(search_budget) if search_budget else None
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO audit_logs (
                    audit_id, timestamp_utc, request_id, dependency_fingerprint,
                    profile_name, nodes_spent, llm_cost_usd, verification_failures,
                    abstentions, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    log.audit_id,
                    log.timestamp_utc.isoformat(),
                    log.request_id,
                    log.dependency_fingerprint,
                    log.profile_name,
                    log.nodes_spent,
                    log.llm_cost_usd,
                    log.verification_failures,
                    log.abstentions,
                    payload,
                ),
            )
            if budget_payload is not None:
                self._conn.execute(
                    "INSERT INTO audit_search_budget (audit_id, payload_json) VALUES (?, ?)",
                    (log.audit_id, budget_payload),
                )

    def get_search_budget(self, audit_id: str) -> tuple[dict[str, object], ...]:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload_json FROM audit_search_budget WHERE audit_id = ?", (audit_id,),
            ).fetchone()
        return tuple(json.loads(row["payload_json"])) if row is not None else ()

    def get_audit_log(self, audit_id: str) -> AnalysisAuditLog | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload_json FROM audit_logs WHERE audit_id = ?", (audit_id,)
            ).fetchone()
        if row is None:
            return None
        return AnalysisAuditLog.model_validate_json(row["payload_json"])

    def list_audit_logs(self, limit: int = 100) -> list[AnalysisAuditLog]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload_json FROM audit_logs ORDER BY timestamp_utc DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [AnalysisAuditLog.model_validate_json(r["payload_json"]) for r in rows]

    def cache_put(
        self,
        namespace: str,
        key: object,
        value: Any,
        *,
        dependency_fingerprint: str | None = None,
        max_entries: int | None = None,
    ) -> str:
        if namespace not in CACHE_NAMESPACES:
            raise KeyError(f"unknown cache namespace: {namespace!r}")
        key_digest = identity_digest(namespace, key)
        blob_sha = self.blob_store.put_json(value)
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO cache_entries (
                    namespace, key_digest, dependency_fingerprint, blob_sha256, created_utc
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (namespace, key_digest, dependency_fingerprint, blob_sha, now),
            )
            evicted = self._evict(namespace, max_entries) if max_entries is not None else ()
            self._conn.commit()
        for digest in evicted:
            self.blob_store.discard(digest)
        return key_digest

    def _evict(self, namespace: str, max_entries: int) -> tuple[str, ...]:
        """Drop the least recently used rows and return blobs no remaining row refers to."""
        rows = self._conn.execute(
            """
            SELECT key_digest, blob_sha256 FROM cache_entries WHERE namespace = ?
            ORDER BY created_utc DESC, rowid DESC LIMIT -1 OFFSET ?
            """,
            (namespace, max_entries),
        ).fetchall()
        self._conn.executemany(
            "DELETE FROM cache_entries WHERE namespace = ? AND key_digest = ?",
            [(namespace, row["key_digest"]) for row in rows],
        )
        return tuple(
            digest for digest in {row["blob_sha256"] for row in rows}
            if self._conn.execute(
                "SELECT 1 FROM cache_entries WHERE blob_sha256 = ? LIMIT 1", (digest,),
            ).fetchone() is None
        )

    def cache_get(self, namespace: str, key: object) -> Any | None:
        if namespace not in CACHE_NAMESPACES:
            raise KeyError(f"unknown cache namespace: {namespace!r}")
        key_digest = identity_digest(namespace, key)
        with self._lock:
            row = self._conn.execute(
                "SELECT blob_sha256 FROM cache_entries WHERE namespace = ? AND key_digest = ?",
                (namespace, key_digest),
            ).fetchone()
            if row is not None:
                # Reading refreshes the entry's age, which is what eviction orders by.
                self._conn.execute(
                    "UPDATE cache_entries SET created_utc = ? WHERE namespace = ? AND key_digest = ?",
                    (datetime.now(timezone.utc).isoformat(), namespace, key_digest),
                )
                self._conn.commit()
        if row is None:
            return None
        return self.blob_store.get_json(row["blob_sha256"])

    def invalidate_by_fingerprint(self, dependency_fingerprint: str) -> int:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM cache_entries WHERE dependency_fingerprint = ?",
                (dependency_fingerprint,),
            )
            self._conn.commit()
            return int(cur.rowcount)

    def invalidate_namespace(self, namespace: str) -> int:
        if namespace not in CACHE_NAMESPACES:
            raise KeyError(f"unknown cache namespace: {namespace!r}")
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM cache_entries WHERE namespace = ?", (namespace,)
            )
            self._conn.commit()
            return int(cur.rowcount)

    def record_refuted_hypothesis(
        self,
        *,
        hypothesis_id: str,
        comparison_id: str,
        proposed_mechanism: str,
        falsification_outcome: str,
        counterexamples: tuple[str, ...],
        probes: list[dict[str, Any]],
    ) -> str:
        now = datetime.now(timezone.utc).isoformat()
        record_id = identity_digest(
            "refuted_hypothesis", hypothesis_id, falsification_outcome, counterexamples
        )
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO refuted_hypotheses (
                    record_id, hypothesis_id, comparison_id, proposed_mechanism,
                    falsification_outcome, counterexamples_json, probes_json, recorded_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record_id,
                    hypothesis_id,
                    comparison_id,
                    proposed_mechanism,
                    falsification_outcome,
                    json.dumps(list(counterexamples)),
                    json.dumps(probes),
                    now,
                ),
            )
            self._conn.commit()
        return record_id

    def list_refuted_hypotheses(
        self,
        *,
        comparison_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with self._lock:
            if comparison_id is not None:
                rows = self._conn.execute(
                    """
                    SELECT record_id, hypothesis_id, comparison_id, proposed_mechanism,
                           falsification_outcome, counterexamples_json, probes_json, recorded_utc
                    FROM refuted_hypotheses
                    WHERE comparison_id = ?
                    ORDER BY recorded_utc DESC
                    LIMIT ?
                    """,
                    (comparison_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT record_id, hypothesis_id, comparison_id, proposed_mechanism,
                           falsification_outcome, counterexamples_json, probes_json, recorded_utc
                    FROM refuted_hypotheses
                    ORDER BY recorded_utc DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        return [
            {
                "record_id": r["record_id"],
                "hypothesis_id": r["hypothesis_id"],
                "comparison_id": r["comparison_id"],
                "proposed_mechanism": r["proposed_mechanism"],
                "falsification_outcome": r["falsification_outcome"],
                "counterexamples": json.loads(r["counterexamples_json"]),
                "probes": json.loads(r["probes_json"]),
                "recorded_utc": r["recorded_utc"],
            }
            for r in rows
        ]

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def verify_startup_integrity(artifact_dir: Path | None = None) -> dict[str, str]:
    """Install global secret redaction and verify local artifact SHA-256 digests against lock.json."""
    install_redaction()
    return verify_local(artifact_dir)


__all__ = [
    "AuditStore",
    "CACHE_NAMESPACES",
    "CertificatesCache",
    "CertificatesCacheKey",
    "ContentAddressedBlobStore",
    "EduPlansCache",
    "EduPlansCacheKey",
    "IsolatedCacheRegistry",
    "Maia3Cache",
    "Maia3CacheKey",
    "NamespacedLRUCache",
    "RenderedReportsCache",
    "RenderedReportsCacheKey",
    "RulesCache",
    "RulesCacheKey",
    "StockfishCache",
    "StockfishCacheKey",
    "SymbolicCache",
    "SymbolicCacheKey",
    "SyzygyCache",
    "SyzygyCacheKey",
    "make_certificates_cache_key",
    "make_edu_plans_cache_key",
    "make_maia3_cache_key",
    "make_rendered_reports_cache_key",
    "make_rules_cache_key",
    "make_stockfish_cache_key",
    "make_symbolic_cache_key",
    "make_syzygy_cache_key",
    "rule_config_hash",
    "verify_startup_integrity",
]
