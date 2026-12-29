"""18. Independent verification layer (M1 + M5 Part B, REQ-022).

Architectural boundary (strict isolation):
- NEVER imports any generator module (tactics, positional, plans, hypotheses, counterfactual,
  candidates, falsification, decision, stability, difficulty, player_model, education,
  claims, comm_plan, renderer, proof.prover).
- NEVER reads producer flags; replays raw starting_fen + moves_uci from scratch on fresh
  chess.Board instances, re-checks arithmetic independently, enforces all 4 machine-enforceable
  forbidden epistemic conversions, and checks evidence monotonicity.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence

import chess

from chess_coach.contracts.chess_domain import (
    AnalysisBranch,
    PositionHistory,
    identity_digest,
)
from chess_coach.contracts.communication import (
    EvidenceFact,
    EvidenceRelationship,
    VerificationResult,
    VerificationViolation,
)
from chess_coach.contracts.epistemic import (
    AttributionStatus,
    DecisionActionKind,
    DrawClaimReason,
    EvalType,
    ExplanatoryRelation,
    MechanismStatus,
    ProofVerdict,
    Quantifier,
    RankingVerdict,
    Scope,
    Source,
    StabilityClass,
    Status,
)
from chess_coach.contracts.oracles import (
    EvaluationScore,
    HumanPolicy,
    PolicyCoverage,
    PracticalValue,
    RegretBounds,
    SearchStability,
    SearchResult,
)
from chess_coach.contracts.reasoning import (
    ExplanationCertificate,
    PermittedClaimStrength,
    ProofCertificate,
)
from chess_coach.proof.checker import verify_proof_certificate
from chess_coach.verify.contrast import CONCEPT_OF, verify_concept_contrast, verify_concept_fact
from chess_coach.state import (
    canonical_fide_key,
    canonical_fide_key_str,
)

# Explicit ordinal scales for evidence monotonicity verification (Section 9)
STATUS_ORDER: dict[Status, int] = {
    Status.UNKNOWN: 0,
    Status.REFUTED: 0,
    Status.HYPOTHESIZED: 1,
    Status.CONDITIONAL: 2,
    Status.MODEL_PREDICTED: 2,
    Status.SEARCH_SUPPORTED: 3,
    Status.SEARCH_STABLE: 4,
    Status.VERIFIED: 5,
}

QUANTIFIER_ORDER: dict[Quantifier, int] = {
    Quantifier.SOME_EXAMINED: 1,
    Quantifier.POLICY_EXPECTATION: 2,
    Quantifier.EXISTS: 2,
    Quantifier.AT_LEAST_ONE: 2,
    Quantifier.EXACTLY_ONE: 4,
    Quantifier.FOR_ALL: 5,
}

RANKING_ORDER: dict[RankingVerdict, int] = {
    RankingVerdict.UNAVAILABLE: 0,
    RankingVerdict.UNRESOLVED: 1,
    RankingVerdict.PRACTICALLY_CLOSE: 2,
    RankingVerdict.STABLE_SEARCH_PREFERENCE: 3,
    RankingVerdict.PROVEN_OUTCOME_DIFFERENCE: 4,
}

MECHANISM_ORDER: dict[MechanismStatus, int] = {
    MechanismStatus.UNESTABLISHED: 0,
    MechanismStatus.VERIFIED_BOARD_DIFFERENCE: 1,
    MechanismStatus.VERIFIED_CONDITIONAL_LINE: 2,
    MechanismStatus.SEARCH_SUPPORTED_MECHANISM: 3,
    MechanismStatus.PROVEN_BOUNDED_CONSEQUENCE: 4,
}

ATTRIBUTION_ORDER: dict[AttributionStatus, int] = {
    AttributionStatus.UNESTABLISHED: 0,
    AttributionStatus.ILLUSTRATIVE_DIFFERENCE: 1,
    AttributionStatus.SUPPORTED_CONTRIBUTING_MECHANISM: 2,
    AttributionStatus.EXACT_OUTCOME_EXPLANATION: 3,
}

_CAUSAL_RELATIONS = frozenset(
    {
        ExplanatoryRelation.SEARCH_SUPPORTED_MECHANISM,
        ExplanatoryRelation.EXACT_OUTCOME_DIFFERENCE,
        ExplanatoryRelation.LEGALITY_CHANGE,
        ExplanatoryRelation.RESOURCE_PREVENTED,
    }
)


def _fresh_board_replay(
    starting_fen: str,
    moves_uci: Sequence[str],
    expected_san: Sequence[str] | None = None,
) -> tuple[chess.Board | None, list[VerificationViolation]]:
    """Independently replay moves on a fresh chess.Board."""
    violations: list[VerificationViolation] = []
    try:
        board = chess.Board(starting_fen)
        if not board.is_valid():
            raise ValueError("invalid board state")
    except ValueError as exc:
        violations.append(
            VerificationViolation(
                code="HISTORY_MISMATCH",
                severity="ERROR",
                detail=f"invalid starting_fen: {exc}",
                offending_id="starting_fen",
            )
        )
        return None, violations

    if expected_san is not None and len(expected_san) != len(moves_uci):
        violations.append(VerificationViolation(
            code="HISTORY_MISMATCH", severity="ERROR", detail="SAN and UCI lengths differ",
            offending_id="moves_san",
        ))
    for idx, raw_uci in enumerate(moves_uci):
        try:
            move = chess.Move.from_uci(raw_uci)
        except ValueError as exc:
            violations.append(
                VerificationViolation(
                    code="ILLEGAL_MOVE",
                    severity="ERROR",
                    detail=f"malformed UCI move {raw_uci!r} at index {idx}: {exc}",
                    offending_id=f"move:{idx}",
                )
            )
            return None, violations
        if not board.is_legal(move):
            violations.append(
                VerificationViolation(
                    code="ILLEGAL_MOVE",
                    severity="ERROR",
                    detail=f"illegal move {raw_uci!r} at index {idx} on {board.fen()}",
                    offending_id=f"move:{idx}:{raw_uci}",
                )
            )
            return None, violations
        actual_san = board.san(move)
        if expected_san is not None and idx < len(expected_san) and expected_san[idx] != actual_san:
            violations.append(
                VerificationViolation(
                    code="HISTORY_MISMATCH",
                    severity="ERROR",
                    detail=f"SAN mismatch at index {idx}: expected {expected_san[idx]!r}, got {actual_san!r}",
                    offending_id=f"move:{idx}:{raw_uci}",
                )
            )
        board.push(move)

    return board, violations


def verify_position_history(history: PositionHistory) -> VerificationResult:
    """Independently replay PositionHistory from raw starting_fen + moves_uci."""
    board, violations = _fresh_board_replay(
        history.starting_fen,
        history.moves_uci,
        expected_san=history.moves_san,
    )
    checked = ["fresh_board_replay", "canonical_fide_key_check", "position_id_check"]
    if board is not None:
        key = canonical_fide_key(board)
        expected_pos_id = identity_digest(key, board.halfmove_clock, board.fullmove_number)
        if history.current_position.canonical_fide_key != key:
            violations.append(
                VerificationViolation(
                    code="HISTORY_MISMATCH",
                    severity="ERROR",
                    detail="canonical_fide_key does not match fresh replay",
                    offending_id=history.history_id,
                )
            )
        if history.current_position.position_id != expected_pos_id:
            violations.append(
                VerificationViolation(
                    code="HISTORY_MISMATCH",
                    severity="ERROR",
                    detail="position_id does not match fresh replay",
                    offending_id=history.current_position.position_id,
                )
            )
        replay_board = chess.Board(history.starting_fen)
        counts: dict[str, int] = {canonical_fide_key_str(canonical_fide_key(replay_board)): 1}
        frames = [replay_board.fen(en_passant="legal")]
        reset_ply = 0
        for ply, uci in enumerate(history.moves_uci, 1):
            move = chess.Move.from_uci(uci)
            irreversible = replay_board.is_zeroing(move)
            rights = replay_board.castling_rights
            replay_board.push(move)
            if irreversible or replay_board.castling_rights != rights:
                reset_ply = ply
            frames.append(replay_board.fen(en_passant="legal"))
            k_str = canonical_fide_key_str(canonical_fide_key(replay_board))
            counts[k_str] = counts.get(k_str, 0) + 1
        cur_k = canonical_fide_key_str(key)
        position = history.current_position
        material = sum(
            value * (len(board.pieces(piece, chess.WHITE)) - len(board.pieces(piece, chess.BLACK)))
            for piece, value in enumerate((0, 1, 3, 3, 5, 9)) if piece
        )
        checked.extend(("history_digest", "repetition_counts", "history_frames", "position_fields"))
        if (history.history_id != identity_digest(history.starting_fen, history.moves_uci)
                or history.ply_index != len(history.moves_uci)
                or history.canonical_key_counts != counts
                or history.irreversible_reset_ply != reset_ply
                or history.prior_8_fens != tuple(frames[-8:])
                or position.fen_standard != board.fen(en_passant="fen")
                or position.fen_legal_ep != frames[-1]
                or position.turn != ("WHITE" if board.turn else "BLACK")
                or position.halfmove_clock != board.halfmove_clock
                or position.fullmove_number != board.fullmove_number
                or position.material_score_sf != material
                or position.is_check != board.is_check()
                or position.legal_moves_uci != tuple(sorted(m.uci() for m in board.legal_moves))):
            violations.append(VerificationViolation(
                code="HISTORY_MISMATCH", severity="ERROR",
                detail="History metadata or position fields differ from independent replay",
                offending_id=history.history_id,
            ))
        if counts.get(cur_k, 0) != history.current_occurrence_count:
            violations.append(
                VerificationViolation(
                    code="HISTORY_MISMATCH",
                    severity="ERROR",
                    detail="current_occurrence_count does not match fresh replay",
                    offending_id=history.history_id,
                )
            )

    return VerificationResult(
        verification_id=identity_digest("verify_history", history.history_id, len(violations)),
        target_artifact_id=history.history_id,
        passed=len(violations) == 0,
        violations=tuple(violations),
        checked_procedures=tuple(checked),
        repaired=False,
        abstained_sections=(),
    )


def verify_analysis_branch(
    root_history: PositionHistory,
    branch: AnalysisBranch,
) -> VerificationResult:
    """Independently replay AnalysisBranch on a fresh chess.Board, ignoring producer flags."""
    violations: list[VerificationViolation] = []
    checked = [
        "root_identity_check",
        "fresh_board_replay",
        "terminal_position_id_check",
    ]
    if branch.root_history_id != root_history.history_id:
        violations.append(
            VerificationViolation(
                code="HISTORY_MISMATCH",
                severity="ERROR",
                detail="branch root_history_id does not match provided root_history",
                offending_id=branch.branch_id,
            )
        )
    if branch.root_position_id != root_history.current_position.position_id:
        violations.append(
            VerificationViolation(
                code="BRANCH_SWAP",
                severity="ERROR",
                detail="branch root_position_id does not match root_history position_id",
                offending_id=branch.branch_id,
            )
        )

    violations.extend(verify_position_history(root_history).violations)
    board, root_viols = _fresh_board_replay(root_history.starting_fen, root_history.moves_uci)
    violations.extend(root_viols)
    action = branch.root_action
    if board is not None and action.kind != DecisionActionKind.PLAY_MOVE:
        claim_board = board.copy(stack=True)
        valid = not branch.continuation_uci and not board.is_game_over()
        if action.kind == DecisionActionKind.CLAIM_DRAW_BY_INTENDED_MOVE:
            try:
                claim_board.push_uci(action.move_uci or "")
                valid = valid and not claim_board.is_checkmate()
            except ValueError:
                valid = False
        if action.claim_reason == DrawClaimReason.THREEFOLD_REPETITION:
            valid = valid and claim_board.is_repetition(3)
        elif action.claim_reason == DrawClaimReason.FIFTY_MOVE_RULE:
            valid = valid and claim_board.halfmove_clock >= 100
        else:
            valid = False
        if not valid:
            violations.append(VerificationViolation(
                code="HISTORY_MISMATCH", severity="ERROR",
                detail="Draw claim unavailable or followed by a continuation", offending_id=branch.branch_id,
            ))
    elif action.kind == DecisionActionKind.PLAY_MOVE and action.action_id != f"play:{action.move_uci}":
        violations.append(VerificationViolation(
            code="BRANCH_SWAP", severity="ERROR", detail="Action identity differs from move",
            offending_id=branch.branch_id,
        ))

    if board is not None:
        if branch.root_action.kind != DecisionActionKind.CLAIM_DRAW_NOW:
            if branch.root_action.move_uci is None:
                violations.append(
                    VerificationViolation(
                        code="ILLEGAL_MOVE",
                        severity="ERROR",
                        detail="non-immediate-claim root action missing move_uci",
                        offending_id=branch.branch_id,
                    )
                )
            else:
                root_mv = chess.Move.from_uci(branch.root_action.move_uci)
                if not board.is_legal(root_mv):
                    violations.append(
                        VerificationViolation(
                            code="ILLEGAL_MOVE",
                            severity="ERROR",
                            detail=f"root_action move {branch.root_action.move_uci!r} is illegal",
                            offending_id=branch.branch_id,
                        )
                    )
                    board = None
                else:
                    if branch.root_action.move_san is not None:
                        actual_root_san = board.san(root_mv)
                        if actual_root_san != branch.root_action.move_san:
                            violations.append(
                                VerificationViolation(
                                    code="HISTORY_MISMATCH",
                                    severity="ERROR",
                                    detail=(
                                        f"root_action SAN mismatch: "
                                        f"{branch.root_action.move_san!r} != {actual_root_san!r}"
                                    ),
                                    offending_id=branch.branch_id,
                                )
                            )
                    board.push(root_mv)

    if board is not None:
        if len(branch.continuation_uci) != len(branch.continuation_san):
            violations.append(
                VerificationViolation(
                    code="HISTORY_MISMATCH",
                    severity="ERROR",
                    detail="continuation_uci and continuation_san lengths differ",
                    offending_id=branch.branch_id,
                )
            )
        for idx, (uci, san) in enumerate(zip(branch.continuation_uci, branch.continuation_san)):
            mv = chess.Move.from_uci(uci)
            if not board.is_legal(mv):
                violations.append(
                    VerificationViolation(
                        code="ILLEGAL_MOVE",
                        severity="ERROR",
                        detail=f"illegal continuation move {uci!r} at step {idx}",
                        offending_id=f"{branch.branch_id}:{idx}",
                    )
                )
                board = None
                break
            actual_san = board.san(mv)
            if actual_san != san:
                violations.append(
                    VerificationViolation(
                        code="HISTORY_MISMATCH",
                        severity="ERROR",
                        detail=f"continuation SAN mismatch at {idx}: {san!r} != {actual_san!r}",
                        offending_id=f"{branch.branch_id}:{idx}",
                    )
                )
            board.push(mv)

    if board is not None:
        term_key = canonical_fide_key(board)
        expected_term_id = identity_digest(term_key, board.halfmove_clock, board.fullmove_number)
        if branch.terminal_position_id != expected_term_id:
            violations.append(
                VerificationViolation(
                    code="HISTORY_MISMATCH",
                    severity="ERROR",
                    detail="terminal_position_id does not match replayed terminal board",
                    offending_id=branch.branch_id,
                )
            )

    return VerificationResult(
        verification_id=identity_digest("verify_branch", branch.branch_id, len(violations)),
        target_artifact_id=branch.branch_id,
        passed=len(violations) == 0,
        violations=tuple(violations),
        checked_procedures=tuple(checked),
        repaired=False,
        abstained_sections=(),
    )


def verify_legality_matrix(
    root_history: PositionHistory,
    branch_moves_by_action: dict[str, Sequence[str]],
    claimed_matrix: dict[str, dict[str, bool]],
) -> VerificationResult:
    """Independently replay each candidate branch and verify every claimed probe-move legality."""
    violations: list[VerificationViolation] = []
    checked = ["fresh_board_replay", "legality_matrix_reverification"]

    for action_id, probe_results in claimed_matrix.items():
        if action_id not in branch_moves_by_action:
            violations.append(
                VerificationViolation(
                    code="BRANCH_SWAP",
                    severity="ERROR",
                    detail=f"missing branch moves for action {action_id!r}",
                    offending_id=action_id,
                )
            )
            continue
        board, root_viols = _fresh_board_replay(root_history.starting_fen, root_history.moves_uci)
        if root_viols or board is None:
            violations.extend(root_viols)
            continue
        valid_branch = True
        for token in branch_moves_by_action[action_id]:
            try:
                mv = chess.Move.from_uci(token)
                if not board.is_legal(mv):
                    raise ValueError(token)
            except ValueError:
                try:
                    mv = board.parse_san(token)
                except ValueError:
                    violations.append(
                        VerificationViolation(
                            code="ILLEGAL_MOVE",
                            severity="ERROR",
                            detail=f"illegal branch move {token!r} for {action_id}",
                            offending_id=action_id,
                        )
                    )
                    valid_branch = False
                    break
            board.push(mv)
        if not valid_branch:
            continue
        for probe_token, claimed_legal in probe_results.items():
            actual_legal = False
            try:
                mv = chess.Move.from_uci(probe_token)
                actual_legal = board.is_legal(mv)
            except ValueError:
                try:
                    mv = board.parse_san(probe_token)
                    actual_legal = board.is_legal(mv)
                except ValueError:
                    actual_legal = False
            if actual_legal != claimed_legal:
                violations.append(
                    VerificationViolation(
                        code="ILLEGAL_MOVE",
                        severity="ERROR",
                        detail=f"legality mismatch for {probe_token!r} under {action_id}: "
                        f"claimed {claimed_legal}, actual {actual_legal}",
                        offending_id=f"{action_id}:{probe_token}",
                    )
                )

    return VerificationResult(
        verification_id=identity_digest("verify_legality_matrix", root_history.history_id, len(violations)),
        target_artifact_id=root_history.history_id,
        passed=len(violations) == 0,
        violations=tuple(violations),
        checked_procedures=tuple(checked),
        repaired=False,
        abstained_sections=(),
    )


def verify_forbidden_conversions(
    *,
    facts: Sequence[EvidenceFact],
    relations: Sequence[EvidenceRelationship],
    certificate: ExplanationCertificate | None = None,
    proofs_by_id: Mapping[str, ProofCertificate] | None = None,
    stability: SearchStability | None = None,
    practical_value: PracticalValue | None = None,
    checked_relation_ids: frozenset[str] = frozenset(),
) -> VerificationResult:
    """Enforce all 4 Section 9 machine-enforceable forbidden epistemic conversions.

    1. Bounded Search -> Universal Exactness:
       Source.STOCKFISH_SEARCH cannot carry Status.VERIFIED or Quantifier.FOR_ALL.
    2. Single-Line Witness -> Forced Outcome:
       PROVEN_BOUNDED_CONSEQUENCE / EXACT_OUTCOME_EXPLANATION requires a PROVED ProofCertificate.
    3. Unverified/Direct Difference -> Causal Explanation:
       SUPPORTED_CONTRIBUTING_MECHANISM / EXACT_OUTCOME_EXPLANATION requires a verified causal
       EvidenceRelationship or PROVED proof (not mere UNESTABLISHED_ATTRIBUTION or DIRECT_BOARD_CHANGE).
    4. Model Policy / One-Reply Practical Value -> Objective Engine Evaluation / Safety Certification:
       Source.HUMAN_POLICY_MODEL cannot carry objective search/verified status, and
       PracticalValue MUST have adversarial_safety_certified == False.
    """
    violations: list[VerificationViolation] = []
    checked = [
        "forbidden_conversion_1_search_to_exact",
        "forbidden_conversion_2_witness_to_forced",
        "forbidden_conversion_3_diff_to_causal",
        "forbidden_conversion_4_policy_to_objective",
    ]
    target_id = certificate.certificate_id if certificate is not None else "evidence_set"

    # Rule 1 & Rule 4 on individual EvidenceFacts
    for fact in (*facts, *relations):
        ident = fact.fact_id if isinstance(fact, EvidenceFact) else fact.relation_id
        tag = fact.evidence_tag
        if (tag.status == Status.MODEL_PREDICTED and fact.verification_state != Status.MODEL_PREDICTED
                or tag.source in (Source.STOCKFISH_SEARCH, Source.HUMAN_POLICY_MODEL)
                and tag.quantifier in (Quantifier.FOR_ALL, Quantifier.EXACTLY_ONE)):
            violations.append(VerificationViolation(code="FORBIDDEN_CONVERSION", severity="ERROR",
                detail="Model or search assertion exceeds its evidence", offending_id=ident))
        if tag.source == Source.STOCKFISH_SEARCH and (
            tag.status == Status.VERIFIED
            or tag.quantifier == Quantifier.FOR_ALL
            or fact.verification_state == Status.VERIFIED
        ):
            violations.append(
                VerificationViolation(
                    code="FORBIDDEN_CONVERSION",
                    severity="ERROR",
                    detail="bounded engine search cannot claim Status.VERIFIED or Quantifier.FOR_ALL",
                    offending_id=ident,
                )
            )
        if tag.source == Source.HUMAN_POLICY_MODEL and any(state in (
            Status.VERIFIED,
            Status.SEARCH_SUPPORTED,
            Status.SEARCH_STABLE,
        ) for state in (tag.status, fact.verification_state)):
            violations.append(
                VerificationViolation(
                    code="EVAL_TYPE_CONFUSION",
                    severity="ERROR",
                    detail="human policy model output cannot claim objective search or verified status",
                    offending_id=ident,
                )
            )

    # Rule 4 on PracticalValue
    if practical_value is not None and practical_value.adversarial_safety_certified:
        violations.append(
            VerificationViolation(
                code="FORBIDDEN_CONVERSION",
                severity="ERROR",
                detail="bounded one-reply V_H1 cannot certify adversarial safety",
                offending_id=practical_value.action_id,
            )
        )

    # Rules 1, 2, 3 on ExplanationCertificate
    if certificate is not None:
        strength = certificate.permitted_claim_strength
        proved_certs = [
            proofs_by_id[pid]
            for pid in certificate.proof_ids
            if proofs_by_id is not None
            and pid in proofs_by_id
            and proofs_by_id[pid].verdict == ProofVerdict.PROVED
        ]
        has_proved = bool(proved_certs)

        # Rule 1: Unstable / insufficient search cannot claim STABLE_SEARCH_PREFERENCE or PROVEN_OUTCOME_DIFFERENCE
        if stability is not None and stability.stability_class in (
            StabilityClass.UNSTABLE,
            StabilityClass.INSUFFICIENT_EVIDENCE,
        ):
            if strength.ranking_verdict in (
                RankingVerdict.STABLE_SEARCH_PREFERENCE,
                RankingVerdict.PROVEN_OUTCOME_DIFFERENCE,
            ):
                violations.append(
                    VerificationViolation(
                        code="FORBIDDEN_CONVERSION",
                        severity="ERROR",
                        detail=(
                            f"unstable search ({stability.stability_class.value}) cannot claim "
                            f"{strength.ranking_verdict.value}"
                        ),
                        offending_id=certificate.certificate_id,
                    )
                )

        # Rule 2: PROVEN_BOUNDED_CONSEQUENCE or EXACT_OUTCOME_EXPLANATION requires verified PROVED ProofCertificate
        if (
            strength.mechanism_status == MechanismStatus.PROVEN_BOUNDED_CONSEQUENCE
            or strength.attribution_status == AttributionStatus.EXACT_OUTCOME_EXPLANATION
        ) and not has_proved:
            violations.append(
                VerificationViolation(
                    code="FORBIDDEN_CONVERSION",
                    severity="ERROR",
                    detail="PROVEN_BOUNDED_CONSEQUENCE / EXACT_OUTCOME_EXPLANATION requires a verified PROVED ProofCertificate",
                    offending_id=certificate.certificate_id,
                )
            )

        # Rule 3: Causal attribution requires verified causal EvidenceRelationship or PROVED proof
        linked = set(certificate.supporting_fact_ids + certificate.distinguishing_fact_ids) & {
            f.fact_id for f in facts if f.history_id == certificate.history_id
            and f.decision_id == certificate.decision_id
        }
        has_causal_relation = any(
            rel.from_fact_id in linked and rel.to_fact_id in linked
            and rel.from_fact_id != rel.to_fact_id
            and rel.explanatory_relation in _CAUSAL_RELATIONS
            and rel.relation_id in checked_relation_ids
            for rel in relations
        )
        if strength.attribution_status in (
            AttributionStatus.SUPPORTED_CONTRIBUTING_MECHANISM,
            AttributionStatus.EXACT_OUTCOME_EXPLANATION,
        ) and not (has_causal_relation or has_proved):
            violations.append(
                VerificationViolation(
                    code="UNSUPPORTED_CAUSAL_WORDING",
                    severity="ERROR",
                    detail=(
                        f"attribution {strength.attribution_status.value} requires verified causal "
                        "EvidenceRelationship or PROVED proof; non-causal difference alone is insufficient"
                    ),
                    offending_id=certificate.certificate_id,
                )
            )

    return VerificationResult(
        verification_id=identity_digest("verify_forbidden", target_id, len(violations)),
        target_artifact_id=target_id,
        passed=len(violations) == 0,
        violations=tuple(violations),
        checked_procedures=tuple(checked),
        repaired=False,
        abstained_sections=(),
    )


def verify_evidence_monotonicity(
    full_strength: PermittedClaimStrength,
    reduced_strength: PermittedClaimStrength,
    *,
    full_status: Status | None = None,
    reduced_status: Status | None = None,
    full_quantifier: Quantifier | None = None,
    reduced_quantifier: Quantifier | None = None,
    artifact_id: str = "monotonicity_check",
) -> VerificationResult:
    """Verify removing evidence NEVER strengthens Status, Quantifier, Ranking, Mechanism, or Attribution."""
    violations: list[VerificationViolation] = []
    checked = [
        "ranking_monotonicity",
        "mechanism_monotonicity",
        "attribution_monotonicity",
        "status_monotonicity",
        "quantifier_monotonicity",
    ]
    if RANKING_ORDER[reduced_strength.ranking_verdict] > RANKING_ORDER[full_strength.ranking_verdict]:
        violations.append(
            VerificationViolation(
                code="FORBIDDEN_CONVERSION",
                severity="ERROR",
                detail=(
                    f"removing evidence strengthened ranking from {full_strength.ranking_verdict.value} "
                    f"to {reduced_strength.ranking_verdict.value}"
                ),
                offending_id=artifact_id,
            )
        )
    if MECHANISM_ORDER[reduced_strength.mechanism_status] > MECHANISM_ORDER[full_strength.mechanism_status]:
        violations.append(
            VerificationViolation(
                code="FORBIDDEN_CONVERSION",
                severity="ERROR",
                detail=(
                    f"removing evidence strengthened mechanism from {full_strength.mechanism_status.value} "
                    f"to {reduced_strength.mechanism_status.value}"
                ),
                offending_id=artifact_id,
            )
        )
    if ATTRIBUTION_ORDER[reduced_strength.attribution_status] > ATTRIBUTION_ORDER[full_strength.attribution_status]:
        violations.append(
            VerificationViolation(
                code="FORBIDDEN_CONVERSION",
                severity="ERROR",
                detail=(
                    f"removing evidence strengthened attribution from {full_strength.attribution_status.value} "
                    f"to {reduced_strength.attribution_status.value}"
                ),
                offending_id=artifact_id,
            )
        )
    if full_status is not None and reduced_status is not None:
        if STATUS_ORDER[reduced_status] > STATUS_ORDER[full_status]:
            violations.append(
                VerificationViolation(
                    code="FORBIDDEN_CONVERSION",
                    severity="ERROR",
                    detail=f"removing evidence strengthened status from {full_status.value} to {reduced_status.value}",
                    offending_id=artifact_id,
                )
            )
    if full_quantifier is not None and reduced_quantifier is not None:
        if QUANTIFIER_ORDER[reduced_quantifier] > QUANTIFIER_ORDER[full_quantifier]:
            violations.append(
                VerificationViolation(
                    code="FORBIDDEN_CONVERSION",
                    severity="ERROR",
                    detail=(
                        f"removing evidence strengthened quantifier from {full_quantifier.value} "
                        f"to {reduced_quantifier.value}"
                    ),
                    offending_id=artifact_id,
                )
            )

    return VerificationResult(
        verification_id=identity_digest("verify_monotonicity", artifact_id, len(violations)),
        target_artifact_id=artifact_id,
        passed=len(violations) == 0,
        violations=tuple(violations),
        checked_procedures=tuple(checked),
        repaired=False,
        abstained_sections=(),
    )


def verify_decision_arithmetic(
    *,
    score: EvaluationScore | None = None,
    regret: RegretBounds | None = None,
    human_policy: HumanPolicy | None = None,
    coverage: PolicyCoverage | None = None,
    practical_value: PracticalValue | None = None,
    expected_perspective: str | None = None,
    reply_bounds: Mapping[str, tuple[float, float]] | None = None,
    opponent_probs: Mapping[str, float] | None = None,
    tol: float = 1e-5,
) -> VerificationResult:
    """Independently re-verify Section 6 arithmetic, perspective, and probability mass."""
    violations: list[VerificationViolation] = []
    checked = [
        "eval_score_arithmetic",
        "perspective_check",
        "regret_interval_check",
        "policy_mass_integrity",
        "coverage_and_vh1_bounds",
    ]
    target_id = "decision_arithmetic"

    if score is not None:
        target_id = score.eval_type.value
        if expected_perspective is not None and score.perspective != expected_perspective:
            violations.append(
                VerificationViolation(
                    code="WRONG_PERSPECTIVE",
                    severity="ERROR",
                    detail=f"EvaluationScore perspective {score.perspective} != expected {expected_perspective}",
                    offending_id=target_id,
                )
            )
        if score.wdl is not None:
            wdl_sum = score.wdl.win_permille + score.wdl.draw_permille + score.wdl.loss_permille
            if score.wdl.perspective != score.perspective:
                violations.append(VerificationViolation(code="WRONG_PERSPECTIVE", severity="ERROR",
                    detail="WDL and parent score use different perspectives", offending_id=target_id))
            if wdl_sum != 1000:
                violations.append(
                    VerificationViolation(
                        code="ARITHMETIC_MISMATCH",
                        severity="ERROR",
                        detail=f"WDL permille sum {wdl_sum} != 1000",
                        offending_id=target_id,
                    )
                )
            expected_e = (score.wdl.win_permille + 0.5 * score.wdl.draw_permille) / 1000.0
            if score.expected_score is not None and abs(score.expected_score - expected_e) > tol:
                violations.append(
                    VerificationViolation(
                        code="ARITHMETIC_MISMATCH",
                        severity="ERROR",
                        detail=f"expected_score {score.expected_score} != WDL expected {expected_e}",
                        offending_id=target_id,
                    )
                )
        if score.eval_type == EvalType.ENGINE_TABLEBASE_ENCODING and score.cp is not None:
            violations.append(
                VerificationViolation(
                    code="EVAL_TYPE_CONFUSION",
                    severity="ERROR",
                    detail="ENGINE_TABLEBASE_ENCODING must not be presented as finite centipawns",
                    offending_id=target_id,
                )
            )

    if regret is not None:
        target_id = regret.action_id
        if regret.r_lower is not None and regret.r_upper is not None:
            if regret.r_lower > regret.r_upper + tol:
                violations.append(
                    VerificationViolation(
                        code="ARITHMETIC_MISMATCH",
                        severity="ERROR",
                        detail=f"r_lower ({regret.r_lower}) > r_upper ({regret.r_upper})",
                        offending_id=regret.action_id,
                    )
                )
            if regret.r_lower < -tol or regret.r_upper > 1.0 + tol:
                violations.append(
                    VerificationViolation(
                        code="ARITHMETIC_MISMATCH",
                        severity="ERROR",
                        detail="regret bounds outside [0.0, 1.0]",
                        offending_id=regret.action_id,
                    )
                )

    if human_policy is not None and human_policy.status == "AVAILABLE":
        target_id = human_policy.policy_id
        mass = sum(human_policy.raw_legal_probs.values())
        if abs(mass - 1.0) > 1e-6:
            violations.append(
                VerificationViolation(
                    code="PROB_MASS_ERROR",
                    severity="ERROR",
                    detail=f"HumanPolicy probability sum {mass:.8f} deviates from 1.0",
                    offending_id=human_policy.policy_id,
                )
            )
        for mv, p in human_policy.raw_legal_probs.items():
            if not math.isfinite(p) or p < 0.0 or p > 1.0 + 1e-9:
                violations.append(
                    VerificationViolation(
                        code="PROB_MASS_ERROR",
                        severity="ERROR",
                        detail=f"invalid probability {p} for move {mv}",
                        offending_id=human_policy.policy_id,
                    )
                )
                break

    if coverage is not None:
        cov_sum = coverage.mass_acceptable + coverage.mass_unacceptable + coverage.mass_unclassified
        if abs(cov_sum - 1.0) > 1e-5:
            violations.append(
                VerificationViolation(
                    code="PROB_MASS_ERROR",
                    severity="ERROR",
                    detail=f"PolicyCoverage partition mass {cov_sum:.8f} != 1.0",
                    offending_id=coverage.reference_action_id,
                )
            )
        if abs(coverage.f_good_lower - coverage.mass_acceptable) > tol:
            violations.append(
                VerificationViolation(
                    code="ARITHMETIC_MISMATCH",
                    severity="ERROR",
                    detail="f_good_lower != mass_acceptable",
                    offending_id=coverage.reference_action_id,
                )
            )
        expected_upper = min(1.0, coverage.mass_acceptable + coverage.mass_unclassified)
        if abs(coverage.f_good_upper - expected_upper) > tol:
            violations.append(
                VerificationViolation(
                    code="ARITHMETIC_MISMATCH",
                    severity="ERROR",
                    detail="f_good_upper != mass_acceptable + mass_unclassified",
                    offending_id=coverage.reference_action_id,
                )
            )

    if practical_value is not None:
        if practical_value.adversarial_safety_certified:
            violations.append(
                VerificationViolation(
                    code="FORBIDDEN_CONVERSION",
                    severity="ERROR",
                    detail="PracticalValue cannot set adversarial_safety_certified=True",
                    offending_id=practical_value.action_id,
                )
            )
        if practical_value.v_h1_lower > practical_value.v_h1_upper + tol:
            violations.append(
                VerificationViolation(
                    code="ARITHMETIC_MISMATCH",
                    severity="ERROR",
                    detail="v_h1_lower > v_h1_upper",
                    offending_id=practical_value.action_id,
                )
            )
        # Width includes uncertainty inside retained branches as well as omitted mass.
        eps = practical_value.omitted_probability_mass
        bad = (practical_value.v_h1_upper - practical_value.v_h1_lower < eps - tol
               or practical_value.v_h1_lower > 1 - eps + tol)
        if reply_bounds is not None or opponent_probs is not None:
            if (reply_bounds is None or opponent_probs is None
                    or not reply_bounds.keys() <= opponent_probs.keys()
                    or len(reply_bounds) != practical_value.retained_reply_count
                    or any(not 0 <= p <= 1 for p in opponent_probs.values())
                    or abs(sum(opponent_probs.values()) - 1) > tol
                    or any(not 0 <= lo <= hi <= 1 for lo, hi in reply_bounds.values())):
                bad = True
            else:
                missing = 1 - sum(opponent_probs[m] for m in reply_bounds)
                lower = sum(opponent_probs[m] * b[0] for m, b in reply_bounds.items())
                upper = sum(opponent_probs[m] * b[1] for m, b in reply_bounds.items()) + missing
                bad |= max(abs(eps - missing), abs(lower - practical_value.v_h1_lower),
                           abs(upper - practical_value.v_h1_upper)) > tol
        if bad:
            violations.append(
                VerificationViolation(
                    code="ARITHMETIC_MISMATCH",
                    severity="ERROR",
                    detail="Practical interval inconsistent with retained and omitted probability mass",
                    offending_id=practical_value.action_id,
                )
            )

    return VerificationResult(
        verification_id=identity_digest("verify_arithmetic", target_id, len(violations)),
        target_artifact_id=target_id,
        passed=len(violations) == 0,
        violations=tuple(violations),
        checked_procedures=tuple(checked),
        repaired=False,
        abstained_sections=(),
    )


def verify_evidence_dag(
    facts: Sequence[EvidenceFact],
    relations: Sequence[EvidenceRelationship],
    *,
    artifact_id: str = "evidence_dag",
) -> VerificationResult:
    """Independently verify evidence graph acyclicity (Kahn's algorithm) and endpoint validity."""
    violations: list[VerificationViolation] = []
    checked = ["fact_endpoint_existence", "dag_acyclicity_check"]
    fact_ids = {f.fact_id for f in facts}
    adj: dict[str, list[str]] = {fid: [] for fid in fact_ids}
    indegree: dict[str, int] = {fid: 0 for fid in fact_ids}

    for rel in relations:
        if rel.from_fact_id not in fact_ids or rel.to_fact_id not in fact_ids:
            violations.append(
                VerificationViolation(
                    code="STALE_CLAIM_ID",
                    severity="ERROR",
                    detail=f"relation {rel.relation_id} references unknown fact endpoint",
                    offending_id=rel.relation_id,
                )
            )
            continue
        if rel.from_fact_id == rel.to_fact_id:
            violations.append(
                VerificationViolation(
                    code="CIRCULAR_JUSTIFICATION",
                    severity="ERROR",
                    detail=f"self-loop on fact {rel.from_fact_id}",
                    offending_id=rel.relation_id,
                )
            )
            continue
        adj[rel.from_fact_id].append(rel.to_fact_id)
        indegree[rel.to_fact_id] += 1

    queue = sorted(fid for fid, deg in indegree.items() if deg == 0)
    visited = 0
    while queue:
        cur = queue.pop(0)
        visited += 1
        for nxt in adj[cur]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                queue.append(nxt)

    if visited != len(fact_ids):
        violations.append(
            VerificationViolation(
                code="CIRCULAR_JUSTIFICATION",
                severity="ERROR",
                detail="evidence dependency graph contains a directed cycle",
                offending_id=artifact_id,
            )
        )

    return VerificationResult(
        verification_id=identity_digest("verify_dag", artifact_id, len(violations)),
        target_artifact_id=artifact_id,
        passed=len(violations) == 0,
        violations=tuple(violations),
        checked_procedures=tuple(checked),
        repaired=False,
        abstained_sections=(),
    )


def _allows_mate(board: chess.Board) -> bool:
    for move in list(board.legal_moves):
        board.push(move)
        mate = board.is_checkmate()
        board.pop()
        if mate:
            return True
    return False


def _terminal_utility(child: chess.Board) -> float | None:
    """Exact utility to the side which just played. Claims are optional."""
    outcome = child.outcome(claim_draw=False)
    if outcome is None:
        return None
    if outcome.winner is None:
        return .5
    return float(outcome.winner != child.turn)


def _proven_child_utility(child: chess.Board) -> float | None:
    """Exact utility to the side which just played, including immediate opponent mate-in-1 loss."""
    terminal = _terminal_utility(child)
    if terminal is not None:
        return terminal
    if _allows_mate(child):
        return 0.0
    return None


def _absolute_pin_witnesses(board: chess.Board, defender_color: chess.Color) -> set[tuple[str, str]]:
    """Return all (pinned_sq, king_sq) witnesses for defender_color per concepts_registry.yaml."""
    king_sq = board.king(defender_color)
    if king_sq is None:
        return set()
    king_name = chess.square_name(king_sq)
    witnesses: set[tuple[str, str]] = set()
    for square, piece in board.piece_map().items():
        if piece.color == defender_color and piece.piece_type != chess.KING and board.is_pinned(defender_color, square):
            witnesses.add((chess.square_name(square), king_name))
    return witnesses


def _double_attack_targets_for_actor(
    board: chess.Board,
    attacker_color: chess.Color,
    actor_sq: chess.Square,
) -> frozenset[str]:
    """Return registry-defined double-attack targets: enemy king, non-pawns (defended or not), or undefended pawns."""
    piece = board.piece_at(actor_sq)
    if piece is None or piece.color != attacker_color:
        return frozenset()
    defender_color = not attacker_color
    targets: set[str] = set()
    for target_sq in board.attacks(actor_sq):
        target_piece = board.piece_at(target_sq)
        if target_piece is None or target_piece.color != defender_color:
            continue
        if target_piece.piece_type != chess.PAWN or not board.is_attacked_by(defender_color, target_sq):
            targets.add(chess.square_name(target_sq))
    return frozenset(targets)


def _verify_bound_geometric_fact(board: chess.Board, fact: EvidenceFact) -> bool:
    """Verify an absolute_pin or double_attack fact with bound actor & target squares on `board`."""
    defender = board.turn
    attacker = not board.turn
    if fact.predicate == "absolute_pin":
        if len(fact.squares) != 2:
            return False
        pinned_name, king_name = fact.squares
        if (pinned_name, king_name) not in _absolute_pin_witnesses(board, defender):
            return False
        if fact.pieces:
            try:
                pinned_piece = board.piece_at(chess.parse_square(pinned_name))
            except ValueError:
                return False
            if pinned_piece is None or len(fact.pieces) != 1 or fact.pieces[0].upper() != pinned_piece.symbol().upper():
                return False
        return True
    if fact.predicate == "double_attack":
        if len(fact.squares) < 3:
            return False
        actor_name = fact.squares[0]
        target_names = fact.squares[1:]
        if len(set(target_names)) != len(target_names) or len(target_names) < 2 or actor_name in target_names:
            return False
        try:
            actor_sq = chess.parse_square(actor_name)
            for target_name in target_names:
                chess.parse_square(target_name)
        except ValueError:
            return False
        actor_piece = board.piece_at(actor_sq)
        if actor_piece is None or actor_piece.color != attacker:
            return False
        if fact.pieces and (len(fact.pieces) != 1 or fact.pieces[0].upper() != actor_piece.symbol().upper()):
            return False
        actual_targets = _double_attack_targets_for_actor(board, attacker, actor_sq)
        return set(target_names) <= actual_targets
    return False


def _verify_new_geometric_contrast(
    root_board: chess.Board,
    board_a: chess.Board,
    board_b: chess.Board,
    fact: EvidenceFact,
) -> bool:
    """Verify that the bound geometric witness in `fact` is newly created by A (absent at root) and absent in B."""
    if not _verify_bound_geometric_fact(board_a, fact):
        return False
    mover = root_board.turn
    defender = not mover
    if fact.predicate == "absolute_pin":
        witness = (fact.squares[0], fact.squares[1])
        root_pins = _absolute_pin_witnesses(root_board, defender)
        b_pins = _absolute_pin_witnesses(board_b, defender)
        return witness not in root_pins and witness not in b_pins
    if fact.predicate == "double_attack":
        actor_name = fact.squares[0]
        target_set = frozenset(fact.squares[1:])
        actor_sq = chess.parse_square(actor_name)
        actor_a = board_a.piece_at(actor_sq)
        if actor_a is None:
            return False
        # Reject preserved double attack (same piece type on actor_sq already attacked these targets at root)
        root_piece = root_board.piece_at(actor_sq)
        if (
            root_piece is not None
            and root_piece.color == mover
            and root_piece.piece_type == actor_a.piece_type
            and target_set <= _double_attack_targets_for_actor(root_board, mover, actor_sq)
        ):
            return False
        # Reject non-contrasting double attack (same witness also holds in B)
        b_piece = board_b.piece_at(actor_sq)
        if (
            b_piece is not None
            and b_piece.color == mover
            and b_piece.piece_type == actor_a.piece_type
            and target_set <= _double_attack_targets_for_actor(board_b, mover, actor_sq)
        ):
            return False
        return True
    return False


def _paired_preference(history, cert, searches, stability):
    from chess_coach.config import load_settings
    cfg = load_settings().thresholds
    if (len(searches) != 4 or len(set(cert.engine_search_ids)) != 4
            or set(cert.engine_search_ids) != {s.search_id for s in searches}
            or stability is None or stability.stability_class != StabilityClass.SEARCH_PREFERRED
            or not stability.ranking_stable or not stability.signed_gap_stable
            or not stability.outcome_stable):
        return False
    gaps = []
    phase_budgets: dict[int, int] = {}
    confirmation = 5 if any(s.phase == 5 for s in searches) else 4
    for phase in (3, confirmation):
        pair = [s for s in searches if s.phase == phase]
        if len(pair) != 2 or pair[0].node_budget <= 0 or pair[0].node_budget != pair[1].node_budget:
            return False
        phase_budgets[phase] = pair[0].node_budget
        values = {}
        for s in pair:
            if (s.status != "COMPLETE" or s.nodes_searched <= 0
                    or s.root_history_id != history.history_id
                    or s.root_position_id != history.current_position.position_id
                    or len(s.lines) != 1 or not s.lines[0].moves_uci or s.multipv_requested != 1
                    or s.engine_config != searches[0].engine_config
                    or s.lines[0].moves_uci[0] != s.restricted_root_move):
                return False
            line = s.lines[0]
            _, errors = _fresh_board_replay(history.starting_fen, history.moves_uci + line.moves_uci)
            ev = line.evaluation
            if (errors or ev.bound_type != "EXACT" or ev.expected_score is None
                    or ev.evidence_tag.source != Source.STOCKFISH_SEARCH
                    or not verify_decision_arithmetic(score=ev, expected_perspective="DECISION_MAKER").passed):
                return False
            values["play:" + s.restricted_root_move] = ev.expected_score
        if set(values) != {cert.candidate_A, cert.candidate_B}:
            return False
        gaps.append(values[cert.candidate_A] - values[cert.candidate_B])
    if phase_budgets[confirmation] <= phase_budgets[3]:
        return False
    drift = abs(gaps[1] - gaps[0])
    if stability.budget_sensitivity_delta_e is None or abs(stability.budget_sensitivity_delta_e - drift) >= 1e-9:
        return False
    return (min(gaps) > cfg.practical_tolerance_e
            and drift <= cfg.max_confirmation_gap_drift_e
            and stability.direct_gap_to_ref_e is not None and abs(stability.direct_gap_to_ref_e - gaps[1]) < 1e-9)


def verify_explanation_certificate(
    root_history: PositionHistory,
    certificate: ExplanationCertificate,
    *,
    facts: Sequence[EvidenceFact] = (),
    relations: Sequence[EvidenceRelationship] = (),
    branches: Sequence[AnalysisBranch] = (),
    proofs: Sequence[ProofCertificate] = (),
    searches: Sequence[SearchResult] = (),
    stability: SearchStability | None = None,
) -> VerificationResult:
    """Full independent verification of an ExplanationCertificate and its backing artifacts."""
    if (certificate.proposed_mechanism.startswith("education:") and not
            (relations or branches or proofs or searches or stability is not None)):
        # M7 numeric concept recognition is a separate, deliberately weaker
        # certificate scope. All ordinary M5/M6 publication checks stay intact.
        from .education import verify_education_certificate
        return verify_education_certificate(root_history, certificate, tuple(facts))
    violations: list[VerificationViolation] = []
    checked = [
        "root_history_replay",
        "certificate_identity_check",
        "branch_fresh_replays",
        "proof_independent_checks",
        "evidence_dag_check",
        "forbidden_conversions_check",
    ]

    hist_res = verify_position_history(root_history)
    violations.extend(hist_res.violations)

    if certificate.history_id != root_history.history_id:
        violations.append(
            VerificationViolation(
                code="HISTORY_MISMATCH",
                severity="ERROR",
                detail="certificate history_id does not match root_history",
                offending_id=certificate.certificate_id,
            )
        )
    if certificate.root_position_id != root_history.current_position.position_id:
        violations.append(
            VerificationViolation(
                code="BRANCH_SWAP",
                severity="ERROR",
                detail="certificate root_position_id does not match root_history",
                offending_id=certificate.certificate_id,
            )
        )

    required = set(certificate.supporting_fact_ids + certificate.distinguishing_fact_ids)
    supplied = {f.fact_id for f in facts}
    search_ids = {s.search_id for s in searches if s.root_history_id == root_history.history_id
                  and s.root_position_id == certificate.root_position_id
                  and s.status == "COMPLETE" and s.lines and s.nodes_searched > 0}
    ranked = certificate.permitted_claim_strength.ranking_verdict
    independently_matched_searches = (
        ranked == RankingVerdict.STABLE_SEARCH_PREFERENCE
        and _paired_preference(root_history, certificate, searches, stability)
    )
    if (not required or not required <= supplied or len(supplied) != len(facts)
            or len({b.branch_id for b in branches}) != len(branches)
            or len({p.proof_id for p in proofs}) != len(proofs)
            or len(set(certificate.proof_ids)) != len(certificate.proof_ids)
            or not set(certificate.supporting_variation_ids) <= {b.branch_id for b in branches}
            or not set(certificate.proof_ids) <= {p.proof_id for p in proofs}
            or not set(certificate.engine_search_ids) <= search_ids
            or (ranked == RankingVerdict.STABLE_SEARCH_PREFERENCE
                and (not certificate.engine_search_ids or stability is None
                     or not stability.ranking_stable or stability.decision_id != certificate.decision_id))
            or (ranked == RankingVerdict.PROVEN_OUTCOME_DIFFERENCE and not certificate.proof_ids)
            or any(f.history_id != root_history.history_id or f.position_id != certificate.root_position_id
                   or f.decision_id != certificate.decision_id or f.ply != root_history.ply_index
                   or f.verification_state in (Status.UNKNOWN, Status.REFUTED, Status.HYPOTHESIZED)
                   for f in facts)):
        violations.append(VerificationViolation(code="STALE_CLAIM_ID", severity="ERROR",
            detail="Missing, unrelated or unverified certificate support", offending_id=certificate.certificate_id))
    def reject(ident, message):
        violations.append(VerificationViolation(code="FORBIDDEN_CONVERSION", severity="ERROR",
                                                detail=message, offending_id=ident))

    root_board, root_replay_errors = _fresh_board_replay(root_history.starting_fen, root_history.moves_uci)
    if root_replay_errors or root_board is None:
        violations.extend(root_replay_errors)
        reject(certificate.certificate_id, "Cannot replay root board for certificate verification")

    children = {}
    for candidate in (certificate.candidate_A, certificate.candidate_B):
        if not candidate.startswith("play:"):
            reject(candidate, "No replay predicate for this action")
            continue
        child, errors = _fresh_board_replay(root_history.starting_fen, root_history.moves_uci + (candidate[5:],))
        violations.extend(errors)
        if child is not None:
            children[candidate] = child
    if len(children) != 2 or root_board is None:
        reject(certificate.certificate_id, "A comparison requires two distinct legal actions")
    else:
        a, b = children[certificate.candidate_A], children[certificate.candidate_B]
        utility_a, utility_b = _proven_child_utility(a), _proven_child_utility(b)
        if utility_a is None and any(
            p.proof_id in certificate.proof_ids
            and p.verdict == ProofVerdict.PROVED
            and p.proving_side == root_history.current_position.turn
            and p.proof_tree_nodes.get("root", {}).get("witness_move_uci") == certificate.candidate_A[5:]
            and verify_proof_certificate(root_history, p).passed
            for p in proofs
        ):
            utility_a = 1.0
        if ranked == RankingVerdict.PROVEN_OUTCOME_DIFFERENCE and (
                utility_a is None or utility_b is None or utility_a <= utility_b):
            reject(certificate.certificate_id, "A proof for A alone cannot rank B")
        if ranked == RankingVerdict.STABLE_SEARCH_PREFERENCE and not independently_matched_searches:
            reject(certificate.certificate_id, "Preference lacks two independently replayed matched rounds")
        strength = certificate.permitted_claim_strength
        predicates = {f.predicate for f in facts if f.fact_id in required}
        if strength.mechanism_status != MechanismStatus.UNESTABLISHED:
            matching_a_facts = [
                f for f in facts
                if f.fact_id in required
                and f.predicate == certificate.proposed_mechanism
                and f.moves_uci == (certificate.candidate_A[5:],)
            ]
            mechanisms = {
                "mate_in_one_threat": a.is_checkmate() and not b.is_checkmate(),
                "checking_move": a.is_check() and not b.is_check(),
                "prevents_mate_in_one": not a.is_game_over() and not _allows_mate(a) and _allows_mate(b),
            }
            for geometric in ("absolute_pin", "double_attack"):
                mechanisms[geometric] = bool(matching_a_facts) and all(
                    _verify_new_geometric_contrast(root_board, a, b, f) for f in matching_a_facts
                )
            if certificate.proposed_mechanism in CONCEPT_OF:
                moves = tuple(chess.Move.from_uci(c[5:]) for c in (certificate.candidate_A, certificate.candidate_B))
                mechanisms[certificate.proposed_mechanism] = bool(matching_a_facts) and all(
                    verify_concept_contrast(root_board, *moves, f) for f in matching_a_facts
                )
            if (not mechanisms.get(certificate.proposed_mechanism)
                    or certificate.proposed_mechanism not in predicates
                    or certificate.target_predicate != certificate.proposed_mechanism
                    or not matching_a_facts):
                reject(certificate.certificate_id, "Mechanism lacks a replayed contrast")
        if strength.attribution_status == AttributionStatus.SUPPORTED_CONTRIBUTING_MECHANISM and (
                certificate.proposed_mechanism != "prevents_mate_in_one"
                or not {"prevents_mate_in_one", "allows_mate_in_one"} <= predicates
                or certificate.counterexamples_found or ranked != RankingVerdict.STABLE_SEARCH_PREFERENCE):
            reject(certificate.certificate_id, "No verified causal contrast")
    referenced = {branch.branch_id: branch for branch in branches
                  if branch.branch_id in certificate.supporting_variation_ids
                  and branch.decision_id == certificate.decision_id}
    if not set(certificate.supporting_variation_ids) <= referenced.keys():
        reject(certificate.certificate_id, "Branch belongs to a different decision")
    for fact in facts:
        board = children.get("play:" + fact.moves_uci[0]) if fact.moves_uci else None
        if len(fact.moves_uci) > 1:
            variation = referenced.get(fact.branch_id)
            if (board is None or variation is None
                    or fact.evidence_tag.scope != Scope.SPECIFIC_CONTINUATION
                    or fact.moves_uci != (variation.root_action.move_uci, *variation.continuation_uci)
                    or fact.predicate not in {"checking_move", "stalemate", "line_ends_in_mate",
                                              "absolute_pin", "double_attack"}):
                reject(fact.fact_id, "Conditional observation lacks its exact verified branch")
                continue
            board, errors = _fresh_board_replay(root_history.starting_fen, root_history.moves_uci + fact.moves_uci)
            violations.extend(errors)
        if (board is None or fact.perspective not in ("DECISION_MAKER", root_history.current_position.turn)
                or fact.evidence_tag.source != Source.CHESS_RULES or fact.evidence_tag.status != Status.VERIFIED
                or fact.verification_state != Status.VERIFIED or fact.numeric_value is not None or fact.unit
                or fact.evidence_tag.quantifier != Quantifier.EXISTS
                or not {"legal_move": lambda: True, "mate_in_one_threat": board.is_checkmate,
                        "checking_move": board.is_check, "stalemate": board.is_stalemate,
                        "line_ends_in_mate": board.is_checkmate,
                        "absolute_pin": lambda: _verify_bound_geometric_fact(board, fact),
                        "double_attack": lambda: _verify_bound_geometric_fact(board, fact),
                        "prevents_mate_in_one": lambda: not board.is_game_over() and not _allows_mate(board),
                        "allows_mate_in_one": lambda: _allows_mate(board)}.get(
                            fact.predicate, lambda: root_board is not None and len(fact.moves_uci) == 1
                            and verify_concept_fact(root_board, chess.Move.from_uci(fact.moves_uci[0]), fact))()):
            reject(fact.fact_id, "No independent support for this board predicate")
    for br in branches:
        br_res = verify_analysis_branch(root_history, br)
        violations.extend(br_res.violations)

    proofs_by_id: dict[str, ProofCertificate] = {}
    for proof in proofs:
        if (proof.root_history_id != root_history.history_id
                or proof.root_position_id != certificate.root_position_id
                or proof.target_predicate != f"forced_checkmate_within({proof.proving_side}, {proof.horizon_plies})"
                or proof.proving_side != root_history.current_position.turn
                or proof.verdict != ProofVerdict.PROVED or proof.proof_id not in certificate.proof_ids
                or proof.proof_tree_nodes.get("root", {}).get("witness_move_uci") != certificate.candidate_A[5:]):
            reject(proof.proof_id, "Unbound proof target or witness")
        p_res = verify_proof_certificate(root_history, proof)
        if p_res.passed:
            proofs_by_id[proof.proof_id] = proof
        violations.extend(p_res.violations)

    if facts or relations:
        dag_res = verify_evidence_dag(facts, relations, artifact_id=certificate.certificate_id)
        violations.extend(dag_res.violations)

    from .causal import replayed_rule_link

    checked_relations = frozenset(
        relation.relation_id for relation in relations if replayed_rule_link(root_history, relation, tuple(facts))
    )
    if independently_matched_searches:
        prevention = {
            fact.fact_id for fact in facts if fact.predicate == "prevents_mate_in_one"
            and fact.moves_uci == (certificate.candidate_A.removeprefix("play:"),)
        }
        opposing = {
            fact.fact_id for fact in facts if fact.predicate == "allows_mate_in_one"
            and fact.moves_uci == (certificate.candidate_B.removeprefix("play:"),)
        }
        checked_relations |= frozenset(
            relation.relation_id for relation in relations
            if relation.explanatory_relation == ExplanatoryRelation.SEARCH_SUPPORTED_MECHANISM
            and relation.supporting_certificate_id == certificate.certificate_id
            and {relation.from_fact_id, relation.to_fact_id} <= prevention | opposing
            and bool({relation.from_fact_id, relation.to_fact_id} & prevention)
            and bool({relation.from_fact_id, relation.to_fact_id} & opposing)
            and replayed_rule_link(root_history, relation.model_copy(update={
                "explanatory_relation": ExplanatoryRelation.RESOURCE_PREVENTED,
                "from_fact_id": relation.from_fact_id if relation.from_fact_id in opposing else relation.to_fact_id,
                "to_fact_id": relation.from_fact_id if relation.from_fact_id in prevention else relation.to_fact_id,
            }), tuple(facts))
        )
    fc_res = verify_forbidden_conversions(
        facts=facts,
        relations=relations,
        certificate=certificate,
        proofs_by_id=proofs_by_id,
        stability=stability,
        checked_relation_ids=checked_relations,
    )
    violations.extend(fc_res.violations)

    return VerificationResult(
        verification_id=identity_digest("verify_cert", certificate.certificate_id, [v.model_dump(mode="json") for v in violations]),
        target_artifact_id=certificate.certificate_id,
        passed=len(violations) == 0,
        violations=tuple(violations),
        checked_procedures=tuple(checked),
        repaired=False,
        abstained_sections=(),
    )


from .causal import verify_causal_link
from .objective import ObjectiveClaim, ObjectiveVerification, verify_objective_claim


__all__ = [
    "ObjectiveClaim",
    "ObjectiveVerification",
    "verify_causal_link",
    "verify_objective_claim",
    "ATTRIBUTION_ORDER",
    "MECHANISM_ORDER",
    "QUANTIFIER_ORDER",
    "RANKING_ORDER",
    "STATUS_ORDER",
    "verify_analysis_branch",
    "verify_decision_arithmetic",
    "verify_evidence_dag",
    "verify_evidence_monotonicity",
    "verify_explanation_certificate",
    "verify_forbidden_conversions",
    "verify_legality_matrix",
    "verify_position_history",
]
