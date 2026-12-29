"""17. Acyclic EvidenceGraph, ExplanationCertificate builder, cascade invalidation, and DecisionDependency (REQ-021, REQ-033).

Implements Section 7 Algorithm 8 and Section 9:
- EvidenceGraph: enforces strict DAG topology over EvidenceFact vertices and directed
  EvidenceRelationship edges; rejects cycles (including self-loops) with
  CircularJustificationError (code='CIRCULAR_JUSTIFICATION').
- compute_dependency_fingerprint: canonical SHA-256 over (root_history_id, rule_config,
  engine_rev, checkpoint_rev, concept_registry_ver, detector_versions) plus optional
  upstream search/artifact digests.
- CascadeInvalidationTracker: tracks artifact lineage across upstream inputs ->
  certificates -> approved claims -> explanation plans -> rendered reports, invalidating
  100% of downstream artifacts whenever any upstream hash/version changes.
- build_explanation_certificate: assembles the 24-field ExplanationCertificate with
  epistemically bounded PermittedClaimStrength.
- build_decision_dependencies: full-game DecisionDependency graph linking
  VULNERABILITY_CREATED, REPAIR_AVAILABLE, MISSED_REPAIR, OPPONENT_EXPLOITED,
  FORCED_CONTINUATION, INDEPENDENT_LATER_MISTAKE, and FINAL_CONSEQUENCE edges so a
  single blunder leading to a forced sequence is never double-counted as multiple
  independent mistakes.
- schedule_game_compute_priorities: Algorithm 8 deterministic priority queue.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from chess_coach.contracts.chess_domain import (
    RuleConfiguration,
    identity_digest,
)
from chess_coach.contracts.epistemic import (
    AttributionStatus,
    EvidenceTag,
    FalsificationOutcome,
    MechanismStatus,
    Quantifier,
    RankingVerdict,
    Scope,
    Source,
    Status,
)
from chess_coach.contracts.evidence_graph import DecisionObservation
from chess_coach.contracts.reasoning import (
    DecisionDependency,
    ExplanationCertificate,
    PermittedClaimStrength,
)

from .graph import EvidenceGraph
from .lineage import CascadeInvalidationTracker
from .topology import CircularJustificationError


def compute_dependency_fingerprint(
    *,
    root_history_id: str,
    rule_config: RuleConfiguration,
    engine_rev: str,
    checkpoint_rev: str,
    concept_registry_ver: str,
    detector_versions: Mapping[str, str],
    upstream_artifact_digests: Mapping[str, str] | None = None,
) -> str:
    """Compute canonical Section 9 SHA-256 dependency_fingerprint."""
    payload: dict[str, Any] = {
        "root_history_id": root_history_id,
        "rule_config": rule_config.model_dump(mode="json"),
        "engine_rev": engine_rev,
        "checkpoint_rev": checkpoint_rev,
        "concept_registry_ver": concept_registry_ver,
        "detector_versions": dict(sorted(detector_versions.items())),
    }
    if upstream_artifact_digests:
        payload["upstream_artifact_digests"] = dict(sorted(upstream_artifact_digests.items()))
    return identity_digest(payload)


def build_explanation_certificate(
    *,
    root_position_id: str,
    history_id: str,
    decision_id: str,
    candidate_a: str,
    candidate_b: str,
    comparison_scope: Scope,
    target_predicate: str,
    proposed_mechanism: str,
    supporting_fact_ids: Sequence[str],
    distinguishing_fact_ids: Sequence[str],
    supporting_variation_ids: Sequence[str],
    opponent_response_ids: Sequence[str],
    alternative_defense_ids: Sequence[str],
    counterexample_searches: Sequence[str],
    counterexamples_found: Sequence[str],
    compensation_evidence: Sequence[str],
    proof_ids: Sequence[str],
    engine_search_ids: Sequence[str],
    evidence_limitations: Sequence[str],
    ranking_verdict: RankingVerdict,
    mechanism_status: MechanismStatus,
    attribution_status: AttributionStatus,
    falsification_outcome: FalsificationOutcome,
    dependency_fingerprint: str,
    verification_status: Status = Status.UNKNOWN,
) -> ExplanationCertificate:
    """Build a 24-field ExplanationCertificate enforcing monotonic strength caps."""
    eff_mech = mechanism_status
    eff_attr = attribution_status
    limitations = list(evidence_limitations)

    if falsification_outcome == FalsificationOutcome.REFUTED:
        eff_mech = MechanismStatus.UNESTABLISHED
        eff_attr = AttributionStatus.UNESTABLISHED
        if "hypothesis_refuted_by_falsification" not in limitations:
            limitations.append("hypothesis_refuted_by_falsification")
    elif falsification_outcome == FalsificationOutcome.INSUFFICIENT_SEARCH:
        if eff_mech == MechanismStatus.PROVEN_BOUNDED_CONSEQUENCE and not proof_ids:
            eff_mech = MechanismStatus.VERIFIED_CONDITIONAL_LINE
        if eff_attr == AttributionStatus.EXACT_OUTCOME_EXPLANATION and not proof_ids:
            eff_attr = AttributionStatus.ILLUSTRATIVE_DIFFERENCE
        if "falsification_search_incomplete" not in limitations:
            limitations.append("falsification_search_incomplete")
    elif falsification_outcome == FalsificationOutcome.REQUIRES_QUALIFICATION:
        if eff_attr == AttributionStatus.EXACT_OUTCOME_EXPLANATION and not proof_ids:
            eff_attr = AttributionStatus.SUPPORTED_CONTRIBUTING_MECHANISM
        if "mechanism_requires_qualification" not in limitations:
            limitations.append("mechanism_requires_qualification")

    if ranking_verdict in (RankingVerdict.UNAVAILABLE, RankingVerdict.UNRESOLVED):
        if eff_attr == AttributionStatus.EXACT_OUTCOME_EXPLANATION and not proof_ids:
            eff_attr = AttributionStatus.ILLUSTRATIVE_DIFFERENCE

    cert_id = identity_digest(
        "explanation_certificate",
        root_position_id,
        history_id,
        decision_id,
        candidate_a,
        candidate_b,
        proposed_mechanism,
        dependency_fingerprint,
    )
    return ExplanationCertificate(
        certificate_id=cert_id,
        root_position_id=root_position_id,
        history_id=history_id,
        decision_id=decision_id,
        candidate_A=candidate_a,
        candidate_B=candidate_b,
        comparison_scope=comparison_scope,
        target_predicate=target_predicate,
        proposed_mechanism=proposed_mechanism,
        supporting_fact_ids=tuple(supporting_fact_ids),
        distinguishing_fact_ids=tuple(distinguishing_fact_ids),
        supporting_variation_ids=tuple(supporting_variation_ids),
        opponent_response_ids=tuple(opponent_response_ids),
        alternative_defense_ids=tuple(alternative_defense_ids),
        counterexample_searches=tuple(counterexample_searches),
        counterexamples_found=tuple(counterexamples_found),
        compensation_evidence=tuple(compensation_evidence),
        proof_ids=tuple(proof_ids),
        engine_search_ids=tuple(engine_search_ids),
        evidence_limitations=tuple(limitations),
        permitted_claim_strength=PermittedClaimStrength(
            ranking_verdict=ranking_verdict,
            mechanism_status=eff_mech,
            attribution_status=eff_attr,
        ),
        verification_status=verification_status,
        dependency_fingerprint=dependency_fingerprint,
    )


@dataclass(frozen=True)
class GameDecisionRecord:
    """Per-decision summary used to build game-level DecisionDependency graphs (REQ-033).

    `reference_expected` and `eval_expected_after` are the mover's expected scores for the
    best confirmed action and the played one. Leave them None unless the search settled:
    repairs and exploitation are derived from them, and unknown evidence links nothing.
    """

    decision_id: str
    ply: int
    side: Literal["WHITE", "BLACK"]
    legal_move_count: int
    r_e_loss: float | None
    eval_expected_after: float | None = None
    reference_expected: float | None = None
    terminal_loser: Literal["WHITE", "BLACK"] | None = None
    in_check: bool = False
    is_forced_continuation: bool = False
    is_terminal_consequence: bool = False
    has_repair_opportunity: bool = False
    repair_executed: bool = False
    opponent_exploited: bool = False
    instability_score: float = 0.0
    surprise_score: float = 0.0
    teaching_value: float = 0.0
    estimated_cost: float = 1.0


def build_decision_dependencies(
    game_id: str,
    decisions: Sequence[GameDecisionRecord],
    *,
    mistake_threshold_e: float = 0.08,
    repair_tolerance_e: float = 0.03,
) -> tuple[DecisionDependency, ...]:
    """Construct the game-level DecisionDependency graph (Algorithm 8, REQ-033).

    Links:
    - VULNERABILITY_CREATED -> OPPONENT_EXPLOITED / REPAIR_AVAILABLE / MISSED_REPAIR
    - VULNERABILITY_CREATED -> FORCED_CONTINUATION (never double-counting forced moves!)
    - INDEPENDENT_LATER_MISTAKE when a distinct new error occurs outside an already-forced chain
    - FINAL_CONSEQUENCE when a terminal checkmate/decisive consequence concludes an active chain

    A vulnerability is the expected score a side gave up, measured from its best option at
    that decision. It stays open while the side remains `mistake_threshold_e` or more below
    that level. A repair is available when the side's best move returns to within
    `repair_tolerance_e` of it. The opponent exploits it with the first sound reply that
    leaves it open. Explicit record flags are honored as well.
    """
    ordered = sorted(decisions, key=lambda d: d.ply)
    if len({d.ply for d in ordered}) != len(ordered) or len({d.decision_id for d in ordered}) != len(ordered):
        raise ValueError("game decisions must have distinct plies and IDs")
    edges: list[DecisionDependency] = []

    active_vuln_by_side: dict[str, GameDecisionRecord | None] = {"WHITE": None, "BLACK": None}
    last_chain_node_by_side: dict[str, GameDecisionRecord | None] = {"WHITE": None, "BLACK": None}

    exploited: set[str] = set()

    def _deficit(vulnerability: GameDecisionRecord, standing: float | None) -> float | None:
        if vulnerability.reference_expected is None or standing is None:
            return None
        return round(vulnerability.reference_expected - standing, 12)

    def _keeps_advantage(rec: GameDecisionRecord, vulnerability: GameDecisionRecord) -> bool:
        if rec.eval_expected_after is None or rec.reference_expected is None:
            return False
        remaining = _deficit(vulnerability, 1.0 - rec.eval_expected_after)
        conceded = round(rec.reference_expected - rec.eval_expected_after, 12)
        return remaining is not None and remaining >= mistake_threshold_e > conceded

    def _emit(
        from_id: str,
        to_id: str,
        edge_kind: Literal[
            "VULNERABILITY_CREATED",
            "REPAIR_AVAILABLE",
            "MISSED_REPAIR",
            "OPPONENT_EXPLOITED",
            "FORCED_CONTINUATION",
            "INDEPENDENT_LATER_MISTAKE",
            "FINAL_CONSEQUENCE",
        ],
        earliest_id: str,
        status: Status = Status.SEARCH_SUPPORTED,
    ) -> None:
        dep_id = identity_digest("decision_dep", game_id, from_id, to_id, edge_kind)
        edges.append(
            DecisionDependency(
                dependency_id=dep_id,
                game_id=game_id,
                from_decision_id=from_id,
                to_decision_id=to_id,
                edge_kind=edge_kind,
                earliest_intervention_decision_id=earliest_id,
                evidence_tag=EvidenceTag(
                    source=Source.CHESS_RULES if status == Status.VERIFIED else (
                        Source.GAME_RECORD if status == Status.UNKNOWN else Source.STOCKFISH_SEARCH
                    ),
                    scope=Scope.EXAMINED_CONTINUATIONS,
                    status=status,
                    quantifier=Quantifier.SOME_EXAMINED,
                ),
            )
        )

    for rec in ordered:
        opp_side = "BLACK" if rec.side == "WHITE" else "WHITE"
        is_mistake = rec.r_e_loss is not None and rec.r_e_loss >= mistake_threshold_e
        is_forced = rec.is_forced_continuation or rec.legal_move_count <= 1

        # Did this player exploit an active vulnerability created by the opponent?
        opp_vuln = active_vuln_by_side[opp_side]
        opp_chain_before = last_chain_node_by_side[opp_side]
        if opp_vuln is not None and (rec.opponent_exploited or (
            opp_vuln.decision_id not in exploited and _keeps_advantage(rec, opp_vuln)
        )):
            exploited.add(opp_vuln.decision_id)
            prev_node = last_chain_node_by_side[opp_side] or opp_vuln
            _emit(
                prev_node.decision_id,
                rec.decision_id,
                "OPPONENT_EXPLOITED",
                opp_vuln.decision_id,
            )
            last_chain_node_by_side[opp_side] = rec

        own_vuln = active_vuln_by_side[rec.side]

        # Terminal consequence closing an active chain
        if rec.is_terminal_consequence:
            # A known loser's chain is the only one a checkmate can conclude.
            if own_vuln is not None and rec.terminal_loser in (None, rec.side):
                prev = last_chain_node_by_side[rec.side] or own_vuln
                _emit(prev.decision_id, rec.decision_id, "FINAL_CONSEQUENCE", own_vuln.decision_id,
                      status=Status.UNKNOWN)
                active_vuln_by_side[rec.side] = None
                last_chain_node_by_side[rec.side] = None
                continue
            if opp_vuln is not None and rec.terminal_loser in (None, opp_side):
                # A mating reply can also be the exploitation. Never link it to itself.
                prev = opp_chain_before or opp_vuln
                _emit(prev.decision_id, rec.decision_id, "FINAL_CONSEQUENCE", opp_vuln.decision_id,
                      status=Status.UNKNOWN)
                active_vuln_by_side[opp_side] = None
                last_chain_node_by_side[opp_side] = None
                continue

        # Forced continuation following an active vulnerability -> NEVER double-count as a new mistake!
        if own_vuln is not None and is_forced:
            prev = last_chain_node_by_side[rec.side] or own_vuln
            _emit(
                prev.decision_id,
                rec.decision_id,
                "FORCED_CONTINUATION",
                own_vuln.decision_id,
                status=Status.VERIFIED if rec.legal_move_count <= 1 else Status.SEARCH_SUPPORTED,
            )
            last_chain_node_by_side[rec.side] = rec
            continue

        # Repair opportunity for an existing vulnerability
        best_deficit = _deficit(own_vuln, rec.reference_expected) if own_vuln is not None else None
        played_deficit = _deficit(own_vuln, rec.eval_expected_after) if own_vuln is not None else None
        measured_repair = (
            best_deficit is not None and played_deficit is not None and best_deficit <= repair_tolerance_e
        )
        if own_vuln is not None and (rec.has_repair_opportunity or measured_repair):
            repaired = rec.repair_executed or (
                measured_repair and played_deficit is not None and played_deficit < mistake_threshold_e
            )
            prev = last_chain_node_by_side[rec.side] or own_vuln
            _emit(prev.decision_id, rec.decision_id, "REPAIR_AVAILABLE", own_vuln.decision_id)
            if repaired:
                active_vuln_by_side[rec.side] = None
                last_chain_node_by_side[rec.side] = None
            else:
                _emit(prev.decision_id, rec.decision_id, "MISSED_REPAIR", own_vuln.decision_id)
                # Declining the repair hands the opponent a fresh chance to exploit it.
                exploited.discard(own_vuln.decision_id)
                last_chain_node_by_side[rec.side] = rec
            continue

        # New mistake (not forced): either opens a new vulnerability chain or marks an independent later mistake
        if is_mistake:
            if own_vuln is None:
                active_vuln_by_side[rec.side] = rec
                last_chain_node_by_side[rec.side] = rec
                _emit(
                    rec.decision_id,
                    rec.decision_id,
                    "VULNERABILITY_CREATED",
                    rec.decision_id,
                )
            else:
                # Independent later mistake outside forced continuation / missed repair
                _emit(
                    own_vuln.decision_id,
                    rec.decision_id,
                    "INDEPENDENT_LATER_MISTAKE",
                    rec.decision_id,
                )
                active_vuln_by_side[rec.side] = rec
                last_chain_node_by_side[rec.side] = rec

    return tuple(edges)


def bind_decision_dependencies(
    graph: EvidenceGraph,
    dependencies: Sequence[DecisionDependency],
    observation_ids: Mapping[str, str],
    *,
    dependency_fingerprint: str,
) -> tuple[str, ...]:
    """Bind game links to live per-decision observations and their earlier chain."""
    chains: dict[tuple[str, str], list[str]] = {}
    result = []
    for dependency in dependencies:
        decision_ids = {
            dependency.from_decision_id, dependency.to_decision_id,
            dependency.earliest_intervention_decision_id,
        }
        required = []
        for decision_id in sorted(decision_ids):
            node_id = observation_ids[decision_id]
            node = graph.get(node_id)
            if (node is None or not isinstance(node.artifact, DecisionObservation)
                    or node.artifact.decision_id != decision_id):
                raise ValueError(f"missing live decision observation for {decision_id}")
            required.append(node_id)
        chain_key = dependency.game_id, dependency.earliest_intervention_decision_id
        prior = chains.setdefault(chain_key, [])
        node_id = graph.add_artifact(
            dependency, dependency_fingerprint=dependency_fingerprint, required=(*required, *prior[-1:]),
        )
        prior.append(node_id)
        result.append(node_id)
    return tuple(result)


def count_independent_mistakes(
    decisions: Sequence[GameDecisionRecord],
    dependencies: Sequence[DecisionDependency],
    *,
    mistake_threshold_e: float = 0.08,
) -> tuple[str, ...]:
    """Return decision IDs of genuinely independent mistakes (excluding forced continuations)."""
    forced_ids = {
        dep.to_decision_id
        for dep in dependencies
        if dep.edge_kind in ("FORCED_CONTINUATION", "FINAL_CONSEQUENCE")
    }
    independent: list[str] = []
    for rec in sorted(decisions, key=lambda d: d.ply):
        if rec.decision_id in forced_ids:
            continue
        if rec.is_forced_continuation or rec.legal_move_count <= 1:
            continue
        if rec.r_e_loss is not None and rec.r_e_loss >= mistake_threshold_e:
            independent.append(rec.decision_id)
    return tuple(independent)


def schedule_game_compute_priorities(
    decisions: Sequence[GameDecisionRecord],
    *,
    max_nodes_per_game: int,
    nodes_per_decision: int = 50_000,
) -> tuple[tuple[str, float, int], ...]:
    """Algorithm 8 priority-queue compute allocator enforcing max_nodes_per_game strictly.

    Priority(t) = (regret_magnitude + instability + surprise + teaching_value) / max(cost, 1e-6).
    Returns ordered (decision_id, priority_score, allocated_nodes) tuples whose sum <= max_nodes_per_game.
    """
    scored: list[tuple[float, int, str]] = []
    for rec in decisions:
        regret_mag = max(0.0, rec.r_e_loss or 0.0)
        numerator = regret_mag + rec.instability_score + rec.surprise_score + rec.teaching_value
        cost = max(1e-6, rec.estimated_cost)
        priority = numerator / cost
        scored.append((-priority, rec.ply, rec.decision_id))

    scored.sort()
    remaining = max(0, max_nodes_per_game)
    allocations: list[tuple[str, float, int]] = []
    for neg_prio, _, dec_id in scored:
        if remaining <= 0:
            allocations.append((dec_id, round(-neg_prio, 6), 0))
            continue
        grant = min(nodes_per_decision, remaining)
        remaining -= grant
        allocations.append((dec_id, round(-neg_prio, 6), grant))
    return tuple(allocations)


__all__ = [
    "CascadeInvalidationTracker",
    "CircularJustificationError",
    "EvidenceGraph",
    "GameDecisionRecord",
    "build_decision_dependencies",
    "bind_decision_dependencies",
    "build_explanation_certificate",
    "compute_dependency_fingerprint",
    "count_independent_mistakes",
    "schedule_game_compute_priorities",
]
