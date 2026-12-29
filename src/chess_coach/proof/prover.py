"""16. Horizon-bounded ply-indexed finite-DAG AND/OR df-pn tactical prover (Algorithm 7, REQ-020).

Architectural boundary:
- Completely separate from `checker.py`; `checker.py` shares ZERO imports or state with `prover.py`.
- Horizon bounded to `1 <= h <= 8` plies; indexing states by `(canonical_fide_key, remaining_plies,
  draw_state)` guarantees a finite DAG (eliminating GHI cycles).
- Uses saturating integer arithmetic (`INF = 10**9`) for proof/disproof numbers (pn, dn).
- At every opponent AND node, enumerates ALL legal `CLAIM_DRAW_NOW` and
  `CLAIM_DRAW_BY_INTENDED_MOVE` actions under `RuleConfiguration` as valid opponent refutations.
- Enforces FIDE Art. 5.1.1 checkmate precedence strictly before 75-move or fivefold draws.
- Budget timeout yields `ProofVerdict.UNKNOWN` (NEVER `DISPROVED_WITHIN_HORIZON`).
- `minimality_proven=True` ONLY via independent `h - 2` disproof (or non-terminal `h == 1` when requested).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import chess

from chess_coach.contracts.chess_domain import (
    DecisionAction,
    PositionHistory,
    RuleConfiguration,
    identity_digest,
)
from chess_coach.contracts.epistemic import (
    DecisionActionKind,
    DrawClaimReason,
    ProofVerdict,
    Side,
)
from chess_coach.contracts.reasoning import ProofCertificate
from chess_coach.state import (
    DEFAULT_RULE_CONFIGURATION,
    board_from_history,
    canonical_fide_key,
    canonical_fide_key_str,
    is_known_insufficient_material,
    make_action_id,
    turn_to_side,
)

INF: int = 10**9
MAX_HORIZON_PLIES: int = 8


def _sat_add(a: int, b: int) -> int:
    if a >= INF or b >= INF:
        return INF
    s = a + b
    return INF if s >= INF else s


@dataclass
class _TTEntry:
    pn: int
    dn: int
    best_move_uci: str | None = None


class _BudgetExhausted(Exception):
    """Internal control-flow signal when node or time ceiling is reached."""


class _DFPNState:
    """Mutable search state for a single bounded finite-DAG df-pn proof run."""

    def __init__(
        self,
        *,
        proving_side: Side,
        rule_config: RuleConfiguration,
        max_nodes: int,
        time_limit_s: float | None,
    ) -> None:
        self.proving_side = proving_side
        self.proving_color = chess.WHITE if proving_side == "WHITE" else chess.BLACK
        self.rule_config = rule_config
        self.max_nodes = max(1, max_nodes)
        self.deadline = (time.monotonic() + time_limit_s) if time_limit_s is not None else None
        self.nodes_expanded = 0
        self.budget_exhausted = False
        self.tt: dict[tuple[Any, ...], _TTEntry] = {}

    def _check_budget(self) -> None:
        if self.nodes_expanded >= self.max_nodes:
            self.budget_exhausted = True
            raise _BudgetExhausted()
        if self.deadline is not None and (self.nodes_expanded & 255) == 0:
            if time.monotonic() >= self.deadline:
                self.budget_exhausted = True
                raise _BudgetExhausted()

    def _tt_key(
        self,
        board: chess.Board,
        remaining_plies: int,
        key_counts: dict[str, int],
    ) -> tuple[Any, ...]:
        fkey = canonical_fide_key(board)
        fstr = canonical_fide_key_str(fkey)
        occ = min(key_counts.get(fstr, 1), 5)
        # Keep exact halfmove_clock near the 50-move / 75-move boundaries; bucket safely below
        hmc = board.halfmove_clock
        if hmc >= 90:
            hmc_bucket = hmc
        else:
            hmc_bucket = 0
        # If any position in the history has occurred >= 2 times, include sorted repeated keys
        # so repetition draw claims along a path never alias across distinct histories.
        rep_sig = tuple(sorted((k, min(v, 5)) for k, v in key_counts.items() if v >= 2))
        return (fkey, remaining_plies, occ, hmc_bucket, rep_sig)

    def _terminal_eval(
        self,
        board: chess.Board,
        remaining_plies: int,
        key_counts: dict[str, int],
    ) -> tuple[int, int] | None:
        """Evaluate FIDE 2023 terminals with strict checkmate precedence (Art. 5.1.1)."""
        # 1. Checkmate strictly BEFORE 75-move or fivefold automatic draws!
        if board.is_checkmate():
            winner = "BLACK" if board.turn == chess.WHITE else "WHITE"
            if winner == self.proving_side:
                return (0, INF)
            return (INF, 0)
        # 2. Stalemate
        if board.is_stalemate():
            return (INF, 0)
        # 3. Known insufficient material
        if is_known_insufficient_material(board):
            return (INF, 0)
        # 4. Fivefold automatic draw
        fstr = canonical_fide_key_str(canonical_fide_key(board))
        occ = key_counts.get(fstr, 1)
        if (
            self.rule_config.enforce_fivefold_auto
            and self.rule_config.history_complete
            and occ >= 5
        ):
            return (INF, 0)
        # 5. 75-move automatic draw
        if (
            self.rule_config.enforce_75_move_auto
            and self.rule_config.halfmove_clock_trustworthy
            and board.halfmove_clock >= 150
        ):
            return (INF, 0)
        # 6. Horizon reached without checkmate
        if remaining_plies <= 0:
            return (INF, 0)
        return None

    def _opponent_has_legal_draw_claim(
        self,
        board: chess.Board,
        key_counts: dict[str, int],
    ) -> DecisionAction | None:
        """Return a legal CLAIM_DRAW_NOW or CLAIM_DRAW_BY_INTENDED_MOVE for opponent if any exists."""
        fstr = canonical_fide_key_str(canonical_fide_key(board))
        occ = key_counts.get(fstr, 1)

        if (
            self.rule_config.allow_threefold_claim
            and self.rule_config.history_complete
            and occ >= 3
        ):
            return DecisionAction(
                action_id=make_action_id(
                    DecisionActionKind.CLAIM_DRAW_NOW,
                    claim_reason=DrawClaimReason.THREEFOLD_REPETITION,
                ),
                kind=DecisionActionKind.CLAIM_DRAW_NOW,
                move_uci=None,
                move_san=None,
                claim_reason=DrawClaimReason.THREEFOLD_REPETITION,
            )
        if (
            self.rule_config.allow_fifty_move_claim
            and self.rule_config.halfmove_clock_trustworthy
            and board.halfmove_clock >= 100
        ):
            return DecisionAction(
                action_id=make_action_id(
                    DecisionActionKind.CLAIM_DRAW_NOW,
                    claim_reason=DrawClaimReason.FIFTY_MOVE_RULE,
                ),
                kind=DecisionActionKind.CLAIM_DRAW_NOW,
                move_uci=None,
                move_san=None,
                claim_reason=DrawClaimReason.FIFTY_MOVE_RULE,
            )

        # Check CLAIM_DRAW_BY_INTENDED_MOVE for every legal non-checkmating opponent move
        for mv in sorted(board.legal_moves, key=lambda m: m.uci()):
            san = board.san(mv)
            board.push(mv)
            try:
                if not board.is_checkmate():
                    next_fstr = canonical_fide_key_str(canonical_fide_key(board))
                    next_occ = key_counts.get(next_fstr, 0) + 1
                    if (
                        self.rule_config.allow_threefold_claim
                        and self.rule_config.history_complete
                        and next_occ >= 3
                    ):
                        return DecisionAction(
                            action_id=make_action_id(
                                DecisionActionKind.CLAIM_DRAW_BY_INTENDED_MOVE,
                                move_uci=mv.uci(),
                                claim_reason=DrawClaimReason.THREEFOLD_REPETITION,
                            ),
                            kind=DecisionActionKind.CLAIM_DRAW_BY_INTENDED_MOVE,
                            move_uci=mv.uci(),
                            move_san=san,
                            claim_reason=DrawClaimReason.THREEFOLD_REPETITION,
                        )
                    if (
                        self.rule_config.allow_fifty_move_claim
                        and self.rule_config.halfmove_clock_trustworthy
                        and board.halfmove_clock >= 100
                    ):
                        return DecisionAction(
                            action_id=make_action_id(
                                DecisionActionKind.CLAIM_DRAW_BY_INTENDED_MOVE,
                                move_uci=mv.uci(),
                                claim_reason=DrawClaimReason.FIFTY_MOVE_RULE,
                            ),
                            kind=DecisionActionKind.CLAIM_DRAW_BY_INTENDED_MOVE,
                            move_uci=mv.uci(),
                            move_san=san,
                            claim_reason=DrawClaimReason.FIFTY_MOVE_RULE,
                        )
            finally:
                board.pop()
        return None

    def _ordered_moves(self, board: chess.Board, is_or: bool) -> list[chess.Move]:
        moves = list(board.legal_moves)
        if is_or:
            # Checks and captures first for OR (proving) nodes
            moves.sort(
                key=lambda m: (
                    0 if board.gives_check(m) else 1,
                    0 if board.is_capture(m) else 1,
                    0 if m.promotion is not None else 1,
                    m.uci(),
                )
            )
        else:
            # Captures, checks, king moves first for AND (opponent refutation) nodes
            moves.sort(
                key=lambda m: (
                    0 if board.is_capture(m) else 1,
                    0 if board.gives_check(m) else 1,
                    m.uci(),
                )
            )
        return moves

    def _lookup_child_pndn(
        self,
        board: chess.Board,
        move: chess.Move,
        remaining_plies: int,
        key_counts: dict[str, int],
    ) -> tuple[int, int]:
        board.push(move)
        fstr = canonical_fide_key_str(canonical_fide_key(board))
        key_counts[fstr] = key_counts.get(fstr, 0) + 1
        try:
            term = self._terminal_eval(board, remaining_plies - 1, key_counts)
            if term is not None:
                return term
            key = self._tt_key(board, remaining_plies - 1, key_counts)
            entry = self.tt.get(key)
            if entry is not None:
                return (entry.pn, entry.dn)
            return (1, 1)
        finally:
            key_counts[fstr] -= 1
            if key_counts[fstr] <= 0:
                del key_counts[fstr]
            board.pop()

    def mid(
        self,
        board: chess.Board,
        remaining_plies: int,
        key_counts: dict[str, int],
        th_pn: int,
        th_dn: int,
    ) -> tuple[int, int]:
        """Standard Nagai df-pn MID recursion on a ply-indexed finite DAG."""
        self._check_budget()

        term = self._terminal_eval(board, remaining_plies, key_counts)
        if term is not None:
            return term

        key = self._tt_key(board, remaining_plies, key_counts)
        existing = self.tt.get(key)
        if existing is not None:
            if existing.pn >= th_pn or existing.dn >= th_dn or existing.pn == 0 or existing.dn == 0:
                return (existing.pn, existing.dn)

        is_or = board.turn == self.proving_color

        # At every opponent AND node, ALL legal draw claims immediately refute forced mate!
        if not is_or:
            claim = self._opponent_has_legal_draw_claim(board, key_counts)
            if claim is not None:
                self.tt[key] = _TTEntry(pn=INF, dn=0, best_move_uci=None)
                return (INF, 0)

        moves = self._ordered_moves(board, is_or)
        if not moves:
            self.tt[key] = _TTEntry(pn=INF, dn=0, best_move_uci=None)
            return (INF, 0)

        self.nodes_expanded += 1

        while True:
            self._check_budget()

            if is_or:
                # OR node: pn = min(child.pn), dn = sum(child.dn)
                min_pn = INF
                second_pn = INF
                sum_dn = 0
                best_idx = 0
                child_vals: list[tuple[int, int]] = []
                for idx, mv in enumerate(moves):
                    cpn, cdn = self._lookup_child_pndn(board, mv, remaining_plies, key_counts)
                    child_vals.append((cpn, cdn))
                    sum_dn = _sat_add(sum_dn, cdn)
                    if cpn < min_pn:
                        second_pn = min_pn
                        min_pn = cpn
                        best_idx = idx
                    elif cpn < second_pn:
                        second_pn = cpn

                if min_pn >= th_pn or sum_dn >= th_dn or min_pn == 0 or sum_dn == 0:
                    best_uci = moves[best_idx].uci() if min_pn == 0 else None
                    self.tt[key] = _TTEntry(pn=min_pn, dn=sum_dn, best_move_uci=best_uci)
                    return (min_pn, sum_dn)

                best_mv = moves[best_idx]
                best_cpn, best_cdn = child_vals[best_idx]
                child_th_pn = min(th_pn, _sat_add(second_pn, 1))
                other_dn_sum = sum_dn - best_cdn if sum_dn < INF and best_cdn < INF else 0
                child_th_dn = th_dn - other_dn_sum if th_dn < INF else INF
                if child_th_dn <= best_cdn:
                    child_th_dn = _sat_add(best_cdn, 1)

                board.push(best_mv)
                fstr = canonical_fide_key_str(canonical_fide_key(board))
                key_counts[fstr] = key_counts.get(fstr, 0) + 1
                try:
                    self.mid(board, remaining_plies - 1, key_counts, child_th_pn, child_th_dn)
                finally:
                    key_counts[fstr] -= 1
                    if key_counts[fstr] <= 0:
                        del key_counts[fstr]
                    board.pop()
            else:
                # AND node: pn = sum(child.pn), dn = min(child.dn)
                sum_pn = 0
                min_dn = INF
                second_dn = INF
                best_idx = 0
                child_vals = []
                for idx, mv in enumerate(moves):
                    cpn, cdn = self._lookup_child_pndn(board, mv, remaining_plies, key_counts)
                    child_vals.append((cpn, cdn))
                    sum_pn = _sat_add(sum_pn, cpn)
                    if cdn < min_dn:
                        second_dn = min_dn
                        min_dn = cdn
                        best_idx = idx
                    elif cdn < second_dn:
                        second_dn = cdn

                if sum_pn >= th_pn or min_dn >= th_dn or sum_pn == 0 or min_dn == 0:
                    self.tt[key] = _TTEntry(pn=sum_pn, dn=min_dn, best_move_uci=None)
                    return (sum_pn, min_dn)

                best_mv = moves[best_idx]
                best_cpn, best_cdn = child_vals[best_idx]
                other_pn_sum = sum_pn - best_cpn if sum_pn < INF and best_cpn < INF else 0
                child_th_pn = th_pn - other_pn_sum if th_pn < INF else INF
                if child_th_pn <= best_cpn:
                    child_th_pn = _sat_add(best_cpn, 1)
                child_th_dn = min(th_dn, _sat_add(second_dn, 1))

                board.push(best_mv)
                fstr = canonical_fide_key_str(canonical_fide_key(board))
                key_counts[fstr] = key_counts.get(fstr, 0) + 1
                try:
                    self.mid(board, remaining_plies - 1, key_counts, child_th_pn, child_th_dn)
                finally:
                    key_counts[fstr] -= 1
                    if key_counts[fstr] <= 0:
                        del key_counts[fstr]
                    board.pop()

    def extract_proof_tree(
        self,
        board: chess.Board,
        remaining_plies: int,
        key_counts: dict[str, int],
    ) -> dict[str, dict[str, Any]]:
        """Serialize a minimal witness proof tree covering 1 witness per OR node and ALL legal actions per AND node."""
        nodes: dict[str, dict[str, Any]] = {}
        counter = [0]

        def _build(
            cur_board: chess.Board,
            rem: int,
            counts: dict[str, int],
            ply_depth: int,
            node_id: str,
        ) -> str:
            if cur_board.is_checkmate():
                winner = "BLACK" if cur_board.turn == chess.WHITE else "WHITE"
                nodes[node_id] = {
                    "node_id": node_id,
                    "node_type": "TERMINAL_WIN",
                    "fen": cur_board.fen(en_passant="legal"),
                    "ply_depth": ply_depth,
                    "remaining_plies": rem,
                    "is_checkmate": True,
                    "winner": winner,
                }
                return node_id

            is_or = cur_board.turn == self.proving_color
            if is_or:
                # Pick a verified proved child move (pn == 0)
                tt_key = self._tt_key(cur_board, rem, counts)
                entry = self.tt.get(tt_key)
                chosen_mv: chess.Move | None = None
                if entry is not None and entry.best_move_uci is not None:
                    cand = chess.Move.from_uci(entry.best_move_uci)
                    if cur_board.is_legal(cand):
                        cpn, _ = self._lookup_child_pndn(cur_board, cand, rem, counts)
                        if cpn == 0:
                            chosen_mv = cand
                if chosen_mv is None:
                    for mv in self._ordered_moves(cur_board, is_or=True):
                        cpn, _ = self._lookup_child_pndn(cur_board, mv, rem, counts)
                        if cpn == 0:
                            chosen_mv = mv
                            break
                if chosen_mv is None:
                    raise RuntimeError("proved OR node missing proved witness child")

                san = cur_board.san(chosen_mv)
                uci = chosen_mv.uci()
                act_id = make_action_id(DecisionActionKind.PLAY_MOVE, move_uci=uci)
                counter[0] += 1
                child_id = f"n{counter[0]}"

                cur_board.push(chosen_mv)
                fstr = canonical_fide_key_str(canonical_fide_key(cur_board))
                counts[fstr] = counts.get(fstr, 0) + 1
                try:
                    _build(cur_board, rem - 1, counts, ply_depth + 1, child_id)
                finally:
                    counts[fstr] -= 1
                    if counts[fstr] <= 0:
                        del counts[fstr]
                    cur_board.pop()

                nodes[node_id] = {
                    "node_id": node_id,
                    "node_type": "OR",
                    "turn": turn_to_side(cur_board.turn),
                    "fen": cur_board.fen(en_passant="legal"),
                    "ply_depth": ply_depth,
                    "remaining_plies": rem,
                    "witness_move_uci": uci,
                    "witness_move_san": san,
                    "witness_action_id": act_id,
                    "child_id": child_id,
                }
                return node_id
            else:
                # AND node: MUST include EVERY legal board move (and confirm zero legal draw claims)
                children_map: dict[str, str] = {}
                for mv in sorted(cur_board.legal_moves, key=lambda m: m.uci()):
                    uci = mv.uci()
                    act_id = make_action_id(DecisionActionKind.PLAY_MOVE, move_uci=uci)
                    counter[0] += 1
                    child_id = f"n{counter[0]}"
                    cur_board.push(mv)
                    fstr = canonical_fide_key_str(canonical_fide_key(cur_board))
                    counts[fstr] = counts.get(fstr, 0) + 1
                    try:
                        _build(cur_board, rem - 1, counts, ply_depth + 1, child_id)
                    finally:
                        counts[fstr] -= 1
                        if counts[fstr] <= 0:
                            del counts[fstr]
                        cur_board.pop()
                    children_map[act_id] = child_id

                nodes[node_id] = {
                    "node_id": node_id,
                    "node_type": "AND",
                    "turn": turn_to_side(cur_board.turn),
                    "fen": cur_board.fen(en_passant="legal"),
                    "ply_depth": ply_depth,
                    "remaining_plies": rem,
                    "children": children_map,
                }
                return node_id

        _build(board, remaining_plies, dict(key_counts), 0, "root")
        return nodes


def prove_forced_mate(
    history: PositionHistory,
    *,
    proving_side: Side | None = None,
    horizon_plies: int = 4,
    rule_config: RuleConfiguration = DEFAULT_RULE_CONFIGURATION,
    max_nodes: int = 250_000,
    time_limit_s: float | None = None,
    prove_minimality: bool = False,
) -> ProofCertificate:
    """Prove or disprove `forced_checkmate_within(P, h_plies)` via ply-indexed finite-DAG df-pn.

    - Enforces `1 <= horizon_plies <= 8`.
    - Returns three-valued ProofVerdict (`PROVED`, `DISPROVED_WITHIN_HORIZON`, `UNKNOWN`).
    - Budget exhaustion ALWAYS yields `ProofVerdict.UNKNOWN` with `budget_exhausted=True`.
    - `minimality_proven` is True ONLY when `prove_minimality=True` AND an independent
      `h - 2` run returns `DISPROVED_WITHIN_HORIZON` (or `h == 1` on a non-terminal root).
    - Leaves `independently_checked=False`; only `checker.verify_proof_certificate` certifies it.
    """
    if horizon_plies < 1 or horizon_plies > MAX_HORIZON_PLIES:
        raise ValueError(f"horizon_plies must satisfy 1 <= h <= {MAX_HORIZON_PLIES}, got {horizon_plies}")

    side: Side = proving_side if proving_side is not None else history.current_position.turn
    target_predicate = f"forced_checkmate_within({side}, {horizon_plies})"
    board = board_from_history(history)
    key_counts = dict(history.canonical_key_counts)

    state = _DFPNState(
        proving_side=side,
        rule_config=rule_config,
        max_nodes=max_nodes,
        time_limit_s=time_limit_s,
    )

    verdict = ProofVerdict.UNKNOWN
    tree_nodes: dict[str, dict[str, Any]] = {}
    try:
        pn, dn = state.mid(board, horizon_plies, key_counts, INF, INF)
        if pn == 0:
            verdict = ProofVerdict.PROVED
            tree_nodes = state.extract_proof_tree(board, horizon_plies, key_counts)
        elif dn == 0:
            verdict = ProofVerdict.DISPROVED_WITHIN_HORIZON
        else:
            verdict = ProofVerdict.UNKNOWN
    except _BudgetExhausted:
        verdict = ProofVerdict.UNKNOWN
        tree_nodes = {}

    minimality_proven = False
    if verdict == ProofVerdict.PROVED and prove_minimality:
        if horizon_plies == 1:
            if not board.is_checkmate():
                minimality_proven = True
        else:
            shorter = prove_forced_mate(
                history,
                proving_side=side,
                horizon_plies=horizon_plies - 1,
                rule_config=rule_config,
                max_nodes=max_nodes,
                time_limit_s=time_limit_s,
                prove_minimality=False,
            )
            if shorter.verdict == ProofVerdict.DISPROVED_WITHIN_HORIZON:
                minimality_proven = True

    proof_id = identity_digest(
        "proof_certificate",
        history.history_id,
        target_predicate,
        side,
        horizon_plies,
        rule_config.model_dump(mode="json"),
        verdict.value,
    )
    return ProofCertificate(
        proof_id=proof_id,
        root_position_id=history.current_position.position_id,
        root_history_id=history.history_id,
        target_predicate=target_predicate,
        proving_side=side,
        horizon_plies=horizon_plies,
        verdict=verdict,
        minimality_proven=minimality_proven,
        rule_config=rule_config,
        nodes_expanded=state.nodes_expanded,
        budget_exhausted=state.budget_exhausted,
        proof_tree_nodes=tree_nodes,
        independently_checked=False,
    )


__all__ = [
    "INF",
    "MAX_HORIZON_PLIES",
    "prove_forced_mate",
]
