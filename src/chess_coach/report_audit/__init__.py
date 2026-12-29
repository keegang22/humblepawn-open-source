"""25. Independent clause-to-evidence final report auditor (REQ-030).

Audits every published factual clause in a rendered coaching draft before sealing CoachingReport:
- Verifies every clause maps to a current ApprovedClaim with matching dependency_fingerprint
  (`STALE_CLAIM_ID` otherwise).
- Enforces mind-reading phrase lint (`FORBIDDEN_INTENTION_PHRASE`) blocking `"You forgot..."`,
  `"You thought..."`, `"You intended..."`, `"Stockfish thinks..."` unless explicitly citing
  a verified `PLAYER_SELF_REPORT` claim.
- Blocks unauthorized causal joiners (`because`, `therefore`, `causes`, `forces`, `only move`)
  with `UNSUPPORTED_CAUSAL_WORDING` unless authorized on the backing ApprovedClaim.
- Blocks false mate / shortest-mate wording without a backing proof claim (`FORBIDDEN_CONVERSION`).
- Verifies any UCI move tokens cited in prose against the backing ApprovedClaim's verified slots
  or fresh board legality (`ILLEGAL_MOVE`).
- Performs at most ONE deterministic repair pass pruning offending clauses and applying
  section-level abstention before returning the sealed CoachingReport.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any, Literal

import chess

from chess_coach.contracts.chess_domain import PositionHistory, identity_digest
from chess_coach.contracts.communication import (
    ApprovedClaim,
    CoachingReport,
    ExplanationPlan,
    VerificationResult,
    VerificationViolation,
)
from chess_coach.renderer import RenderedDraft, render_explanation_plan
from chess_coach.verify import verify_position_history

_MIND_READING_RE = re.compile(
    r"\b(?:you\s+forgot|you\s+thought|you\s+intended|you\s+assumed|you\s+wanted|"
    r"stockfish\s+thinks|the\s+engine\s+thinks|engine\s+wants)\b",
    re.IGNORECASE,
)

_CAUSAL_WORD_PATTERNS: dict[str, re.Pattern[str]] = {
    "because": re.compile(r"\bbecause\b", re.IGNORECASE),
    "therefore": re.compile(r"\btherefore\b", re.IGNORECASE),
    "causes": re.compile(r"\bcauses?\b", re.IGNORECASE),
    "forces": re.compile(r"\bforces?\b", re.IGNORECASE),
    "only": re.compile(r"\bonly\b", re.IGNORECASE),
}

_MATE_CLAIM_RE = re.compile(r"\b(?:forced\s+checkmate|forces\s+checkmate|forced\s+mate|shortest\s+mate)\b", re.IGNORECASE)
_SHORTEST_MATE_RE = re.compile(r"\bshortest\s+mate\b", re.IGNORECASE)
_UCI_TOKEN_RE = re.compile(r"\b([a-h][1-8][a-h][1-8][qrbn]?)\b")


def _audit_single_clause(
    clause_text: str,
    claim_id: str,
    *,
    claims_by_id: Mapping[str, ApprovedClaim],
    expected_fingerprint: str | None,
    root_board: chess.Board | None,
    clause_id: str,
) -> list[VerificationViolation]:
    violations: list[VerificationViolation] = []
    claim = claims_by_id.get(claim_id)
    if claim is None:
        violations.append(
            VerificationViolation(
                code="STALE_CLAIM_ID",
                severity="ERROR",
                detail=f"clause {clause_id} references unknown or stale claim_id {claim_id!r}",
                offending_id=clause_id,
            )
        )
        return violations

    if expected_fingerprint is not None and claim.dependency_fingerprint != expected_fingerprint:
        violations.append(
            VerificationViolation(
                code="STALE_CLAIM_ID",
                severity="ERROR",
                detail=f"clause {clause_id} claim {claim_id!r} has stale dependency_fingerprint",
                offending_id=clause_id,
            )
        )

    # 1. Mind-reading / personification lint (allowed ONLY for verified PLAYER_SELF_REPORT)
    is_self_report = (
        claim.template_key == "player_self_report_observation"
        and str(claim.slot_values.get("source", "")) == "PLAYER_SELF_REPORT"
    )
    if _MIND_READING_RE.search(clause_text) and not is_self_report:
        violations.append(
            VerificationViolation(
                code="FORBIDDEN_INTENTION_PHRASE",
                severity="ERROR",
                detail=f"clause {clause_id} contains prohibited mind-reading or engine-personification wording",
                offending_id=clause_id,
            )
        )

    # 2. Unauthorized causal joiner lint
    authorized_conn = {c.lower() for c in claim.authorized_connectives}
    for conn_key, pattern in _CAUSAL_WORD_PATTERNS.items():
        if pattern.search(clause_text) and conn_key not in authorized_conn:
            violations.append(
                VerificationViolation(
                    code="UNSUPPORTED_CAUSAL_WORDING",
                    severity="ERROR",
                    detail=f"clause {clause_id} uses unauthorized causal wording ({conn_key!r})",
                    offending_id=clause_id,
                )
            )

    # 3. False forced-mate / shortest-mate claim check
    if _MATE_CLAIM_RE.search(clause_text):
        if claim.template_key not in ("exact_bounded_proof", "exact_bounded_shortest_mate"):
            violations.append(
                VerificationViolation(
                    code="FORBIDDEN_CONVERSION",
                    severity="ERROR",
                    detail=f"clause {clause_id} asserts forced mate without a verified proof claim",
                    offending_id=clause_id,
                )
            )
        elif _SHORTEST_MATE_RE.search(clause_text) and claim.template_key != "exact_bounded_shortest_mate":
            violations.append(
                VerificationViolation(
                    code="FORBIDDEN_CONVERSION",
                    severity="ERROR",
                    detail=f"clause {clause_id} asserts shortest mate without minimality_proven=True",
                    offending_id=clause_id,
                )
            )

    # 4. Fabricated / illegal UCI move check against root_board and claim slot tokens
    if root_board is not None:
        allowed_slot_moves: set[str] = set()
        for val in claim.slot_values.values():
            for match in _UCI_TOKEN_RE.findall(str(val)):
                allowed_slot_moves.add(match)
        legal_root_ucis = {m.uci() for m in root_board.legal_moves}
        if claim.template_key == "observable_board_fact":
            replay = root_board.copy()
            line = str(claim.slot_values.get("moves", "")).split(",")
            legal_root_ucis = set()
            for token in line:
                if token not in {m.uci() for m in replay.legal_moves} or replay.is_game_over():
                    violations.append(VerificationViolation(code="ILLEGAL_MOVE", severity="ERROR",
                        detail="Invalid board-fact continuation", offending_id=clause_id))
                    break
                replay.push_uci(token)
                legal_root_ucis.add(token)
        elif claim.template_key in {
            "branch_move_legality", "verified_rule_relationship", "exact_outcome", "search_observation",
        }:
            # The live publication audit reconstructs the typed branch and
            # checks the full sentence, including moves described as illegal.
            legal_root_ucis = allowed_slot_moves
        for tok in _UCI_TOKEN_RE.findall(clause_text):
            if tok not in allowed_slot_moves or tok not in legal_root_ucis:
                violations.append(
                    VerificationViolation(
                        code="ILLEGAL_MOVE",
                        severity="ERROR",
                        detail=f"clause {clause_id} cites unverified or illegal move token {tok!r}",
                        offending_id=clause_id,
                    )
                )

    return violations


def audit_and_seal_report(
    *,
    draft: RenderedDraft,
    plan: ExplanationPlan,
    approved_claims: Sequence[ApprovedClaim],
    decision_id: str,
    selection_provider: Literal["deterministic", "openai", "gemini"],
    severity_breakdown: Mapping[str, Any] | None = None,
    exercises: Sequence[Mapping[str, Any]] = (),
    capabilities_used: Mapping[str, str] | None = None,
    root_history: PositionHistory | None = None,
    expected_fingerprint: str | None = None,
    allow_repair: bool = True,
    complete: bool = False,
) -> CoachingReport:
    """Audit every clause against ApprovedClaims, run <= 1 deterministic repair pass, and seal CoachingReport."""
    claims_by_id = {c.claim_id: c for c in approved_claims}
    root_board: chess.Board | None = None
    if root_history is not None:
        try:
            replay = chess.Board(root_history.starting_fen)
            if not replay.is_valid() or not verify_position_history(root_history).passed:
                raise ValueError("invalid starting board")
            for uci in root_history.moves_uci:
                move = chess.Move.from_uci(uci)
                if not replay.is_legal(move):
                    raise ValueError("illegal history move")
                replay.push(move)
            root_board = replay
        except ValueError:
            root_board = None

    checked_procedures = (
        "clause_to_claim_trace_check",
        "dependency_fingerprint_check",
        "mind_reading_phrase_lint",
        "causal_connective_authorization_check",
        "mate_proof_backing_check",
        "fresh_board_move_token_check",
    )
    if complete:
        checked_procedures += ("live_graph_reconstruction", "request_bound_plan_rebuild", "severity_regret_agreement")

    all_violations: list[VerificationViolation] = []
    clean_sections: list[dict[str, Any]] = []
    clean_traces: list[dict[str, Any]] = []
    abstained_sections: list[str] = list(draft.abstained_sections)
    repaired = False

    canonical = render_explanation_plan(plan, approved_claims, style_id=draft.style_id,
                                        detail_level=draft.detail_level, complete=complete)
    approved_ids = [claim.claim_id for claim in approved_claims]
    requested = plan.ordered_claim_ids
    if (draft != canonical or not requested or len(set(requested)) != len(requested)
            or len(set(approved_ids)) != len(approved_ids)
            or not set(requested).issubset(approved_ids)):
        all_violations.append(VerificationViolation(
            code="STALE_CLAIM_ID", severity="ERROR", offending_id=plan.plan_id,
            detail="Draft or claim set does not match the complete selected plan",
        ))
    expected = {(r["section"], r["claim_id"], r["text"]): r for r in canonical.clause_traces}
    trace_counts = Counter(tr.get("clause_id") for tr in draft.clause_traces)
    clause_counts = Counter(c.get("clause_id") for s in draft.sections for c in s.get("clauses", ()))
    traces_by_clause = {t.get("clause_id"): dict(t) for t in draft.clause_traces}
    seen_wording = set()
    if root_board is None:
        all_violations.append(VerificationViolation(code="ILLEGAL_MOVE", severity="ERROR",
            offending_id=plan.plan_id, detail="Missing or invalid replay history"))
    if plan.plan_id != draft.plan_id or (expected and not clause_counts):
        all_violations.append(VerificationViolation(code="STALE_CLAIM_ID", severity="ERROR",
            offending_id=plan.plan_id, detail="Draft lacks the selected plan or its clauses"))
    if trace_counts.keys() - clause_counts.keys():
        all_violations.append(VerificationViolation(code="STALE_CLAIM_ID", severity="ERROR",
            offending_id=plan.plan_id, detail="Evidence trace has no rendered clause"))

    for section in draft.sections:
        sec_name = str(section.get("section", "unknown"))
        sec_clauses = section.get("clauses", [])
        kept_clauses: list[dict[str, Any]] = []
        for cl in sec_clauses:
            cl_id = str(cl.get("clause_id", "unknown"))
            cl_claim = str(cl.get("claim_id", ""))
            cl_text = str(cl.get("text", ""))
            cl_viols = _audit_single_clause(
                cl_text,
                cl_claim,
                claims_by_id=claims_by_id,
                expected_fingerprint=expected_fingerprint,
                root_board=root_board,
                clause_id=cl_id,
            )
            trace = traces_by_clause.get(cl_id)
            reference = expected.get((sec_name, cl_claim, cl_text))
            if (plan.plan_id != draft.plan_id or len(claims_by_id) != len(approved_claims)
                    or root_board is None or expected_fingerprint is None
                    or trace_counts[cl_id] != 1 or clause_counts[cl_id] != 1
                    or (sec_name, cl_claim, cl_text) in seen_wording
                    or reference is None or trace != dict(reference, clause_id=cl_id)):
                cl_viols.append(VerificationViolation(
                    code="STALE_CLAIM_ID", severity="ERROR", offending_id=cl_id or "unknown",
                    detail="Missing or inconsistent clause, evidence trace, plan or authorized wording",
                ))
            if cl_viols:
                all_violations.extend(cl_viols)
                if allow_repair:
                    repaired = True
                continue  # Never publish a rejected clause, including with repair disabled.
            seen_wording.add((sec_name, cl_claim, cl_text))
            kept_clauses.append(dict(clause_id=cl_id, claim_id=cl_claim, text=cl_text))
            trace_entry = traces_by_clause.get(cl_id)
            if trace_entry is not None:
                trace_entry["checked_procedures"] = list(checked_procedures)
                clean_traces.append(trace_entry)

        if kept_clauses:
            updated_sec = {"section": sec_name}
            if draft == canonical and "heading" in section:
                updated_sec["heading"] = section["heading"]
            updated_sec["clauses"] = kept_clauses
            updated_sec["text"] = " ".join(c["text"] for c in kept_clauses)
            clean_sections.append(updated_sec)
        else:
            if sec_name not in abstained_sections:
                abstained_sections.append(sec_name)
            if allow_repair and sec_clauses:
                repaired = True

    # If repair pruned every offending clause, re-audit kept clauses to confirm 0 remaining violations
    remaining_violations: list[VerificationViolation] = []
    if allow_repair and repaired:
        for sec in clean_sections:
            for cl in sec.get("clauses", []):
                remaining_violations.extend(
                    _audit_single_clause(
                        str(cl["text"]),
                        str(cl["claim_id"]),
                        claims_by_id=claims_by_id,
                        expected_fingerprint=expected_fingerprint,
                        root_board=root_board,
                        clause_id=str(cl["clause_id"]),
                    )
                )
        final_violations = tuple(all_violations)
        passed = len(remaining_violations) == 0 and len(all_violations) == 0
    else:
        final_violations = tuple(all_violations)
        passed = len(final_violations) == 0

    report_id = identity_digest(
        "coaching_report",
        plan.game_id,
        decision_id,
        plan.analysis_revision,
        plan.plan_id,
        selection_provider,
    )[:24]

    ver_result = VerificationResult(
        verification_id=identity_digest("audit_report", report_id, len(final_violations)),
        target_artifact_id=report_id,
        passed=passed,
        violations=final_violations,
        checked_procedures=checked_procedures,
        repaired=repaired,
        abstained_sections=tuple(abstained_sections),
    )

    return CoachingReport(
        report_id=report_id,
        game_id=plan.game_id,
        decision_id=decision_id,
        analysis_revision=plan.analysis_revision,
        selected_plan_id=plan.plan_id,
        selection_provider=selection_provider,
        sections=tuple(clean_sections),
        clause_traces=tuple(clean_traces),
        severity_breakdown=dict(severity_breakdown or {}),
        exercises=tuple(dict(ex) for ex in exercises),
        verification_result=ver_result,
        capabilities_used=dict(capabilities_used or {"rules": "AVAILABLE"}),
    )


__all__ = [
    "audit_and_seal_report",
]
