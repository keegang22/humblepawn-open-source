"""14. Multi-hypothesis generation, mechanism chain compression, and multi-criteria ranking (REQ-018).

Implements Algorithm 5 Step 9:
- Generates competing hypotheses across distinct chess families (never stops at first hit).
- Compresses every hypothesis into a minimal ordered causal/evidential mechanism chain.
- Evaluates all 8 ranking criteria:
    factual_correctness, specificity, contrastiveness, consequence,
    counterexample_resistance, learner_appropriateness, transferability, conciseness.
- Explicitly flags uncontrastive or control-refuted distractors as REFUTED with counterexamples.
- Emits MechanismStatus.UNESTABLISHED and AttributionStatus.UNESTABLISHED when no hypothesis
  qualifies.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from math import log2

import chess

from chess_coach.config import RegisteredConcept, Registry, load_settings, rating_band
from chess_coach.contracts.chess_domain import (
    DecisionAction,
    PositionHistory,
    identity_digest,
)
from chess_coach.contracts.epistemic import (
    AttributionStatus,
    FalsificationOutcome,
    MechanismStatus,
    RankingVerdict,
)
from chess_coach.contracts.reasoning import (
    CounterfactualComparison,
    ExplanationHypothesis,
    PermittedClaimStrength,
    ResourceAccess,
    ThreatEvidence,
)
from chess_coach.state import board_from_history, advance_history
from chess_coach.contracts.oracles import SearchResult
from chess_coach.contracts.epistemic import ProofVerdict, StabilityClass
from chess_coach.stability import evaluate_search_stability
from chess_coach.proof.checker import verify_proof_certificate
from chess_coach.proof.prover import prove_forced_mate
from chess_coach.tactics import material_balance

SCORE_WEIGHTS: dict[str, float] = {
    "factual_correctness": 0.22,
    "specificity": 0.12,
    "contrastiveness": 0.20,
    "consequence": 0.16,
    "counterexample_resistance": 0.14,
    "learner_appropriateness": 0.06,
    "transferability": 0.05,
    "conciseness": 0.05,
}

# Rating band (1 to 4) at which each concept is usually taught. Provisional and uncalibrated.
CONCEPT_BANDS: dict[str, int] = {
    "mating_threat": 1, "checking_move": 1, "piece_development": 1, "defended_target_capture": 1,
    "double_attack": 2, "king_pawn_shelter": 2, "central_control": 2, "doubled_pawns": 2,
    "isolated_pawn": 2, "passed_pawn": 2, "open_file": 2, "open_lines_near_king": 2,
    "semi_open_file": 3, "connected_pawns": 3, "backward_pawn": 3, "bishop_pair": 3,
    "outpost_square": 3, "rook_behind_passed_pawn": 3, "king_opposition": 3,
    "square_occupation_flexibility": 3,
}

# A difference with no demonstrated effect sits below one that changes a tactical resource.
_UNPROVEN_EFFECT = 0.25
_TACTICAL_EFFECT = 0.5
# Two moves and two targets. A mechanism that needs more squares is less specific.
_FOCUS_SQUARES = 6
_SQUARE = re.compile(r"(?<![a-h1-8])[a-h][1-8](?=[a-h][1-8]|[^a-h1-8]|$)|(?<=[a-h][1-8])[a-h][1-8]")


@dataclass(frozen=True)
class _Evidence:
    """What the comparison established about one hypothesis. Scores are computed from this alone."""

    concept: str
    statements: tuple[bool, ...]
    separation: float
    consequence: float
    controls_for: int = 0
    controls_against: int = 0
    core_links: int | None = None


def _separation(first: set, second: set) -> float:
    """Share of the observed evidence found in only one branch."""
    observed = first | second
    return len(first ^ second) / len(observed) if observed else 0.0


def _specificity(chain: Sequence[str], comparison: CounterfactualComparison) -> float:
    """Reward links that name squares, and mechanisms that need few of them."""
    named, squares = 0, set()
    for link in chain:
        for action_id in (comparison.candidate_a_id, comparison.candidate_b_id):
            link = link.replace(action_id, "")
        found = _SQUARE.findall(link)
        named += bool(found)
        squares.update(found)
    if not squares:
        return 0.0
    return named / len(chain) * min(1.0, _FOCUS_SQUARES / len(squares))


def _learner_fit(concept: str, learner_rating: int | None) -> float:
    """Compare the concept's band with the learner's. An unknown rating favors no concept."""
    if learner_rating is None or concept not in CONCEPT_BANDS:
        return 0.5
    return 1.0 - abs(CONCEPT_BANDS[concept] - rating_band(learner_rating)) / 3


def _transferability(concept: RegisteredConcept | None, refuted: bool) -> float:
    """A lesson transfers when its registry entry says how to recognize it and where it stops."""
    if concept is None or refuted:
        return 0.0
    return (
        (concept.required_history == "current_position")
        + (len(concept.positive_negative_tests) >= 2)
        + bool(concept.counterexamples)
    ) / 3


def _evidence_weight(hypothesis: ExplanationHypothesis) -> float:
    return sum(
        SCORE_WEIGHTS[k] * hypothesis.score_components.get(k, 0.0)
        for k in SCORE_WEIGHTS
    )


def hypothesis_composite_score(hypothesis: ExplanationHypothesis) -> float:
    """Weighted deterministic composite score across the 8 Algorithm 5 criteria."""
    base = _evidence_weight(hypothesis)
    if hypothesis.falsification_outcome == FalsificationOutcome.REFUTED:
        return base * 0.25
    if hypothesis.falsification_outcome == FalsificationOutcome.REQUIRES_QUALIFICATION:
        return base * 0.85
    return base


def hypothesis_diversity(hypotheses: Sequence[ExplanationHypothesis]) -> tuple[int, float]:
    """Count distinguishing mechanisms and measure entropy before adversarial falsification."""
    weights: dict[str, float] = {}
    for hypothesis in hypotheses:
        if (hypothesis.supporting_fact_ids and hypothesis.distinguishing_fact_ids
                and hypothesis.falsification_outcome != FalsificationOutcome.REFUTED):
            weight = _evidence_weight(hypothesis)
            if weight > 0:
                mechanism = hypothesis.proposed_mechanism
                weights[mechanism] = max(weights.get(mechanism, 0.0), weight)
    total = sum(weights.values())
    probabilities = (weight / total for weight in weights.values())
    return len(weights), sum((-probability * log2(probability) for probability in probabilities), 0.0)


def compress_mechanism_chain(steps: Sequence[str], *, max_links: int = 5) -> tuple[str, ...]:
    """Compress a mechanism chain by removing duplicates and bounding length without padding."""
    out: list[str] = []
    seen: set[str] = set()
    for step in steps:
        clean = step.strip()
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
        if len(out) >= max_links:
            break
    return tuple(out)


def _conciseness_score(chain: Sequence[str]) -> float:
    n = len(chain)
    if n == 0:
        return 0.0
    if n <= 4:
        return 1.0
    if n == 5:
        return 0.85
    return max(0.3, 1.0 - 0.15 * (n - 4))


def _make_hypothesis(
    comparison: CounterfactualComparison,
    *,
    proposed_mechanism: str,
    mechanism_chain: Sequence[str],
    supporting_fact_ids: Sequence[str],
    distinguishing_fact_ids: Sequence[str],
    falsification_outcome: FalsificationOutcome,
    counterexamples_found: Sequence[str],
    evidence: _Evidence,
    learner_rating: int | None,
    registry: Registry,
) -> ExplanationHypothesis:
    chain = compress_mechanism_chain(mechanism_chain)
    concept = next((c for c in registry.concepts if c.concept_id == evidence.concept), None)
    tested = evidence.controls_for + evidence.controls_against
    hid = identity_digest(
        "explanation_hypothesis",
        comparison.comparison_id,
        proposed_mechanism,
        chain,
    )
    return ExplanationHypothesis(
        hypothesis_id=hid,
        comparison_id=comparison.comparison_id,
        proposed_mechanism=proposed_mechanism,
        mechanism_chain=chain,
        supporting_fact_ids=tuple(supporting_fact_ids),
        distinguishing_fact_ids=tuple(distinguishing_fact_ids),
        falsification_outcome=falsification_outcome,
        counterexamples_found=tuple(counterexamples_found),
        score_components={
            "factual_correctness": round(sum(evidence.statements) / len(evidence.statements), 4),
            "specificity": round(_specificity(chain[:evidence.core_links], comparison), 4),
            "contrastiveness": round(evidence.separation, 4),
            "consequence": round(evidence.consequence, 4),
            # No tested control leaves this at one half. It never reaches certainty.
            "counterexample_resistance": round((evidence.controls_for + 1) / (tested + 2), 4),
            "learner_appropriateness": round(_learner_fit(evidence.concept, learner_rating), 4),
            "transferability": round(_transferability(
                concept, falsification_outcome == FalsificationOutcome.REFUTED), 4),
            "conciseness": round(_conciseness_score(chain), 4),
        },
    )


def rank_hypotheses(hypotheses: Sequence[ExplanationHypothesis]) -> tuple[ExplanationHypothesis, ...]:
    """Order by composite score. Ties use the mechanism name, never fixture or comparison identity."""
    return tuple(sorted(hypotheses, key=lambda h: (-hypothesis_composite_score(h), h.proposed_mechanism)))


def generate_and_rank_hypotheses(
    comparison: CounterfactualComparison,
    *,
    history: PositionHistory | None = None,
    action_a: DecisionAction | None = None,
    action_b: DecisionAction | None = None,
    resource_accesses: Sequence[ResourceAccess] = (),
    threats: Sequence[ThreatEvidence] = (),
    learner_rating: int | None = None,
) -> tuple[ExplanationHypothesis, ...]:
    """Generate competing hypotheses across families and rank by all 8 Algorithm 5 criteria.

    Scores come from the comparison's evidence. ``learner_rating`` moves only learner appropriateness.

    Never stops at the first plausible hit; explicitly tests and penalizes uncontrastive
    or control-refuted distractor hypotheses.
    """
    candidates: list[ExplanationHypothesis] = []
    settings = load_settings()
    active = settings.concepts_registry.active_concept_ids()
    diff_ids = tuple(d.diff_id for d in comparison.immediate_diffs)
    proven_mate_contrast = False

    # ------------------------------------------------------------------
    # Family 1: Immediate Mating Threat & Mate Prevention (e.g., Case A)
    # ------------------------------------------------------------------
    for test in comparison.same_response_tests:
        reply_uci = test["reply_uci"]
        threat_ids = tuple(t.threat_id for t in threats if t.threat_move_uci == reply_uci)
        target_sq = test["target_square"]
        a_mate = bool(test["after_a"].get("is_checkmate"))
        b_mate = bool(test["after_b"].get("is_checkmate"))
        if "mating_threat" in active and a_mate != b_mate:
            proven_mate_contrast = True
            unsafe_id = comparison.candidate_a_id if a_mate else comparison.candidate_b_id
            safe_id = comparison.candidate_b_id if a_mate else comparison.candidate_a_id
            safe_info = test["after_b"] if a_mate else test["after_a"]
            how_stopped = (
                f"blocks_or_prevents_legality_of:{reply_uci}"
                if not safe_info.get("legal")
                else f"allows_a_legal_defense_after:{reply_uci}"
            )
            ctrl_notes = [c for c in comparison.minimal_controls
                          if "legal_control:" in c and f"|allows_non_mating:{reply_uci}|" in c]
            chain = [
                f"{unsafe_id}_allows_immediate_checkmate:{reply_uci}",
                f"{safe_id}_{how_stopped}",
                f"target_square:{target_sq}_is_decisive_mating_point",
            ]
            if ctrl_notes:
                chain.append(f"confirmed_by_{ctrl_notes[0]}")
            candidates.append(
                _make_hypothesis(
                    comparison,
                    proposed_mechanism=f"prevents_mating_threat_{reply_uci}",
                    mechanism_chain=chain,
                    supporting_fact_ids=diff_ids + threat_ids,
                    distinguishing_fact_ids=threat_ids or diff_ids[:1],
                    falsification_outcome=FalsificationOutcome.SURVIVED,
                    counterexamples_found=(),
                    evidence=_Evidence("mating_threat", (True, True), 1.0, 1.0,
                                       controls_for=len(ctrl_notes), core_links=3),
                    learner_rating=learner_rating,
                    registry=settings.concepts_registry,
                )
            )

            # Improvements in development or central control can coexist with
            # the mate. The actual reply refutes either as a sufficient defense.
            if history is not None:
                side = history.current_position.turn
                for diff in comparison.immediate_diffs:
                    if diff.feature_kind != "POSITIONAL_FEATURE_DIFF":
                        continue
                    unsafe, safe = diff.a_preserves_b_loses, diff.b_preserves_a_loses
                    if b_mate:
                        unsafe, safe = safe, unsafe
                    for concept in sorted(active & {"central_control", "piece_development"}):
                        prefix = f"feature:{side}:{concept}["
                        higher = next((feature for feature in unsafe if feature.startswith(prefix)), None)
                        lower = next((feature for feature in safe if feature.startswith(prefix)), None)
                        if higher is None or lower is None:
                            continue
                        if float(higher.rsplit("=", 1)[1]) <= float(lower.rsplit("=", 1)[1]):
                            continue
                        candidates.append(_make_hypothesis(
                            comparison,
                            proposed_mechanism=f"{concept}_prevents_{reply_uci}",
                            mechanism_chain=(f"{unsafe_id}:{higher}", f"{safe_id}:{lower}"),
                            supporting_fact_ids=(diff.diff_id, *threat_ids),
                            distinguishing_fact_ids=(),
                            falsification_outcome=FalsificationOutcome.REFUTED,
                            counterexamples_found=(f"{unsafe_id}_allows_immediate_checkmate:{reply_uci}",),
                            # The feature exists, but the branch that has more of it is the one that gets mated.
                            evidence=_Evidence(concept, (True, False), 0.0, 0.0, controls_against=1),
                            learner_rating=learner_rating,
                            registry=settings.concepts_registry,
                        ))

            # Competing distractor hypothesis: "attacks the mating piece" (e.g. attacking Qh5)
            # Check whether BOTH action_a and action_b attack the mating piece's origin square!
            if ("defended_target_capture" in active and history is not None and action_a is not None
                    and action_b is not None and action_a.move_uci and action_b.move_uci):
                attacker_sq = chess.Move.from_uci(reply_uci).from_square
                root_b = board_from_history(history)
                mover = root_b.turn
                ba = root_b.copy(stack=False)
                ba.push(chess.Move.from_uci(action_a.move_uci))
                bb = root_b.copy(stack=False)
                bb.push(chess.Move.from_uci(action_b.move_uci))
                a_attacks_piece = bool(ba.attackers(mover, attacker_sq))
                b_attacks_piece = bool(bb.attackers(mover, attacker_sq))
                if a_attacks_piece and b_attacks_piece:
                    # Uncontrastive! Both moves attack the piece, yet one gets mated!
                    candidates.append(
                        _make_hypothesis(
                            comparison,
                            proposed_mechanism=f"attacks_threatening_piece_on_{chess.square_name(attacker_sq)}",
                            mechanism_chain=(
                                f"both_{comparison.candidate_a_id}_and_{comparison.candidate_b_id}_attack_{chess.square_name(attacker_sq)}",
                                f"attacking_{chess.square_name(attacker_sq)}_fails_to_prevent_{reply_uci}",
                            ),
                            supporting_fact_ids=diff_ids[:1],
                            distinguishing_fact_ids=(),
                            falsification_outcome=FalsificationOutcome.REFUTED,
                            counterexamples_found=(
                                f"non_contrastive:{unsafe_id}_also_attacks_{chess.square_name(attacker_sq)}_yet_allows_{reply_uci}",
                                *tuple(ctrl_notes[:1]),
                            ),
                            # Both moves attack the piece, so the attack separates nothing.
                            evidence=_Evidence("defended_target_capture", (True, False), 0.0, 0.0, controls_against=1),
                            learner_rating=learner_rating,
                            registry=settings.concepts_registry,
                        )
                    )

    # ------------------------------------------------------------------
    # Family 2: Lost Square Control / Tactical Refutation Availability (e.g., Case B)
    # ------------------------------------------------------------------
    for test in comparison.same_response_tests:
        reply_uci = test["reply_uci"]
        threat_ids = tuple(t.threat_id for t in threats if t.threat_move_uci == reply_uci)
        target_sq = test["target_square"]
        caps_a = tuple(test["after_a"].get("nonnegative_see_captures_of_reply_piece", ()))
        caps_b = tuple(test["after_b"].get("nonnegative_see_captures_of_reply_piece", ()))
        d_a = tuple(test["after_a"].get("double_attack_targets", ()))
        d_b = tuple(test["after_b"].get("double_attack_targets", ()))
        if ("double_attack" not in active or proven_mate_contrast
                or not (test["after_a"].get("legal") and test["after_b"].get("legal"))):
            continue
        if (caps_b and not caps_a and d_a) or (caps_a and not caps_b and d_b):
            if len(caps_b) > len(caps_a):
                losing_id, keeping_id = comparison.candidate_a_id, comparison.candidate_b_id
                key_cap = caps_b[0]
                targets = d_a or d_b
                followup = test["after_a"].get("safe_escape_and_opponent_followup")
            else:
                losing_id, keeping_id = comparison.candidate_b_id, comparison.candidate_a_id
                key_cap = caps_a[0]
                targets = d_b or d_a
                followup = test["after_b"].get("safe_escape_and_opponent_followup")

            non_castle_controls = [
                c for c in comparison.minimal_controls if "non_castling_control:true" in c
                and f"after_reply:{reply_uci}|" in c and f"preserves_capture:{key_cap}|" in c
            ]
            chain = [
                f"{losing_id}_lacks_legal_capture_on_{target_sq}:{key_cap}",
                f"opponent_reply:{reply_uci}_double_attacks:{','.join(targets)}",
                f"{keeping_id}_preserves_legal_capture:{key_cap}_against_{reply_uci}",
            ]
            if followup:
                chain.append(
                    f"after_{losing_id}_escape:{followup['defense_move_uci']}_meets_{followup['opponent_followup_uci']}"
                )
            core_links = len(chain)
            consequence = _TACTICAL_EFFECT
            if followup and history is not None:
                root = board_from_history(history)
                side = root.turn
                root.push_uci(losing_id.removeprefix("play:"))
                lost = material_balance(root, side) - followup["resulting_material_balance"]
                consequence += (1 - _TACTICAL_EFFECT) * min(1.0, max(0, lost) / 9)
            if non_castle_controls:
                chain.append(f"isolated_by_{non_castle_controls[0]}")

            candidates.append(
                _make_hypothesis(
                    comparison,
                    proposed_mechanism=f"lost_control_of_{target_sq}_enabling_{reply_uci}_double_attack",
                    mechanism_chain=chain,
                    supporting_fact_ids=diff_ids + threat_ids,
                    distinguishing_fact_ids=threat_ids or diff_ids,
                    falsification_outcome=FalsificationOutcome.SURVIVED,
                    counterexamples_found=(),
                    evidence=_Evidence("double_attack", (True, True, True), _separation(set(caps_a), set(caps_b)),
                                       consequence, controls_for=len(non_castle_controls), core_links=core_links),
                    learner_rating=learner_rating,
                    registry=settings.concepts_registry,
                )
            )

            # Competing distractor hypothesis: "castling king safety" when one candidate is castling
            # and a non-castling legal control (e.g. 5.h3) achieves the EXACT SAME refutation!
            if (
                "king_pawn_shelter" in active
                and history is not None
                and action_a is not None
                and action_b is not None
                and action_a.move_uci
                and action_b.move_uci
            ):
                root_b = board_from_history(history)
                a_castle = root_b.is_castling(chess.Move.from_uci(action_a.move_uci))
                b_castle = root_b.is_castling(chess.Move.from_uci(action_b.move_uci))
                if (a_castle != b_castle) and non_castle_controls:
                    candidates.append(
                        _make_hypothesis(
                            comparison,
                            proposed_mechanism="castling_king_safety_refutes_reply",
                            mechanism_chain=(
                                f"{keeping_id}_castles_king_to_safety",
                                f"falsified_because_non_castling_{non_castle_controls[0]}_also_allows_{key_cap}",
                            ),
                            supporting_fact_ids=diff_ids[:1],
                            distinguishing_fact_ids=(),
                            falsification_outcome=FalsificationOutcome.REFUTED,
                            counterexamples_found=tuple(non_castle_controls[:2]),
                            # Castling happened, but quiet moves that do not castle refute the reply too.
                            evidence=_Evidence("king_pawn_shelter", (True, False), 1 / (1 + len(non_castle_controls)),
                                               0.0, controls_against=len(non_castle_controls)),
                            learner_rating=learner_rating,
                            registry=settings.concepts_registry,
                        )
                    )

    # ------------------------------------------------------------------
    # Family 3: Positional Flexibility & Legal Move Availability (e.g., Case C)
    # ------------------------------------------------------------------
    legality_diffs = [
        d
        for d in comparison.immediate_diffs
        if d.legality_matrix
        and any(
            d.legality_matrix[comparison.candidate_a_id].get(tok)
            != d.legality_matrix[comparison.candidate_b_id].get(tok)
            for tok in d.legality_matrix.get(comparison.candidate_a_id, {})
        )
    ]
    if legality_diffs and "square_occupation_flexibility" in active and not proven_mate_contrast:
        ld = legality_diffs[-1]
        mat_a = ld.legality_matrix[comparison.candidate_a_id]
        mat_b = ld.legality_matrix[comparison.candidate_b_id]
        only_a = sorted(tok for tok in mat_a if mat_a[tok] and not mat_b.get(tok, False))
        only_b = sorted(tok for tok in mat_b if mat_b[tok] and not mat_a.get(tok, False))
        shared_legal = sorted(tok for tok in mat_a if mat_a[tok] and mat_b.get(tok, False))

        chain = []
        if only_a:
            chain.append(f"{comparison.candidate_a_id}_preserves_legal_resources:{','.join(only_a[:4])}")
        if only_b:
            chain.append(f"{comparison.candidate_b_id}_enables_legal_resources:{','.join(only_b[:4])}")
        if shared_legal:
            chain.append(f"both_preserve_legal_resources:{','.join(shared_legal[:4])}")
        if resource_accesses:
            chain.append(f"verified_resource_access_states:{len(resource_accesses)}")

        candidates.append(
            _make_hypothesis(
                comparison,
                proposed_mechanism="positional_flexibility_and_resource_availability_tradeoff",
                mechanism_chain=chain,
                supporting_fact_ids=(ld.diff_id, *(r.resource_id for r in resource_accesses[:4])),
                distinguishing_fact_ids=(ld.diff_id,),
                falsification_outcome=FalsificationOutcome.SURVIVED,
                counterexamples_found=(),
                evidence=_Evidence(
                    "square_occupation_flexibility", (True,),
                    _separation({tok for tok in mat_a if mat_a[tok]}, {tok for tok in mat_b if mat_b[tok]}),
                    _UNPROVEN_EFFECT,
                ),
                learner_rating=learner_rating,
                registry=settings.concepts_registry,
            )
        )

    if "checking_move" in active and not proven_mate_contrast:
        tolerance = settings.thresholds.practical_tolerance_e
        for test in comparison.same_response_tests:
            gap = test.get("fixed_reply_a_minus_b_expected_score")
            if gap is None or abs(gap) < tolerance:
                continue
            stronger, weaker = ("after_a", "after_b") if gap > 0 else ("after_b", "after_a")
            a_reply, b_reply = test[stronger], test[weaker]
            resource = a_reply.get("searched_resource")
            if not resource:
                continue
            move = resource["move_uci"]
            if move not in a_reply["checking_defenses"] or move in b_reply["checking_defenses"]:
                continue
            supports = (resource["search_id"], b_reply["fixed_reply_probe"]["search_id"])
            reply = test["reply_uci"]
            candidates.append(_make_hypothesis(
                comparison,
                proposed_mechanism=f"checking_resource_{move}_after_{reply}",
                mechanism_chain=(f"fixed_reply:{reply}", f"only_one_branch_has_check:{move}",
                                 "matched_search_estimate_supports_checking_resource"),
                supporting_fact_ids=supports,
                distinguishing_fact_ids=supports,
                falsification_outcome=FalsificationOutcome.REQUIRES_QUALIFICATION,
                counterexamples_found=(),
                # A larger measured gap comes closer to a decided outcome.
                evidence=_Evidence("checking_move", (True, True), 1.0,
                                   _TACTICAL_EFFECT + (1 - _TACTICAL_EFFECT) * min(1.0, abs(gap))),
                learner_rating=learner_rating,
                registry=settings.concepts_registry,
            ))

    # Separate evidenced structural mechanisms. Mobility and square occupation
    # overlap the legal-resource hypothesis, and raw aggregate changes alone
    # do not explain why a move works.
    structural_concepts = active & {
        "bishop_pair", "open_file", "semi_open_file", "outpost_square",
        "isolated_pawn", "doubled_pawns", "passed_pawn", "connected_pawns",
        "backward_pawn", "king_pawn_shelter", "open_lines_near_king",
        "king_opposition", "rook_behind_passed_pawn",
    }
    structural_groups = {
        "open_file": "file_access",
        "semi_open_file": "file_access",
        "connected_pawns": "pawn_connectivity",
        "isolated_pawn": "pawn_connectivity",
    }
    if not proven_mate_contrast:
        for diff in comparison.immediate_diffs:
            if diff.feature_kind != "POSITIONAL_FEATURE_DIFF" or not diff.ranking_blind:
                continue
            by_concept: dict[str, list[str]] = {}
            seen: dict[str, dict[str, set]] = {}
            lead: dict[str, str] = {}
            for action_id, descriptors in (
                (comparison.candidate_a_id, diff.a_preserves_b_loses),
                (comparison.candidate_b_id, diff.b_preserves_a_loses),
            ):
                for descriptor in descriptors:
                    concept = descriptor.partition("[")[0].split(":")[-1]
                    if concept in structural_concepts and descriptor.startswith("feature:"):
                        group = structural_groups.get(concept, concept)
                        by_concept.setdefault(group, []).append(f"{action_id}:{descriptor}")
                        lead.setdefault(group, concept)
                        label, _, squares = descriptor.partition("[")
                        seen.setdefault(group, {}).setdefault(action_id, set()).update(
                            (label, square) for square in squares.partition("]")[0].split(","))
            for concept, chain in sorted(by_concept.items()):
                candidates.append(_make_hypothesis(
                    comparison,
                    proposed_mechanism=f"structural_{concept}_tradeoff",
                    mechanism_chain=chain,
                    supporting_fact_ids=(diff.diff_id,),
                    distinguishing_fact_ids=(diff.diff_id,),
                    falsification_outcome=FalsificationOutcome.REQUIRES_QUALIFICATION,
                    counterexamples_found=(),
                    evidence=_Evidence(
                        lead[concept], (True,),
                        _separation(seen[concept].get(comparison.candidate_a_id, set()),
                                    seen[concept].get(comparison.candidate_b_id, set())),
                        _UNPROVEN_EFFECT,
                    ),
                    learner_rating=learner_rating,
                    registry=settings.concepts_registry,
                ))

    distinct: dict[str, ExplanationHypothesis] = {}
    for hypothesis in rank_hypotheses(candidates):
        distinct.setdefault(hypothesis.proposed_mechanism, hypothesis)
    return tuple(distinct.values())


def pair_ranking(comparison: CounterfactualComparison, searches: Sequence[SearchResult]) -> RankingVerdict:
    """Two complete rounds, with identical settings and budgets within each pair."""
    ids = {comparison.candidate_a_id, comparison.candidate_b_id}
    rounds = []
    if len(ids) != 2 or len(searches) != 4 or len({s.search_id for s in searches}) != 4:
        return RankingVerdict.UNRESOLVED
    previous_budget = 0
    for phase in (3, 4):
        batch = [s for s in searches if s.phase == phase]
        if (len(batch) != 2 or batch[0].node_budget != batch[1].node_budget
                or batch[0].node_budget <= previous_budget):
            return RankingVerdict.UNRESOLVED
        previous_budget = batch[0].node_budget
        scores = {}
        for s in batch:
            if (s.root_history_id != comparison.root_history_id or s.status != "COMPLETE"
                    or s.engine_config != searches[0].engine_config or s.nodes_searched <= 0
                    or s.multipv_requested != 1 or len(s.lines) != 1 or not s.lines[0].moves_uci
                    or s.root_position_id != searches[0].root_position_id
                    or s.restricted_root_move != s.lines[0].moves_uci[0]
                    or s.lines[0].evaluation.bound_type != "EXACT"
                    or s.lines[0].evaluation.perspective != "DECISION_MAKER"
                    or s.lines[0].evaluation.expected_score is None):
                return RankingVerdict.UNRESOLVED
            scores["play:" + s.restricted_root_move] = s.lines[0].evaluation
        if scores.keys() != ids:
            return RankingVerdict.UNRESOLVED
        rounds.append(scores)
    ref, target = sorted(ids, key=lambda i: rounds[-1][i].expected_score, reverse=True)
    stability = evaluate_search_stability(comparison.decision_id, ref_action_id=ref,
        target_action_id=target, phase_evals=rounds, phase_results=searches)
    if stability.stability_class == StabilityClass.SEARCH_PREFERRED:
        return RankingVerdict.STABLE_SEARCH_PREFERENCE
    if stability.stability_class == StabilityClass.WITHIN_PRACTICAL_TOLERANCE:
        return RankingVerdict.PRACTICALLY_CLOSE
    return RankingVerdict.UNRESOLVED


def assess_mechanism_strength(
    hypotheses: Sequence[ExplanationHypothesis],
    comparison: CounterfactualComparison,
    *,
    objective_available: bool = False,
    searches: Sequence[SearchResult] = (),
    history: PositionHistory | None = None,
) -> PermittedClaimStrength:
    """Map surviving hypotheses and comparison evidence to epistemic PermittedClaimStrength.

    Never claims objective superiority when objective_available=False.
    Emits UNESTABLISHED when no surviving hypothesis separates (A, B).
    """
    surviving = [
        h
        for h in hypotheses
        if h.falsification_outcome
        in (FalsificationOutcome.SURVIVED, FalsificationOutcome.REQUIRES_QUALIFICATION)
        and h.distinguishing_fact_ids
    ]
    ranking = pair_ranking(comparison, searches) if objective_available else RankingVerdict.UNAVAILABLE
    if not surviving:
        return PermittedClaimStrength(
            ranking_verdict=ranking,
            mechanism_status=MechanismStatus.UNESTABLISHED,
            attribution_status=AttributionStatus.UNESTABLISHED,
        )

    top = surviving[0]
    has_mate_difference = any(
        bool(t["after_a"].get("is_checkmate")) != bool(t["after_b"].get("is_checkmate"))
        for t in comparison.same_response_tests
    )
    if (has_mate_difference and top.falsification_outcome == FalsificationOutcome.SURVIVED
            and history is not None and history.history_id == comparison.root_history_id):
        # This proves only that one candidate permits immediate mate. It cannot
        # establish a global ranking or winning utility for the other candidate.
        outcomes = []
        for aid in (comparison.candidate_a_id, comparison.candidate_b_id):
            child = advance_history(history, aid.removeprefix("play:"))
            proof = prove_forced_mate(child, horizon_plies=1)
            if not verify_proof_certificate(child, proof).passed:
                break
            outcomes.append(proof.verdict)
        if set(outcomes) == {ProofVerdict.PROVED, ProofVerdict.DISPROVED_WITHIN_HORIZON}:
            return PermittedClaimStrength(
                ranking_verdict=ranking,
                mechanism_status=MechanismStatus.PROVEN_BOUNDED_CONSEQUENCE,
                attribution_status=AttributionStatus.EXACT_OUTCOME_EXPLANATION,
            )

    return PermittedClaimStrength(
        ranking_verdict=ranking,
        mechanism_status=MechanismStatus.VERIFIED_BOARD_DIFFERENCE,
        attribution_status=AttributionStatus.ILLUSTRATIVE_DIFFERENCE,
    )


__all__ = [
    "CONCEPT_BANDS",
    "SCORE_WEIGHTS",
    "assess_mechanism_strength",
    "compress_mechanism_chain",
    "generate_and_rank_hypotheses",
    "hypothesis_composite_score",
    "hypothesis_diversity",
    "rank_hypotheses",
]
