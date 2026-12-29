"""What the verifier needs from its caller, declared without importing the evidence producer."""

from collections.abc import Iterable
from typing import Any, Protocol

from chess_coach.contracts.evidence_graph import EvidenceArtifact, SearchBudgetEvidence
from chess_coach.contracts.oracles import SearchResult


class WitnessNode(Protocol):
    """One recorded artifact, read only as a claim to be replayed."""

    @property
    def artifact(self) -> Any: ...

    @property
    def dependency_fingerprint(self) -> str: ...


class EvidenceLedger(Protocol):
    """Where a caller keeps its evidence and receives the verifier's observations."""

    def add_artifact(
        self, artifact: EvidenceArtifact, *, dependency_fingerprint: str,
        required: Iterable[str] = (), alternatives: Iterable[Iterable[str]] = (),
    ) -> str: ...

    def reconstruct(self, node_id: str) -> tuple[WitnessNode, ...]: ...


def observed_allowance(search: SearchResult) -> SearchBudgetEvidence:
    """State what the verifier's own search was granted and used.

    Derived here rather than shared, so the ledger's check against its own
    derivation compares two independent readings of the search.
    """
    depth = None
    if search.status == "COMPLETE" and search.lines:
        depth = search.lines[0].depth
    return SearchBudgetEvidence(
        history_id=search.root_history_id,
        search_id=search.search_id,
        nodes_requested=search.node_budget,
        nodes_observed=search.nodes_searched,
        completed_depth=depth,
        multipv=search.multipv_requested,
    )
