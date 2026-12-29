"""16. Independent tactical proof certificate checker (REQ-020).

Architectural boundary (STRICTLY ENFORCED):
- Shares ZERO implementation code and ZERO state with `prover.py` or `chess_coach.proof`:
  only the frozen `contracts` schemas are common, and position identity is derived here.
- Replays the root `PositionHistory` from raw `starting_fen + moves_uci` on a fresh
  `chess.Board` instance.
- Traverses `cert.proof_tree_nodes` from `"root"`, independently verifying:
  1. Root history & position identity match.
  2. Ply depth never exceeds `cert.horizon_plies` and there are no cycles in the proof witness.
  3. At every OR node (proving side's turn): witness move is legal (`ILLEGAL_WITNESS` if not)
     and leads to a valid child node.
  4. At every AND node (opponent's turn):
     - No legal `CLAIM_DRAW_NOW` or `CLAIM_DRAW_BY_INTENDED_MOVE` under `cert.rule_config`
       exists without being absent (`MISSING_DEFENSE_BRANCH` if opponent can legally claim a draw).
     - EVERY legal board move of the opponent is present in `children` (`MISSING_DEFENSE_BRANCH`
       if ANY legal defense move is missing or unrefuted).
  5. At every terminal leaf: position is checkmate (FIDE Art. 5.1.1 precedence) with
     winner == `cert.proving_side`.
  6. Never trusts `cert.independently_checked` or any producer flag.
"""

from __future__ import annotations

import chess

from chess_coach.contracts.chess_domain import (
    PositionHistory,
    RuleConfiguration,
    identity_digest,
)
from chess_coach.contracts.communication import (
    VerificationResult,
    VerificationViolation,
)
from chess_coach.contracts.epistemic import (
    DrawClaimReason,
    ProofVerdict,
)
from chess_coach.contracts.reasoning import ProofCertificate


def _same_position_key(board: chess.Board) -> tuple[str, str, int, str | None]:
    """Derive FIDE Art. 9.2.3 identity here, without the rules module the prover uses."""
    rooks = board.clean_castling_rights()
    castling = sum(
        bit for bit, corner in ((1, chess.H1), (2, chess.A1), (4, chess.H8), (8, chess.A8))
        if rooks & chess.BB_SQUARES[corner]
    )
    capture = next(board.generate_legal_ep(), None)
    return (
        board.board_fen(),
        "WHITE" if board.turn == chess.WHITE else "BLACK",
        castling,
        chess.square_name(capture.to_square) if capture is not None else None,
    )


def _claim_label(reason: DrawClaimReason, move: chess.Move | None = None) -> str:
    return f"claim_now:{reason.value}" if move is None else f"claim_move:{move.uci()}:{reason.value}"


def _fresh_replay_root(
    history: PositionHistory,
) -> tuple[chess.Board | None, dict[tuple, int], list[VerificationViolation]]:
    """Replay root PositionHistory on a brand-new chess.Board, tracking canonical key counts."""
    violations: list[VerificationViolation] = []
    try:
        board = chess.Board(history.starting_fen)
    except ValueError as exc:
        violations.append(
            VerificationViolation(
                code="HISTORY_MISMATCH",
                severity="ERROR",
                detail=f"invalid root starting_fen: {exc}",
                offending_id=history.history_id,
            )
        )
        return None, {}, violations

    counts: dict[tuple, int] = {_same_position_key(board): 1}
    for idx, raw_uci in enumerate(history.moves_uci):
        try:
            mv = chess.Move.from_uci(raw_uci)
        except ValueError as exc:
            violations.append(
                VerificationViolation(
                    code="ILLEGAL_MOVE",
                    severity="ERROR",
                    detail=f"malformed root move {raw_uci!r} at index {idx}: {exc}",
                    offending_id=history.history_id,
                )
            )
            return None, {}, violations
        if not board.is_legal(mv):
            violations.append(
                VerificationViolation(
                    code="ILLEGAL_MOVE",
                    severity="ERROR",
                    detail=f"illegal root move {raw_uci!r} at index {idx}",
                    offending_id=history.history_id,
                )
            )
            return None, {}, violations
        board.push(mv)
        fstr = _same_position_key(board)
        counts[fstr] = counts.get(fstr, 0) + 1

    key = _same_position_key(board)
    expected_pos_id = identity_digest(key, board.halfmove_clock, board.fullmove_number)
    if expected_pos_id != history.current_position.position_id:
        violations.append(
            VerificationViolation(
                code="HISTORY_MISMATCH",
                severity="ERROR",
                detail="replayed root position_id disagrees with PositionHistory",
                offending_id=history.history_id,
            )
        )
    return board, counts, violations


def _independent_opponent_draw_claims(
    board: chess.Board,
    counts: dict[tuple, int],
    rule_config: RuleConfiguration,
) -> list[str]:
    """Independently enumerate every legal opponent draw claim under rule_config.

    Checkmate (FIDE Art. 5.1.1) takes precedence before automatic draws; if the position
    is already checkmate, no draw claim is available.
    """
    if board.is_checkmate():
        return []
    claims: list[str] = []
    cur_key = _same_position_key(board)
    cur_occ = counts.get(cur_key, 1)

    if rule_config.allow_threefold_claim and rule_config.history_complete and cur_occ >= 3:
        claims.append(_claim_label(DrawClaimReason.THREEFOLD_REPETITION))
    if rule_config.allow_fifty_move_claim and rule_config.halfmove_clock_trustworthy and board.halfmove_clock >= 100:
        claims.append(_claim_label(DrawClaimReason.FIFTY_MOVE_RULE))

    if rule_config.allow_threefold_claim or rule_config.allow_fifty_move_claim:
        for mv in sorted(board.legal_moves, key=lambda m: m.uci()):
            board.push(mv)
            try:
                if board.is_checkmate():
                    continue
                next_key = _same_position_key(board)
                next_occ = counts.get(next_key, 0) + 1
                if rule_config.allow_threefold_claim and rule_config.history_complete and next_occ >= 3:
                    claims.append(_claim_label(DrawClaimReason.THREEFOLD_REPETITION, mv))
                if rule_config.allow_fifty_move_claim and rule_config.halfmove_clock_trustworthy and board.halfmove_clock >= 100:
                    claims.append(_claim_label(DrawClaimReason.FIFTY_MOVE_RULE, mv))
            finally:
                board.pop()
    return claims


def verify_proof_certificate(
    root_history: PositionHistory,
    cert: ProofCertificate,
) -> VerificationResult:
    """Independently verify a ProofCertificate without importing or sharing state with prover."""
    violations: list[VerificationViolation] = []
    checked = [
        "root_fresh_replay",
        "root_identity_check",
        "horizon_bound_check",
        "or_witness_legality_check",
        "and_complete_defense_enumeration",
        "and_draw_claim_refutation_check",
        "fide_terminal_checkmate_precedence",
    ]

    if cert.root_history_id != root_history.history_id:
        violations.append(
            VerificationViolation(
                code="HISTORY_MISMATCH",
                severity="ERROR",
                detail="proof root_history_id does not match provided root_history",
                offending_id=cert.proof_id,
            )
        )
    if cert.root_position_id != root_history.current_position.position_id:
        violations.append(
            VerificationViolation(
                code="BRANCH_SWAP",
                severity="ERROR",
                detail="proof root_position_id does not match provided root_history",
                offending_id=cert.proof_id,
            )
        )
    if cert.horizon_plies < 1 or cert.horizon_plies > 8:
        violations.append(
            VerificationViolation(
                code="ARITHMETIC_MISMATCH",
                severity="ERROR",
                detail=f"horizon_plies {cert.horizon_plies} outside [1, 8]",
                offending_id=cert.proof_id,
            )
        )

    board, counts, root_viols = _fresh_replay_root(root_history)
    violations.extend(root_viols)

    if cert.verdict == ProofVerdict.UNKNOWN:
        if cert.minimality_proven:
            violations.append(
                VerificationViolation(
                    code="FORBIDDEN_CONVERSION",
                    severity="ERROR",
                    detail="UNKNOWN proof verdict cannot claim minimality_proven=True",
                    offending_id=cert.proof_id,
                )
            )
    elif cert.verdict == ProofVerdict.DISPROVED_WITHIN_HORIZON:
        if cert.budget_exhausted:
            violations.append(
                VerificationViolation(
                    code="FORBIDDEN_CONVERSION",
                    severity="ERROR",
                    detail="budget-exhausted proof search MUST emit UNKNOWN, never DISPROVED_WITHIN_HORIZON",
                    offending_id=cert.proof_id,
                )
            )
        if cert.minimality_proven:
            violations.append(
                VerificationViolation(
                    code="FORBIDDEN_CONVERSION",
                    severity="ERROR",
                    detail="DISPROVED_WITHIN_HORIZON cannot claim minimality_proven=True",
                    offending_id=cert.proof_id,
                )
            )
    elif cert.verdict == ProofVerdict.PROVED and board is not None:
        nodes = cert.proof_tree_nodes
        if "root" not in nodes:
            violations.append(
                VerificationViolation(
                    code="MISSING_DEFENSE_BRANCH",
                    severity="ERROR",
                    detail="PROVED certificate is missing 'root' proof tree node",
                    offending_id=cert.proof_id,
                )
            )
        else:
            proving_color = chess.WHITE if cert.proving_side == "WHITE" else chess.BLACK
            active_path: set[str] = set()

            def _check_node(
                cur_board: chess.Board,
                cur_counts: dict[tuple, int],
                node_id: str,
                depth: int,
            ) -> None:
                if depth > cert.horizon_plies:
                    violations.append(
                        VerificationViolation(
                            code="ARITHMETIC_MISMATCH",
                            severity="ERROR",
                            detail=f"proof node {node_id} exceeds horizon_plies={cert.horizon_plies}",
                            offending_id=node_id,
                        )
                    )
                    return

                if node_id in active_path:
                    violations.append(
                        VerificationViolation(
                            code="CIRCULAR_JUSTIFICATION",
                            severity="ERROR",
                            detail=f"cycle detected in proof tree at node {node_id}",
                            offending_id=node_id,
                        )
                    )
                    return

                node = nodes.get(node_id)
                if not isinstance(node, dict):
                    violations.append(
                        VerificationViolation(
                            code="MISSING_DEFENSE_BRANCH",
                            severity="ERROR",
                            detail=f"referenced proof node {node_id!r} missing from proof_tree_nodes",
                            offending_id=node_id,
                        )
                    )
                    return

                active_path.add(node_id)
                try:
                    # FIDE Art. 5.1.1: checkmate takes precedence before automatic draws
                    if cur_board.is_checkmate():
                        winner = "BLACK" if cur_board.turn == chess.WHITE else "WHITE"
                        if winner != cert.proving_side:
                            violations.append(
                                VerificationViolation(
                                    code="WRONG_PERSPECTIVE",
                                    severity="ERROR",
                                    detail=f"terminal checkmate at {node_id} won by {winner}, expected {cert.proving_side}",
                                    offending_id=node_id,
                                )
                            )
                        return

                    # Automatic draw checks (stalemate, 75-move, fivefold, insufficient material)
                    cur_key = _same_position_key(cur_board)
                    cur_occ = cur_counts.get(cur_key, 1)
                    if (
                        cur_board.is_stalemate()
                        or cur_board.is_insufficient_material()
                        or (
                            cert.rule_config.enforce_75_move_auto
                            and cert.rule_config.halfmove_clock_trustworthy
                            and cur_board.halfmove_clock >= 150
                        )
                        or (
                            cert.rule_config.enforce_fivefold_auto
                            and cert.rule_config.history_complete
                            and cur_occ >= 5
                        )
                    ):
                        violations.append(
                            VerificationViolation(
                                code="ILLEGAL_WITNESS",
                                severity="ERROR",
                                detail=f"proof reached automatic draw at non-checkmate node {node_id}",
                                offending_id=node_id,
                            )
                        )
                        return

                    if depth == cert.horizon_plies:
                        violations.append(
                            VerificationViolation(
                                code="MISSING_DEFENSE_BRANCH",
                                severity="ERROR",
                                detail=f"node {node_id} reached horizon {cert.horizon_plies} without checkmate",
                                offending_id=node_id,
                            )
                        )
                        return

                    is_or = cur_board.turn == proving_color
                    if is_or:
                        if node.get("node_type") != "OR":
                            violations.append(
                                VerificationViolation(
                                    code="ILLEGAL_WITNESS",
                                    severity="ERROR",
                                    detail=f"expected OR node at {node_id}, found {node.get('node_type')!r}",
                                    offending_id=node_id,
                                )
                            )
                            return
                        raw_uci = node.get("witness_move_uci")
                        child_id = node.get("child_id")
                        if not isinstance(raw_uci, str) or not isinstance(child_id, str):
                            violations.append(
                                VerificationViolation(
                                    code="ILLEGAL_WITNESS",
                                    severity="ERROR",
                                    detail=f"OR node {node_id} missing witness_move_uci or child_id",
                                    offending_id=node_id,
                                )
                            )
                            return
                        try:
                            mv = chess.Move.from_uci(raw_uci)
                        except ValueError:
                            violations.append(
                                VerificationViolation(
                                    code="ILLEGAL_WITNESS",
                                    severity="ERROR",
                                    detail=f"OR node {node_id} has malformed witness move {raw_uci!r}",
                                    offending_id=node_id,
                                )
                            )
                            return
                        if not cur_board.is_legal(mv):
                            violations.append(
                                VerificationViolation(
                                    code="ILLEGAL_WITNESS",
                                    severity="ERROR",
                                    detail=f"OR node {node_id} witness move {raw_uci!r} is illegal on {cur_board.fen()}",
                                    offending_id=node_id,
                                )
                            )
                            return
                        cur_board.push(mv)
                        next_key = _same_position_key(cur_board)
                        cur_counts[next_key] = cur_counts.get(next_key, 0) + 1
                        try:
                            _check_node(cur_board, cur_counts, child_id, depth + 1)
                        finally:
                            cur_counts[next_key] -= 1
                            if cur_counts[next_key] <= 0:
                                del cur_counts[next_key]
                            cur_board.pop()
                    else:
                        if node.get("node_type") != "AND":
                            violations.append(
                                VerificationViolation(
                                    code="MISSING_DEFENSE_BRANCH",
                                    severity="ERROR",
                                    detail=f"expected AND node at {node_id}, found {node.get('node_type')!r}",
                                    offending_id=node_id,
                                )
                            )
                            return

                        # Opponent draw claims ALWAYS refute a forced-mate proof
                        draw_claims = _independent_opponent_draw_claims(
                            cur_board, cur_counts, cert.rule_config
                        )
                        if draw_claims:
                            violations.append(
                                VerificationViolation(
                                    code="MISSING_DEFENSE_BRANCH",
                                    severity="ERROR",
                                    detail=(
                                        f"AND node {node_id} ignores legal opponent draw claim(s): "
                                        f"{', '.join(draw_claims[:3])}"
                                    ),
                                    offending_id=node_id,
                                )
                            )
                            return

                        children = node.get("children")
                        if not isinstance(children, dict):
                            violations.append(
                                VerificationViolation(
                                    code="MISSING_DEFENSE_BRANCH",
                                    severity="ERROR",
                                    detail=f"AND node {node_id} missing children dictionary",
                                    offending_id=node_id,
                                )
                            )
                            return

                        # EVERY legal board move of opponent MUST be present and refuted
                        legal_moves = sorted(cur_board.legal_moves, key=lambda m: m.uci())
                        for mv in legal_moves:
                            act_id = f"play:{mv.uci()}"
                            child_id = children.get(act_id)
                            if not isinstance(child_id, str):
                                violations.append(
                                    VerificationViolation(
                                        code="MISSING_DEFENSE_BRANCH",
                                        severity="ERROR",
                                        detail=f"AND node {node_id} missing legal opponent defense {act_id}",
                                        offending_id=f"{node_id}:{act_id}",
                                    )
                                )
                                continue
                            cur_board.push(mv)
                            next_key = _same_position_key(cur_board)
                            cur_counts[next_key] = cur_counts.get(next_key, 0) + 1
                            try:
                                _check_node(cur_board, cur_counts, child_id, depth + 1)
                            finally:
                                cur_counts[next_key] -= 1
                                if cur_counts[next_key] <= 0:
                                    del cur_counts[next_key]
                                cur_board.pop()
                finally:
                    active_path.discard(node_id)

            _check_node(board, counts, "root", 0)
            if cert.minimality_proven and not violations:
                # A valid witness alone cannot exclude faster wins. Exhaust the shorter
                # horizon independently, declining minimality when the check is too costly.
                remaining = 100_000

                def shorter(depth: int) -> bool:
                    nonlocal remaining
                    remaining -= 1
                    if remaining < 0:
                        raise TimeoutError
                    if board.is_checkmate():
                        return board.turn != proving_color
                    if depth <= 0 or board.is_game_over():
                        return False
                    attacking = board.turn == proving_color
                    if not attacking and _independent_opponent_draw_claims(board, counts, cert.rule_config):
                        return False
                    for move in list(board.legal_moves):
                        board.push(move)
                        key = _same_position_key(board)
                        counts[key] = counts.get(key, 0) + 1
                        try:
                            win = shorter(depth - 1)
                        finally:
                            counts[key] -= 1
                            board.pop()
                        if win == attacking:
                            return attacking
                    return not attacking

                try:
                    invalid = shorter(cert.horizon_plies - 1)
                except TimeoutError:
                    invalid = True
                if invalid:
                    violations.append(VerificationViolation(
                        code="FORBIDDEN_CONVERSION", severity="ERROR", offending_id=cert.proof_id,
                        detail="Minimum mate horizon could not be independently established",
                    ))

    return VerificationResult(
        verification_id=identity_digest("verify_proof", cert.proof_id, len(violations)),
        target_artifact_id=cert.proof_id,
        passed=len(violations) == 0,
        violations=tuple(violations),
        checked_procedures=tuple(checked),
        repaired=False,
        abstained_sections=(),
    )


def certify_proof_certificate(
    root_history: PositionHistory,
    cert: ProofCertificate,
) -> tuple[ProofCertificate, VerificationResult]:
    """Run independent verification and return a checked copy (independently_checked=True iff passed)."""
    result = verify_proof_certificate(root_history, cert)
    updated = cert.model_copy(update={"independently_checked": result.passed})
    return updated, result


__all__ = [
    "certify_proof_certificate",
    "verify_proof_certificate",
]
