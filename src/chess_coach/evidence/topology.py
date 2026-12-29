"""Directed fact and relationship topology for existing callers."""

from collections import deque
from heapq import heapify, heappop, heappush

from chess_coach.contracts.communication import EvidenceFact, EvidenceRelationship


class CircularJustificationError(ValueError):
    """Raised when adding an edge to an EvidenceGraph would create a cycle."""

    def __init__(self, detail: str, code: str = "CIRCULAR_JUSTIFICATION") -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


class FactTopology:
    """Acyclic directed evidence graph enforcing DAG invariants (REQ-021)."""

    def __init__(self) -> None:
        self._facts: dict[str, EvidenceFact] = {}
        self._relations: dict[str, EvidenceRelationship] = {}
        self._outgoing: dict[str, list[str]] = {}
        self._incoming: dict[str, list[str]] = {}
        self._removed_facts: set[str] = set()
        self._removed_relationships: set[str] = set()

    @property
    def facts(self) -> dict[str, EvidenceFact]:
        return dict(self._facts)

    @property
    def relationships(self) -> dict[str, EvidenceRelationship]:
        return dict(self._relations)

    def add_fact(self, fact: EvidenceFact) -> None:
        if fact.fact_id in self._removed_facts:
            raise ValueError(f"invalidated fact {fact.fact_id!r} cannot be reused")
        if fact.fact_id in self._facts and self._facts[fact.fact_id] != fact:
            raise ValueError(f"fact ID {fact.fact_id!r} already refers to different evidence")
        self._facts[fact.fact_id] = fact
        self._outgoing.setdefault(fact.fact_id, [])
        self._incoming.setdefault(fact.fact_id, [])

    def _can_reach(self, start_id: str, target_id: str) -> bool:
        if start_id == target_id:
            return True
        visited: set[str] = {start_id}
        queue: deque[str] = deque([start_id])
        while queue:
            cur = queue.popleft()
            for rel_id in self._outgoing.get(cur, ()):
                nxt = self._relations[rel_id].to_fact_id
                if nxt == target_id:
                    return True
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)
        return False

    def add_relationship(self, rel: EvidenceRelationship) -> None:
        """Insert a directed EvidenceRelationship after verifying both endpoints and acyclicity."""
        if rel.relation_id in self._removed_relationships:
            raise ValueError(f"invalidated relationship {rel.relation_id!r} cannot be reused")
        if rel.relation_id in self._relations:
            if self._relations[rel.relation_id] != rel:
                raise ValueError(f"relationship ID {rel.relation_id!r} already refers to different evidence")
            return
        if rel.from_fact_id not in self._facts:
            raise KeyError(f"missing source fact_id in EvidenceGraph: {rel.from_fact_id!r}")
        if rel.to_fact_id not in self._facts:
            raise KeyError(f"missing target fact_id in EvidenceGraph: {rel.to_fact_id!r}")
        if rel.from_fact_id == rel.to_fact_id:
            raise CircularJustificationError(
                f"self-loop on fact {rel.from_fact_id!r} via relation {rel.relation_id!r}"
            )
        # Adding edge from_fact_id -> to_fact_id creates a cycle iff to_fact_id can already reach from_fact_id
        if self._can_reach(rel.to_fact_id, rel.from_fact_id):
            raise CircularJustificationError(
                f"edge {rel.from_fact_id!r} -> {rel.to_fact_id!r} creates a cycle"
            )
        self._relations[rel.relation_id] = rel
        self._outgoing.setdefault(rel.from_fact_id, []).append(rel.relation_id)
        self._incoming.setdefault(rel.to_fact_id, []).append(rel.relation_id)

    def topological_order(self) -> tuple[str, ...]:
        """Return a deterministic topological ordering of all fact IDs in the DAG."""
        in_degree: dict[str, int] = {
            fid: len(self._incoming.get(fid, ())) for fid in self._facts
        }
        ready = [fid for fid, deg in in_degree.items() if deg == 0]
        heapify(ready)
        ordered: list[str] = []
        while ready:
            cur = heappop(ready)
            ordered.append(cur)
            for rel_id in self._outgoing.get(cur, ()):
                nxt = self._relations[rel_id].to_fact_id
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    heappush(ready, nxt)
        if len(ordered) != len(self._facts):
            raise CircularJustificationError("cycle detected during topological sort")
        return tuple(ordered)

    def downstream_fact_ids(self, root_fact_id: str) -> frozenset[str]:
        """Return all fact IDs reachable downstream from root_fact_id (inclusive)."""
        if root_fact_id not in self._facts:
            return frozenset()
        visited: set[str] = {root_fact_id}
        queue: deque[str] = deque([root_fact_id])
        while queue:
            cur = queue.popleft()
            for rel_id in self._outgoing.get(cur, ()):
                nxt = self._relations[rel_id].to_fact_id
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)
        return frozenset(visited)

    def remove_fact_cascade(self, root_fact_id: str) -> tuple[frozenset[str], frozenset[str]]:
        """Remove a fact and all downstream dependent facts/relationships from the graph."""
        to_remove_facts = self.downstream_fact_ids(root_fact_id)
        removed_rels: set[str] = set()
        for rel_id, rel in list(self._relations.items()):
            if rel.from_fact_id in to_remove_facts or rel.to_fact_id in to_remove_facts:
                removed_rels.add(rel_id)
                self._relations.pop(rel_id, None)
        for fid in to_remove_facts:
            self._facts.pop(fid, None)
            self._outgoing.pop(fid, None)
            self._incoming.pop(fid, None)
        for fid in self._facts:
            self._outgoing[fid] = [r for r in self._outgoing.get(fid, ()) if r not in removed_rels]
            self._incoming[fid] = [r for r in self._incoming.get(fid, ()) if r not in removed_rels]
        self._removed_facts.update(to_remove_facts)
        self._removed_relationships.update(removed_rels)
        return to_remove_facts, frozenset(removed_rels)
