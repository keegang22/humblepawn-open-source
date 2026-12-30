"""One request's view of the shared Stockfish pool: capped, cancellable and cached."""

from __future__ import annotations

import threading
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from typing import Literal

from chess_coach.audit import make_stockfish_cache_key
from chess_coach.audit.results import ResultCache, cache_key
from chess_coach.contracts.chess_domain import PositionHistory
from chess_coach.contracts.epistemic import Side
from chess_coach.contracts.oracles import EngineConfiguration, SearchResult

from . import SearchCancelled, StockfishPool


class CachedSearchPool:
    """Reuse completed searches without weakening repeated confirmation.

    Only searches that start from a cleared hash are reproducible, so only those are
    cached. The phase is part of the key: a confirmation round is never answered by the
    round it is meant to confirm. A reused result keeps its recorded node count, so
    budgets and verdicts do not depend on what happens to be cached.

    `slot` caps concurrent engine use and is taken only for a search that really runs.
    Setting `cancel` raises SearchCancelled from the current or next search.
    `hash_mb` is this request's hash size. Leave it out to use the pool's own size.
    """

    def __init__(
        self, pool: StockfishPool, cache: ResultCache | None = None, *,
        slot: Callable[[], AbstractContextManager[None]] = nullcontext,
        cancel: threading.Event | None = None,
        hash_mb: int | None = None,
    ) -> None:
        self._pool = pool
        self._cache = cache
        self._slot = slot
        self._cancel = cancel
        self._hash_mb = hash_mb
        self.reused_nodes = 0
        self.searched_nodes = 0

    @property
    def engine_config(self) -> EngineConfiguration:
        config = self._pool.engine_config
        return config if self._hash_mb is None else config.model_copy(update={"hash_mb": self._hash_mb})

    @property
    def binary_sha256(self) -> str:
        return self._pool.engine_config.binary_sha256

    @property
    def ready(self) -> bool:
        return self._pool.ready

    def search_sync(
        self,
        history: PositionHistory,
        *,
        node_budget: int,
        multipv: int = 1,
        restricted_root_move: str | None = None,
        clear_hash: bool = False,
        phase: Literal[1, 2, 3, 4, 5] = 1,
        root_side: Side | None = None,
    ) -> SearchResult:
        if self._cancel is not None and self._cancel.is_set():
            raise SearchCancelled("cancelled between searches")

        def search() -> SearchResult:
            options = {} if self._cancel is None else {"cancel": self._cancel}
            if self._hash_mb is not None:
                options["hash_mb"] = self._hash_mb
            with self._slot():
                result = self._pool.search_sync(
                    history, node_budget=node_budget, multipv=multipv, restricted_root_move=restricted_root_move,
                    clear_hash=clear_hash, phase=phase, root_side=root_side, **options,
                )
            self.searched_nodes += result.nodes_searched
            return result

        config = self.engine_config
        # A mounted tablebase directory carries no digest that could key its answers.
        if self._cache is None or (not clear_hash and phase not in (3, 5)) or config.syzygy_path is not None:
            return search()
        key = cache_key(
            make_stockfish_cache_key(
                history, restricted_move=restricted_root_move, engine_config=config,
                multipv=multipv, node_budget=node_budget,
            ),
            phase=phase, root_side=root_side or history.current_position.turn,
            engine=config.model_dump(mode="json"),
        )
        found = self._cache.get("stockfish", key, SearchResult)
        if found is not None and (
            found.root_history_id == history.history_id
            and found.root_position_id == history.current_position.position_id
            and found.engine_config == config and found.phase == phase and found.status == "COMPLETE"
        ):
            self.reused_nodes += found.nodes_searched
            return found
        result = search()
        if result.status == "COMPLETE" and result.lines:
            self._cache.put("stockfish", key, result, SearchResult)
        return result


__all__ = ["CachedSearchPool"]
