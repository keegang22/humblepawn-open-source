"""22. Atomic ApprovedClaim compiler and Section 9 publication rules (REQ-026).

Compiles verified EvidenceFacts, EvidenceRelationships, ExplanationCertificates, and
ProofCertificates into atomic ApprovedClaim units with explicit authorized quantifiers
and connectives, strictly enforcing the 5 Section 9 publication modes:
1. Ranking without mechanism
2. Mechanism without ranking (e.g., rules-only Case C)
3. Ranking and mechanism without verified link (separate clauses, zero causal connectives)
4. Ranking with supported mechanism (strength-bounded connectives)
5. Exact bounded proof (shortest mate ONLY if minimality_proven == True)
"""

from __future__ import annotations

import re
import chess
from chess_coach.proof.checker import verify_proof_certificate
from chess_coach.state import board_from_history
from chess_coach.verify import verify_forbidden_conversions, verify_evidence_dag, verify_explanation_certificate
from chess_coach.verify.contrast import CONCEPT_OF
from collections.abc import Mapping, Sequence

from chess_coach.contracts.chess_domain import AnalysisBranch, PositionHistory, identity_digest
from chess_coach.contracts.communication import (
    ApprovedClaim,
    EvidenceFact,
    EvidenceRelationship,
)
from chess_coach.contracts.epistemic import (
    AttributionStatus,
    ExplanatoryRelation,
    MechanismStatus,
    ProofVerdict,
    Quantifier,
    RankingVerdict,
    Status,
    Source,
)
from chess_coach.contracts.oracles import RegretBounds, SearchStability, SearchResult
from chess_coach.contracts.reasoning import (
    ExplanationCertificate,
    ProofCertificate,
)

CAUSAL_CONNECTIVES: frozenset[str] = frozenset(
    {"because", "therefore", "causes", "forces", "only"}
)

_VERIFIED_CAUSAL_RELATIONS: frozenset[ExplanatoryRelation] = frozenset(
    {
        ExplanatoryRelation.SEARCH_SUPPORTED_MECHANISM,
        ExplanatoryRelation.EXACT_OUTCOME_DIFFERENCE,
        ExplanatoryRelation.LEGALITY_CHANGE,
        ExplanatoryRelation.RESOURCE_PREVENTED,
    }
)

_VERIFIED_STATUSES: frozenset[Status] = frozenset(
    {Status.VERIFIED, Status.SEARCH_SUPPORTED, Status.SEARCH_STABLE}
)


def strip_unauthorized_connectives(
    text: str,
    authorized_connectives: Sequence[str],
) -> str:
    """Remove unauthorized causal connectives from a text fragment deterministically."""
    allowed = {c.lower() for c in authorized_connectives}
    result = text
    for conn in sorted(CAUSAL_CONNECTIVES):
        if conn not in allowed:
            result = re.sub(rf"\b{re.escape(conn)}\b", "", result, flags=re.IGNORECASE)
    return re.sub(r"\s{2,}", " ", result).strip()


def _quantifier_for_certificate(
    cert: ExplanationCertificate,
    proved_certs: Sequence[ProofCertificate],
) -> Quantifier:
    if proved_certs:
        return Quantifier.FOR_ALL
    if cert.permitted_claim_strength.mechanism_status == MechanismStatus.VERIFIED_BOARD_DIFFERENCE:
        return Quantifier.EXISTS
    if cert.permitted_claim_strength.mechanism_status == MechanismStatus.SEARCH_SUPPORTED_MECHANISM:
        return Quantifier.SOME_EXAMINED
    return Quantifier.SOME_EXAMINED


def compile_approved_claims(
    certificate: ExplanationCertificate,
    *,
    root_history: PositionHistory | None = None,
    facts: Sequence[EvidenceFact] = (),
    relations: Sequence[EvidenceRelationship] = (),
    proofs_by_id: Mapping[str, ProofCertificate] | None = None,
    regret: RegretBounds | None = None,
    stability: SearchStability | None = None,
    searches: Sequence[SearchResult] = (),
    branches: Sequence[AnalysisBranch] = (),
    self_report_facts: Sequence[EvidenceFact] = (),
) -> tuple[ApprovedClaim, ...]:
    """Compile atomic ApprovedClaim units strictly enforcing the 5 Section 9 publication rules."""
    if root_history is None or not verify_explanation_certificate(
            root_history, certificate, facts=facts, relations=relations, stability=stability,
            searches=searches, branches=branches, proofs=tuple((proofs_by_id or {}).values())).passed:
        return ()
    claims: list[ApprovedClaim] = []
    strength = certificate.permitted_claim_strength
    fp = certificate.dependency_fingerprint
    fact_by_id = {f.fact_id: f for f in facts}

    required = set(certificate.supporting_fact_ids + certificate.distinguishing_fact_ids)
    if (not required or not required <= fact_by_id.keys() or len(fact_by_id) != len(facts)
            or any(f.decision_id != certificate.decision_id or f.history_id != certificate.history_id
                   or f.position_id != certificate.root_position_id or f.verification_state not in _VERIFIED_STATUSES
                   for f in facts)
            or not verify_evidence_dag(facts, relations).passed
            or not verify_forbidden_conversions(facts=facts, relations=relations).passed):
        return ()
    proved_certs: list[ProofCertificate] = [
        proofs_by_id[pid]
        for pid in certificate.proof_ids
        if proofs_by_id is not None
        and pid in proofs_by_id
        and proofs_by_id[pid].verdict == ProofVerdict.PROVED
        and root_history is not None and root_history.history_id == certificate.history_id
        and proofs_by_id[pid].proof_id == pid
        and certificate.candidate_A == "play:" + str(proofs_by_id[pid].proof_tree_nodes.get("root", {}).get("witness_move_uci"))
        and verify_proof_certificate(root_history, proofs_by_id[pid]).passed
    ]
    if len(proved_certs) != len(certificate.proof_ids):
        return ()
    verified_causal_rels: list[EvidenceRelationship] = [
        r
        for r in relations
        if r.explanatory_relation in _VERIFIED_CAUSAL_RELATIONS
        and r.from_fact_id in required and r.to_fact_id in required
        and r.supporting_certificate_id == certificate.certificate_id
        and r.verification_state in _VERIFIED_STATUSES
    ]

    has_ranking = strength.ranking_verdict in (
        RankingVerdict.STABLE_SEARCH_PREFERENCE,
        RankingVerdict.PROVEN_OUTCOME_DIFFERENCE,
    )
    if strength.ranking_verdict == RankingVerdict.STABLE_SEARCH_PREFERENCE:
        has_ranking = bool(stability and stability.decision_id == certificate.decision_id
                           and stability.ranking_stable and stability.signed_gap_stable
                           and stability.stability_class.value == "SEARCH_PREFERRED"
                           and regret and regret.reference_action_id == certificate.candidate_A
                           and regret.action_id == certificate.candidate_B
                           and regret.r_e_signed is not None and regret.r_e_signed > 0
                           and stability.direct_gap_to_ref_e is not None
                           and abs(stability.direct_gap_to_ref_e-regret.r_e_signed) < 1e-9
                           and not regret.ranking_contradiction_detected)
    elif has_ranking:
        has_ranking = bool(
            proved_certs
            and regret is not None
            and regret.reference_action_id == certificate.candidate_A
            and regret.action_id == certificate.candidate_B
            and regret.regret_kind == "PROVEN_OUTCOME"
            and not regret.ranking_contradiction_detected
            and regret.r_lower is not None
            and regret.r_upper is not None
            and 0.0 < regret.r_lower <= regret.r_upper <= 1.0
        )
    has_mechanism = strength.mechanism_status != MechanismStatus.UNESTABLISHED
    if strength.mechanism_status == MechanismStatus.PROVEN_BOUNDED_CONSEQUENCE and not proved_certs:
        return ()
    has_causal_link = (
        strength.attribution_status
        in (
            AttributionStatus.SUPPORTED_CONTRIBUTING_MECHANISM,
            AttributionStatus.EXACT_OUTCOME_EXPLANATION,
        )
        and bool(verified_causal_rels)
    )

    def _add_claim(
        template_key: str,
        slot_values: dict[str, str | int | float],
        *,
        authorized_connectives: tuple[str, ...] = (),
        authorized_quantifier: Quantifier = Quantifier.SOME_EXAMINED,
        supporting_fact_ids: tuple[str, ...] = (),
        supporting_relation_ids: tuple[str, ...] = (),
        certificate_id: str | None = certificate.certificate_id,
    ) -> None:
        cid = identity_digest(
            "approved_claim",
            certificate.certificate_id,
            template_key,
            sorted(slot_values.items()),
            authorized_connectives,
            authorized_quantifier,
            supporting_fact_ids,
            supporting_relation_ids,
            fp,
        )[:24]
        claims.append(
            ApprovedClaim(
                claim_id=cid,
                template_key=template_key,
                slot_values=slot_values,
                authorized_connectives=authorized_connectives,
                authorized_quantifier=authorized_quantifier,
                supporting_fact_ids=supporting_fact_ids,
                supporting_relation_ids=supporting_relation_ids,
                certificate_id=certificate_id,
                dependency_fingerprint=fp,
            )
        )

    # ------------------------------------------------------------------
    # Rule 5: Exact Bounded Proof claims (restricted strictly to proven horizon & minimality)
    # ------------------------------------------------------------------
    for proof in proved_certs:
        connectives = ("forces", "therefore")
        quant = Quantifier.FOR_ALL
        template = "exact_bounded_proof"
        # An exhaustive one-ply census proves uniqueness independently of minimum length.
        if proof.minimality_proven:
            template = "exact_bounded_shortest_mate"
            if proof.horizon_plies == 1 and root_history is not None:
                board = board_from_history(root_history)
                mates = 0
                for move in list(board.legal_moves):
                    board.push(move)
                    mates += board.is_checkmate()
                    board.pop()
                if mates == 1:
                    connectives += ("only",)
                    quant = Quantifier.EXACTLY_ONE
        _add_claim(
            template,
            {
                "proving_side": proof.proving_side,
                "target_predicate": proof.target_predicate,
                "horizon_plies": proof.horizon_plies,
                "minimality_proven": 1 if proof.minimality_proven else 0,
                "candidate_a": certificate.candidate_A,
                "candidate_b": certificate.candidate_B,
            },
            authorized_connectives=connectives,
            authorized_quantifier=quant,
            supporting_fact_ids=certificate.supporting_fact_ids,
            supporting_relation_ids=tuple(r.relation_id for r in verified_causal_rels),
        )

    # ------------------------------------------------------------------
    # Rule 1 & Rule 3: Objective ranking claim (emitted separately; NEVER joins with causal wording unless Rule 4)
    # ------------------------------------------------------------------
    if has_ranking:
        rank_slots: dict[str, str | int | float] = {
            "candidate_a": certificate.candidate_A,
            "candidate_b": certificate.candidate_B,
            "ranking_verdict": strength.ranking_verdict.value,
        }
        if regret is not None and regret.r_lower is not None and regret.r_upper is not None:
            rank_slots["regret_lower"] = round(regret.r_lower, 4)
            rank_slots["regret_upper"] = round(regret.r_upper, 4)
        if regret is not None and regret.r_cp_signed is not None:
            rank_slots["r_cp_signed"] = regret.r_cp_signed
        if stability is not None:
            rank_slots["stability_class"] = stability.stability_class.value

        _add_claim(
            "ranking_preference",
            rank_slots,
            authorized_connectives=(),
            authorized_quantifier=(
                Quantifier.FOR_ALL
                if strength.ranking_verdict == RankingVerdict.PROVEN_OUTCOME_DIFFERENCE
                and proved_certs
                else Quantifier.SOME_EXAMINED
            ),
            supporting_fact_ids=certificate.supporting_fact_ids,
        )

        # Rule 1: Ranking without mechanism -> explicitly state no verified mechanism was established
        if not has_mechanism:
            _add_claim(
                "ranking_without_mechanism_notice",
                {
                    "candidate_a": certificate.candidate_A,
                    "candidate_b": certificate.candidate_B,
                    "ranking_verdict": strength.ranking_verdict.value,
                },
                authorized_connectives=(),
                authorized_quantifier=Quantifier.SOME_EXAMINED,
                supporting_fact_ids=certificate.supporting_fact_ids,
            )

    # ------------------------------------------------------------------
    # Rule 2 & Rule 3 & Rule 4: Mechanism claim
    # ------------------------------------------------------------------
    if has_mechanism:
        if not has_ranking:
            # Rule 2: Mechanism without ranking (e.g., Case C rules-only) — NO objective grade!
            _add_claim(
                "verified_board_difference_no_ranking",
                {
                    "candidate_a": certificate.candidate_A,
                    "candidate_b": certificate.candidate_B,
                    "mechanism": certificate.proposed_mechanism,
                    "mechanism_status": strength.mechanism_status.value,
                },
                authorized_connectives=(),
                authorized_quantifier=Quantifier.EXISTS,
                supporting_fact_ids=certificate.distinguishing_fact_ids or certificate.supporting_fact_ids,
            )
        elif not has_causal_link:
            # Rule 3: Ranking and mechanism without verified causal link -> separate clause, ZERO causal connectives!
            _add_claim(
                "verified_difference_unlinked",
                {
                    "candidate_a": certificate.candidate_A,
                    "candidate_b": certificate.candidate_B,
                    "mechanism": certificate.proposed_mechanism,
                    "mechanism_status": strength.mechanism_status.value,
                },
                authorized_connectives=(),
                authorized_quantifier=Quantifier.EXISTS,
                supporting_fact_ids=certificate.distinguishing_fact_ids or certificate.supporting_fact_ids,
            )
        else:
            # Rule 4: Ranking with verified supported causal mechanism
            auth_conn: tuple[str, ...] = ("because", "therefore")
            if proved_certs:
                auth_conn = ("because", "therefore", "forces")
            _add_claim(
                "supported_mechanism_explanation",
                {
                    "candidate_a": certificate.candidate_A,
                    "candidate_b": certificate.candidate_B,
                    "mechanism": certificate.proposed_mechanism,
                    "mechanism_status": strength.mechanism_status.value,
                    "attribution_status": strength.attribution_status.value,
                },
                authorized_connectives=auth_conn,
                authorized_quantifier=_quantifier_for_certificate(certificate, proved_certs),
                supporting_fact_ids=certificate.distinguishing_fact_ids or certificate.supporting_fact_ids,
                supporting_relation_ids=tuple(r.relation_id for r in verified_causal_rels),
            )

    # ------------------------------------------------------------------
    # Atomic factual claims from supporting EvidenceFacts (observable, non-presumptive)
    # ------------------------------------------------------------------
    for fid in certificate.distinguishing_fact_ids or certificate.supporting_fact_ids:
        fact = fact_by_id.get(fid)
        if fact is None:
            continue
        slots: dict[str, str | int | float] = {
            "predicate": fact.predicate,
            "perspective": fact.perspective,
            "squares": (
                ",".join(fact.squares)
                if fact.predicate in {"absolute_pin", "double_attack"} or fact.predicate in CONCEPT_OF
                else fact.moves_uci[-1][2:4]
            ),
            "moves": ",".join(fact.moves_uci),
        }
        if fact.numeric_value is not None:
            slots["numeric_value"] = fact.numeric_value
        if fact.unit is not None:
            slots["unit"] = fact.unit
        _add_claim(
            "observable_board_fact",
            slots,
            authorized_connectives=(),
            authorized_quantifier=fact.evidence_tag.quantifier,
            supporting_fact_ids=(fact.fact_id,),
        )

    # Explicit uncertainty notices from certificate limitations
    for idx, limitation in enumerate(certificate.evidence_limitations):
        if limitation not in {"no_verified_mechanism_found", "no_causal_link_verified", "bounded_analysis_horizon",
                              "move_order_reversible"}:
            continue
        _add_claim(
            "uncertainty_notice",
            {"limitation": limitation, "index": idx},
            authorized_connectives=(),
            authorized_quantifier=Quantifier.SOME_EXAMINED,
            supporting_fact_ids=certificate.supporting_fact_ids,
        )

    # Verified player self-report facts (only source allowing references to player's stated thought)
    for sr_fact in self_report_facts:
        if (sr_fact.evidence_tag.source != Source.PLAYER_SELF_REPORT
                or sr_fact.history_id != certificate.history_id or sr_fact.decision_id != certificate.decision_id
                or sr_fact.ply != root_history.ply_index
                or sr_fact.perspective not in ("DECISION_MAKER", root_history.current_position.turn)
                or sr_fact.position_id != certificate.root_position_id or sr_fact.verification_state != Status.VERIFIED
                or sr_fact.evidence_tag.status != Status.VERIFIED or sr_fact.predicate != "reported_move"
                or sr_fact.evidence_tag.quantifier != Quantifier.EXISTS or len(sr_fact.moves_uci) != 1
                or "play:" + sr_fact.moves_uci[0] not in (certificate.candidate_A, certificate.candidate_B)):
            continue
        _add_claim(
            "player_self_report_observation",
            {
                "predicate": sr_fact.predicate,
                "moves": ",".join(sr_fact.moves_uci),
                "source": sr_fact.evidence_tag.source.value,
            },
            authorized_connectives=(),
            authorized_quantifier=sr_fact.evidence_tag.quantifier,
            supporting_fact_ids=(sr_fact.fact_id,),
        )

    return tuple(claims)


__all__ = [
    "CAUSAL_CONNECTIVES",
    "compile_approved_claims",
    "strip_unauthorized_connectives",
]
