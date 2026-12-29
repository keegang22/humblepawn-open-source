"""Write one immutable audit row per analytical request (Section 12, REQ-031).

Paid selector usage and clause audits stay on the separate publication row, so the
rows of one request can be added together without counting anything twice.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

import chess

from ..contracts.audit import AnalysisAuditLog
from ..contracts.oracles import EngineConfiguration, HumanPolicy


def engine_versions(
    stockfish: EngineConfiguration | None = None, policy: HumanPolicy | None = None,
) -> dict[str, str]:
    """Name every engine the request could have used, and say so when one was not used."""
    return {
        "rules": f"python-chess {chess.__version__}",
        "stockfish": stockfish.engine_version if stockfish is not None else "UNAVAILABLE",
        "maia3": policy.model_variant if policy is not None and policy.status == "AVAILABLE" else "UNAVAILABLE",
    }


def artifact_digests(
    stockfish: EngineConfiguration | None = None, policy: HumanPolicy | None = None,
) -> dict[str, str]:
    digests = {}
    if stockfish is not None:
        digests["stockfish"] = stockfish.binary_sha256
    if policy is not None and policy.status == "AVAILABLE":
        digests["maia3"] = policy.checkpoint_sha256
    return digests


def record_request(
    app_state: Any, *, request_id: str | None, fingerprint: str, profile_name: str, started: float,
    versions: Mapping[str, str], digests: Mapping[str, str], nodes_spent: int = 0, maia_batches: int = 0,
    verification_failures: int = 0, abstentions: int = 0, degradations: Sequence[str] = (),
    search_budget: Sequence[Mapping[str, object]] = (),
) -> None:
    """Record what one request computed. `started` is its perf_counter reading."""
    store = getattr(app_state, "audit_store", None)
    if store is None:
        return
    store.record_audit_log(AnalysisAuditLog(
        audit_id=uuid4().hex, timestamp_utc=datetime.now(timezone.utc), request_id=request_id or uuid4().hex,
        dependency_fingerprint=fingerprint, engine_versions=dict(versions), artifact_digests=dict(digests),
        profile_name=profile_name, nodes_spent=nodes_spent, maia_batches=maia_batches,
        llm_tokens_in=0, llm_tokens_cached=0, llm_tokens_out=0, llm_tokens_reasoning=0, llm_cost_usd=0.0,
        latency_ms=(time.perf_counter() - started) * 1000.0, verification_failures=verification_failures,
        abstentions=abstentions, degradations=tuple(degradations),
    ), search_budget=search_budget)
