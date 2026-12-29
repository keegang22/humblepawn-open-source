"""Evidence lineage and cache invalidation."""

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from threading import RLock

from chess_coach.audit import AuditStore, IsolatedCacheRegistry

from .topology import CircularJustificationError


def support_groups(
    required: Iterable[str], alternatives: Iterable[Iterable[str]],
) -> tuple[tuple[str, ...], ...]:
    groups = {tuple(sorted(set(group))) for group in alternatives}
    if () in groups:
        raise ValueError("empty alternative support group")
    groups.update((parent,) for parent in required)
    return tuple(sorted(groups))


@dataclass
class _Artifact:
    kind: str
    fingerprint: str
    groups: tuple[tuple[str, ...], ...]
    children: set[str] = field(default_factory=set)
    valid: bool = True


class CascadeInvalidationTracker:
    """Every support group must retain at least one live parent."""

    def __init__(
        self, *, cache_registry: IsolatedCacheRegistry | None = None,
        audit_store: AuditStore | None = None,
    ) -> None:
        self._nodes: dict[str, _Artifact] = {}
        self._retired_fingerprints: set[str] = set()
        self._cache_registry = cache_registry
        self._audit_store = audit_store
        self._lock = RLock()

    def register(
        self, artifact_id: str, *, kind: str, dependency_fingerprint: str,
        parent_ids: Iterable[str] = (), alternative_supports: Iterable[Iterable[str]] = (),
    ) -> None:
        groups = support_groups(parent_ids, alternative_supports)
        parents = {parent for group in groups for parent in group}
        with self._lock:
            if dependency_fingerprint in self._retired_fingerprints:
                raise ValueError(f"retired dependency fingerprint {dependency_fingerprint!r}")
            existing = self._nodes.get(artifact_id)
            if artifact_id in parents:
                raise CircularJustificationError(f"artifact {artifact_id!r} depends on itself")
            if existing is not None:
                if not existing.valid:
                    raise ValueError(f"invalidated artifact {artifact_id!r} cannot be registered again")
                if (existing.kind, existing.fingerprint, existing.groups) != (
                    kind, dependency_fingerprint, groups,
                ):
                    pending = list(parents)
                    visited: set[str] = set()
                    while pending:
                        parent = pending.pop()
                        if parent == artifact_id:
                            raise CircularJustificationError(f"artifact {artifact_id!r} depends on a descendant")
                        if parent in self._nodes and parent not in visited:
                            visited.add(parent)
                            pending.extend(p for group in self._nodes[parent].groups for p in group)
                    raise ValueError(f"artifact {artifact_id!r} already has immutable lineage")
                return
            missing = parents - self._nodes.keys()
            if missing:
                raise KeyError(f"missing support: {sorted(missing)}")
            if any(not any(self._nodes[parent].valid for parent in group) for group in groups):
                raise ValueError(f"artifact {artifact_id!r} has an invalidated support group")
            self._nodes[artifact_id] = _Artifact(kind, dependency_fingerprint, groups)
            for parent in parents:
                self._nodes[parent].children.add(artifact_id)

    def is_valid(self, artifact_id: str) -> bool:
        with self._lock:
            return artifact_id in self._nodes and self._nodes[artifact_id].valid

    def _invalidate(self, roots: Iterable[str], fingerprints: set[str]) -> frozenset[str]:
        queue = deque(sorted(roots))
        invalidated: set[str] = set()
        while queue:
            artifact_id = queue.popleft()
            current = self._nodes.get(artifact_id)
            if current is None or not current.valid:
                continue
            current.valid = False
            invalidated.add(artifact_id)
            fingerprints.add(current.fingerprint)
            for child_id in sorted(current.children):
                child = self._nodes[child_id]
                if child.valid and any(
                    not any(self._nodes[parent].valid for parent in group)
                    for group in child.groups
                ):
                    queue.append(child_id)
        for fingerprint in sorted(fingerprints):
            if self._cache_registry is not None:
                self._cache_registry.invalidate_fingerprint(fingerprint)
            if self._audit_store is not None:
                self._audit_store.invalidate_by_fingerprint(fingerprint)
        return frozenset(invalidated)

    def invalidate_artifact(self, root_artifact_id: str) -> frozenset[str]:
        with self._lock:
            return self._invalidate((root_artifact_id,), set())

    def invalidate_on_fingerprint_change(
        self, old_fingerprint: str, new_fingerprint: str,
    ) -> frozenset[str]:
        if old_fingerprint == new_fingerprint:
            return frozenset()
        return self.retire_fingerprint(old_fingerprint)

    def retire_fingerprint(self, fingerprint: str) -> frozenset[str]:
        with self._lock:
            self._retired_fingerprints.add(fingerprint)
            roots = (aid for aid, node in self._nodes.items() if node.fingerprint == fingerprint)
            return self._invalidate(roots, {fingerprint})

    def retired_fingerprints(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._retired_fingerprints))
