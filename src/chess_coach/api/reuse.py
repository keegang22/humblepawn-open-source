"""Cached forms of the deterministic steps behind the analytical routes.

Each helper computes normally when the application has no cache. Nothing here skips
verification: proofs, certificates and rendered reports are re-checked on every request.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

import chess

from ..audit import (
    make_certificates_cache_key, make_rules_cache_key, make_symbolic_cache_key,
)
from ..audit.results import ResultCache
from ..contracts.chess_domain import DecisionAction, PositionHistory, RuleConfiguration, identity_digest
from ..contracts.epistemic import ProofVerdict, Side
from ..contracts.reasoning import PositionalFeature, ProofCertificate
from ..positional import extract_positional_features
from ..proof import prove_forced_mate
from ..state import board_from_history, enumerate_decision_actions
from ..tactics import TacticalBoardFact, detect_checking_moves, detect_double_attacks, find_mate_in_one_moves

DETECTOR_VERSIONS = {"tactics": "1.0.0", "positional": "1.0.0"}
SymbolicFacts = tuple[
    tuple[PositionalFeature, ...], tuple[str, ...], tuple[TacticalBoardFact, ...], tuple[TacticalBoardFact, ...],
]
T = TypeVar("T")


def reuse(
    cache: ResultCache | None, namespace: str, key: tuple[Any, ...], kind: Any, compute: Callable[[], T],
    *, keep: Callable[[T], bool] = lambda value: value is not None, dependency_fingerprint: str | None = None,
) -> T:
    """Return the cached value for key, or compute it and keep it when it qualifies."""
    if cache is None:
        return compute()
    found = cache.get(namespace, key, kind)
    if found is not None:
        return found
    value = compute()
    if keep(value):
        cache.put(namespace, key, value, kind, dependency_fingerprint=dependency_fingerprint)
    return value


def legal_actions(
    cache: ResultCache | None, history: PositionHistory, rule_config: RuleConfiguration,
) -> tuple[DecisionAction, ...]:
    return reuse(
        cache, "rules", make_rules_cache_key(history, rule_config), tuple[DecisionAction, ...],
        lambda: enumerate_decision_actions(history, rule_config=rule_config),
    )


def symbolic_facts(cache: ResultCache | None, history: PositionHistory, registry_version: str) -> SymbolicFacts:
    """Position-only features and tactics, so transpositions share one entry."""
    def compute() -> SymbolicFacts:
        board: chess.Board = board_from_history(history)
        return (
            extract_positional_features(history), find_mate_in_one_moves(board),
            detect_checking_moves(board), detect_double_attacks(board, board.turn),
        )

    key = make_symbolic_cache_key(
        history.current_position.position_id, history_flag=False, concept_registry_ver=registry_version,
        detector_pkg_ver=identity_digest(sorted(DETECTOR_VERSIONS.items())),
    )
    return reuse(cache, "symbolic", key, SymbolicFacts, compute)


def forced_mate_proof(
    cache: ResultCache | None, history: PositionHistory, *, proving_side: Side | None, horizon_plies: int,
    rule_config: RuleConfiguration, max_nodes: int, prove_minimality: bool,
) -> tuple[ProofCertificate, bool]:
    """Return the proof and whether this request searched for it. Callers must still check it independently."""
    ran = False

    def prove() -> ProofCertificate:
        nonlocal ran
        ran = True
        return prove_forced_mate(
            history, proving_side=proving_side, horizon_plies=horizon_plies, rule_config=rule_config,
            max_nodes=max_nodes, prove_minimality=prove_minimality,
        )

    side = proving_side or history.current_position.turn
    fingerprint = identity_digest(
        "forced_mate", history.history_id, side, horizon_plies, rule_config.model_dump(mode="json"),
        max_nodes, prove_minimality,
    )
    proof = reuse(
        cache, "certificates",
        make_certificates_cache_key(history.history_id, (side, f"forced_mate:{horizon_plies}"), fingerprint),
        ProofCertificate,
        prove,
        keep=lambda proof: proof.verdict != ProofVerdict.UNKNOWN and not proof.budget_exhausted,
        dependency_fingerprint=fingerprint,
    )
    return proof, ran
