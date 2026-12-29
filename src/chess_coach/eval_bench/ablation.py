"""Paired, cumulative evaluation on shared, immutable oracle observations."""

from __future__ import annotations

import statistics
import time
from collections import Counter
from dataclasses import dataclass, field

import chess
import psutil

from chess_coach.claims import compile_approved_claims
from chess_coach.comm_plan import PlanSelectionBinding, build_candidate_plans, select_plan_deterministic
from chess_coach.contracts.chess_domain import AnalysisBranch, PlayerProfile, identity_digest
from chess_coach.contracts.communication import ApprovedClaim, EvidenceFact
from chess_coach.contracts.epistemic import (
    AttributionStatus, EvalType, EvidenceTag, FalsificationOutcome, MechanismStatus, ProofVerdict,
    Quantifier, RankingVerdict, Scope, Source, StabilityClass, Status,
)
from chess_coach.contracts.reasoning import ExplanationHypothesis
from chess_coach.counterfactual import compare_counterfactual
from chess_coach.difficulty import shannon_entropy_bits
from chess_coach.education import build_four_level_lesson, load_active_teaching_concepts
from chess_coach.evidence import build_explanation_certificate
from chess_coach.falsification import falsify_hypothesis
from chess_coach.hypotheses import generate_and_rank_hypotheses
from chess_coach.plans import compute_resource_cost
from chess_coach.positional import diff_positional_features
from chess_coach.proof.checker import verify_proof_certificate
from chess_coach.proof.prover import prove_forced_mate
from chess_coach.renderer import render_explanation_plan
from chess_coach.report_audit import audit_and_seal_report
from chess_coach.state import advance_history, board_from_history, canonical_fide_key, enumerate_decision_actions
from chess_coach.tactics import extract_tactical_evidence
from chess_coach.tactics.contrast import allows_mate_in_one, detect_new_immediate_contrast
from chess_coach.verify import verify_explanation_certificate

STAGES = {
    "A": "Stockfish evaluations and PVs",
    "B": "Deterministic commentary",
    "C": "Maia-3 policy and entropy",
    "D": "Tactical and positional comparison",
    "E": "Contrastive resource discovery",
    "F": "Falsification, proof and independent certificate checks",
    "G": "Rating-adapted teaching",
    "H": "Paid plan selection",
    "I": "Experimental modules",
}


# Predeclared per-decision deadline, inclusive of the shared oracle calls.
# Charge actual elapsed times and censor a result if it missed the deadline.
DEADLINE_MS = 2000
STAGE_I_FEATURE = "candidate_restricted_checking_move_cost"
STAGE_I_PROTOCOL = ("Reuse the same complete phase-1 MultiPV root search. Compare finite expected scores "
                    "for examined legal checking moves against all examined finite root candidates. "
                    "Charge incremental computation to the common deadline. No claim is published or promoted.")


class BudgetExceeded(Exception):
    """The current arm did not deliver an answer within the shared budget."""


@dataclass
class Observation:
    fixture: str
    nodes: int
    cumulative_ms: float
    stages: dict = field(default_factory=dict)
    cpu_ms: float = 0.0
    abstention: str | None = None
    evidence: dict = field(default_factory=dict)

    def record(self, stage, started, **metrics):
        started, cpu_start = started
        self.cpu_ms += (time.process_time() - cpu_start) * 1000
        self.cumulative_ms += (time.perf_counter() - started) * 1000
        if self.cumulative_ms > DEADLINE_MS:
            self.abstention = f"Stage {stage} exceeded the shared deadline"
            raise BudgetExceeded
        self.stages[stage] = dict(metrics, elapsed_ms=round(self.cumulative_ms, 4),
                                  cpu_ms=round(self.cpu_ms, 4), python_rss_bytes=psutil.Process().memory_info().rss)


def rooted_variations(history, searches):
    """Restore the first move of child searches only when both root identifiers match."""
    root = (history.history_id, history.current_position.position_id)
    prefixes = None
    for search in searches:
        key = (search.root_history_id, search.root_position_id)
        if key == root:
            prefix = ()
        elif search.phase == 4:
            if prefixes is None:
                prefixes = {}
                for move in board_from_history(history).legal_moves:
                    child = advance_history(history, move.uci())
                    prefixes[child.history_id, child.current_position.position_id] = (move.uci(),)
            prefix = prefixes.get(key)
        else:
            prefix = None
        for line in search.lines:
            yield prefix + line.moves_uci if prefix is not None and line.moves_uci else ()


def replay_pv(history, moves):
    board = chess.Board(history.starting_fen)
    for raw in (*history.moves_uci, *moves):
        try:
            move = chess.Move.from_uci(raw)
        except ValueError:
            return False
        if move not in board.legal_moves:
            return False
        board.push(move)
    return bool(moves)


def _binding(hist, fp, rating):
    return PlanSelectionBinding(game_id=hist.history_id, position_id=hist.current_position.position_id,
        analysis_revision=1, player_profile_hash=identity_digest(rating), evidence_set_hash=fp)


def seal_selection(hist, fp, claims, selection):
    plan = selection.selected_plan
    draft = render_explanation_plan(
        plan, claims, style_id=selection.selected_style_id, detail_level=selection.selected_detail_level,
    )
    return audit_and_seal_report(draft=draft, plan=plan,
        approved_claims=claims, decision_id=hist.history_id, selection_provider=selection.provider,
        root_history=hist, expected_fingerprint=fp)


def _report(hist, fp, claims, rating):
    plans = build_candidate_plans(binding=_binding(hist, fp, rating), approved_claims=claims, learner_rating=rating)
    return seal_selection(hist, fp, claims, select_plan_deterministic(plans))


def observe(fx, hist, analysis, sf_ms, sf_cpu, policy, policy_ms, policy_cpu, concepts, node_budget, *,
            stage_h=None, stage_i_pilot=False):
    """Each arm pays for all ancestors. An overrun prevents delivery for this and later arms."""
    row = Observation(fx.fixture_id, analysis.nodes_spent, sf_ms, cpu_ms=sf_cpu)
    if row.nodes > node_budget:
        row.abstention = "Stockfish exceeded the shared node budget"
        return row
    try:
        return _run_arms(row, fx, hist, analysis, policy, policy_ms, policy_cpu, concepts, stage_h, stage_i_pilot)
    except BudgetExceeded:
        return row


def _build_verified_branch(hist, decision_id: str, root_action, pv_moves: tuple[str, ...]) -> AnalysisBranch | None:
    if not pv_moves or pv_moves[0] != root_action.move_uci:
        return None
    board = board_from_history(hist)
    root_mv = chess.Move.from_uci(pv_moves[0])
    if root_mv not in board.legal_moves:
        return None
    board.push(root_mv)
    cont_uci: list[str] = []
    cont_san: list[str] = []
    for raw in pv_moves[1:]:
        mv = chess.Move.from_uci(raw)
        if mv not in board.legal_moves:
            break
        cont_san.append(board.san(mv))
        cont_uci.append(raw)
        board.push(mv)
    term_pos_id = identity_digest(canonical_fide_key(board), board.halfmove_clock, board.fullmove_number)
    return AnalysisBranch(
        branch_id=identity_digest("branch", decision_id, root_action.action_id, cont_uci)[:24],
        root_position_id=hist.current_position.position_id,
        root_history_id=hist.history_id,
        decision_id=decision_id,
        root_action=root_action,
        continuation_uci=tuple(cont_uci),
        continuation_san=tuple(cont_san),
        terminal_position_id=term_pos_id,
        provenance=Source.STOCKFISH_SEARCH,
        replayed_legally=True,
    )


def _select_paired_searches(analysis, cand_a_id: str, cand_b_id: str):
    """Match adaptive root confirmations, excluding phase 4 reply searches."""
    by_phase: dict[int, list] = {3: [], 5: []}
    for sr in analysis.search_results:
        if (
            sr.phase in by_phase
            and sr.status == "COMPLETE"
            and sr.multipv_requested == 1
            and sr.restricted_root_move is not None
            and f"play:{sr.restricted_root_move}" in (cand_a_id, cand_b_id)
            and len(sr.lines) == 1
            and sr.lines[0].moves_uci
        ):
            by_phase[sr.phase].append(sr)
    if any(len(pair) != 2 for pair in by_phase.values()):
        return ()
    if len({(s.root_history_id, s.root_position_id) for pair in by_phase.values() for s in pair}) != 1:
        return ()
    p3 = {f"play:{s.restricted_root_move}": s for s in by_phase[3]}
    p5 = {f"play:{s.restricted_root_move}": s for s in by_phase[5]}
    if set(p3) != {cand_a_id, cand_b_id} or set(p5) != {cand_a_id, cand_b_id}:
        return ()
    if p3[cand_a_id].node_budget != p3[cand_b_id].node_budget:
        return ()
    if p5[cand_a_id].node_budget != p5[cand_b_id].node_budget:
        return ()
    if p5[cand_a_id].node_budget <= p3[cand_a_id].node_budget:
        return ()
    return (p3[cand_a_id], p3[cand_b_id], p5[cand_a_id], p5[cand_b_id])


def _cost_arm(row, board, analysis):
    start = (time.perf_counter(), time.process_time())
    candidates = {}
    screening = next((search for search in analysis.search_results if search.phase == 1 and search.status == "COMPLETE"), None)
    if screening is not None:
        candidates = {line.moves_uci[0]: line.evaluation.expected_score for line in screening.lines
                      if line.moves_uci and line.evaluation.eval_type == EvalType.ENGINE_FINITE_EVALUATION
                      and line.evaluation.expected_score is not None}
    if len(candidates) < 2:
        row.abstention = "Stage I lacks comparable finite root candidates"
        return
    cost = compute_resource_cost(analysis.decision_id, "gives_check", candidates,
                                 lambda uci: board.gives_check(chess.Move.from_uci(uci)),
                                 total_legal_actions=board.legal_moves.count())
    row.evidence["stage_i_resource_cost"] = cost.model_dump(mode="json")
    if cost.cost_value is None:
        row.abstention = "Stage I checking goal was not witnessed in examined candidates"
        return
    row.record("I", start, candidate_count=len(candidates), goal_candidate_count=len(cost.qualifying_subset_ids),
               cost_expected_score=cost.cost_value)


def _run_arms(row, fx, hist, analysis, policy, policy_ms, policy_cpu, concepts, stage_h, stage_i_pilot=False):
    start = (time.perf_counter(), time.process_time())
    lines = list(rooted_variations(hist, analysis.search_results))
    legal = [replay_pv(hist, moves) for moves in lines]
    if not lines:
        row.abstention = "No principal variations"
        return row
    row.record("A", start, variations=len(lines), illegal=legal.count(False))
    if not all(legal):
        row.abstention = "Illegal variation"
        return row
    start = (time.perf_counter(), time.process_time())
    actions = {a.action_id: a for a in enumerate_decision_actions(hist) if a.action_id.startswith("play:")}
    played = actions["play:" + fx.played_move_uci]
    alternatives = [actions["play:" + moves[0]] for moves in lines
                    if moves[0] != played.move_uci]
    fp = identity_digest(hist.history_id, [r.search_id for r in analysis.search_results])
    board = board_from_history(hist)
    fact_id = identity_digest(fp, played.action_id)

    # Determine canonical comparison pair ONCE from Stage A search (never altered later)
    ref_action_id = analysis.reference_action_id if analysis.reference_action_id in actions else (
        "play:" + lines[0][0]
    )
    if alternatives:
        if ref_action_id != played.action_id:
            pair_a, pair_b = actions[ref_action_id], played
        else:
            pair_a, pair_b = played, alternatives[0]
    else:
        pair_a, pair_b = played, None

    # Stage B: Deterministic commentary beyond mere legality — surfaces richest independently
    # verified immediate board predicate plus Rule-1 unlinked ranking preference when available.
    played_child = board.copy()
    played_child.push_uci(played.move_uci)
    pair_b_allows_mate = False
    if pair_b is not None and played.action_id == pair_a.action_id:
        pair_b_child = board.copy()
        pair_b_child.push_uci(pair_b.move_uci)
        pair_b_allows_mate = allows_mate_in_one(pair_b_child)
    if played_child.is_checkmate():
        stage_b_pred = "mate_in_one_threat"
    elif played_child.is_check():
        stage_b_pred = "checking_move"
    elif not played_child.is_game_over() and not allows_mate_in_one(played_child) and pair_b_allows_mate:
        stage_b_pred = "prevents_mate_in_one"
    else:
        stage_b_pred = "legal_move"

    stage_b_claims: list[ApprovedClaim] = []
    stage_b_has_ranking = False
    reg_b = analysis.regret_board
    if (
        pair_b is not None
        and analysis.stability.stability_class == StabilityClass.SEARCH_PREFERRED
        and analysis.stability.ranking_stable
        and analysis.stability.signed_gap_stable
        and reg_b is not None
        and reg_b.reference_action_id == pair_a.action_id
        and reg_b.action_id == pair_b.action_id
        and reg_b.r_e_signed is not None
        and reg_b.r_e_signed > 0
        and not reg_b.ranking_contradiction_detected
    ):
        stage_b_has_ranking = True
        rank_slots: dict[str, str | int | float] = {
            "candidate_a": pair_a.action_id,
            "candidate_b": pair_b.action_id,
            "ranking_verdict": RankingVerdict.STABLE_SEARCH_PREFERENCE.value,
            "stability_class": analysis.stability.stability_class.value,
        }
        if reg_b.r_lower is not None and reg_b.r_upper is not None:
            rank_slots["regret_lower"] = round(reg_b.r_lower, 4)
            rank_slots["regret_upper"] = round(reg_b.r_upper, 4)
        stage_b_claims.append(
            ApprovedClaim(
                claim_id=identity_digest("claim_b_rank", fp, pair_a.action_id, pair_b.action_id)[:24],
                template_key="ranking_preference",
                slot_values=rank_slots,
                authorized_connectives=(),
                authorized_quantifier=Quantifier.SOME_EXAMINED,
                supporting_fact_ids=(fact_id,),
                supporting_relation_ids=(),
                certificate_id=None,
                dependency_fingerprint=fp,
            )
        )
        stage_b_claims.append(
            ApprovedClaim(
                claim_id=identity_digest("claim_b_nomech", fp, pair_a.action_id, pair_b.action_id)[:24],
                template_key="ranking_without_mechanism_notice",
                slot_values={
                    "candidate_a": pair_a.action_id,
                    "candidate_b": pair_b.action_id,
                    "ranking_verdict": RankingVerdict.STABLE_SEARCH_PREFERENCE.value,
                },
                authorized_connectives=(),
                authorized_quantifier=Quantifier.SOME_EXAMINED,
                supporting_fact_ids=(fact_id,),
                supporting_relation_ids=(),
                certificate_id=None,
                dependency_fingerprint=fp,
            )
        )
    stage_b_claims.append(
        ApprovedClaim(
            claim_id=identity_digest("claim_b_fact", fact_id, stage_b_pred)[:24],
            template_key="observable_board_fact",
            slot_values={"predicate": stage_b_pred, "moves": played.move_uci},
            authorized_connectives=(),
            authorized_quantifier=Quantifier.EXISTS,
            supporting_fact_ids=(fact_id,),
            supporting_relation_ids=(),
            certificate_id=None,
            dependency_fingerprint=fp,
        )
    )
    stage_b_claims.append(
        ApprovedClaim(
            claim_id=identity_digest("claim_b_scope", fp)[:24],
            template_key="uncertainty_notice",
            slot_values={"limitation": "no_verified_mechanism_found" if stage_b_has_ranking else "bounded_analysis_horizon", "index": 0},
            authorized_connectives=(),
            authorized_quantifier=Quantifier.SOME_EXAMINED,
            supporting_fact_ids=(fact_id,),
            supporting_relation_ids=(),
            certificate_id=None,
            dependency_fingerprint=fp,
        )
    )
    report = _report(hist, fp, tuple(stage_b_claims), None)
    row.evidence["stage_b_predicate"] = stage_b_pred
    row.evidence["stage_b_has_ranking"] = stage_b_has_ranking
    row.record(
        "B",
        start,
        clauses=len(report.clause_traces),
        accepted=report.verification_result.passed,
        includes_ranking=int(stage_b_has_ranking),
        non_trivial_fact=int(stage_b_pred != "legal_move"),
    )
    if policy is None or not report.verification_result.passed:
        row.abstention = "Policy unavailable or baseline report rejected"
        return row
    start = (time.perf_counter(), time.process_time())
    row.cumulative_ms += policy_ms
    row.cpu_ms += policy_cpu
    row.record("C", start, entropy_bits=shannon_entropy_bits(policy.raw_legal_probs,
        policy.raw_legal_log_probs), played_probability=policy.raw_legal_probs[played.move_uci])
    start = (time.perf_counter(), time.process_time())
    if pair_b is None:
        row.abstention = "Only one legal move" if len(actions) == 1 else "No comparative search line"
        return row
    a, b = pair_a, pair_b
    tactics = extract_tactical_evidence(hist)
    diff = diff_positional_features(hist, a, b)
    row.record("D", start, tactical_count=len(tactics),
               feature_changes=len(diff.a_preserves_b_loses) + len(diff.b_preserves_a_loses))
    start = (time.perf_counter(), time.process_time())
    discovery = tuple(moves for moves in lines if len(moves) >= 2 and moves[0] in (a.move_uci, b.move_uci))
    replies = tuple(dict.fromkeys(line[1] for line in discovery if len(line) > 1))
    bundle = compare_counterfactual(hist, a, b, decision_id=analysis.decision_id,
        critical_opponent_replies=replies, objective_engine_available=True)
    proposals = generate_and_rank_hypotheses(bundle.comparison, history=hist, action_a=a,
        action_b=b, resource_accesses=bundle.resource_accesses, threats=bundle.threats)
    # Test immediate board contrasts in the fixed Stage-A order without altering the pair.
    def child(candidate):
        result = board.copy()
        result.push_uci(candidate.move_uci)
        return result
    left, right = child(a), child(b)
    immediate_detected = detect_new_immediate_contrast(board, left, right)
    if immediate_detected is not None:
        imm_pred, imm_squares, imm_pieces = immediate_detected
        immediate = ExplanationHypothesis(
            hypothesis_id=identity_digest(bundle.comparison.comparison_id, imm_pred, imm_squares),
            comparison_id=bundle.comparison.comparison_id, proposed_mechanism=imm_pred,
            mechanism_chain=(a.action_id, imm_pred), supporting_fact_ids=(fact_id,),
            distinguishing_fact_ids=(fact_id,), falsification_outcome=FalsificationOutcome.NOT_APPLICABLE,
            counterexamples_found=(), score_components={})
        proposals = (immediate, *proposals)
    else:
        imm_pred, imm_squares, imm_pieces = "", (), ()
    row.evidence.update(pair=[a.action_id, b.action_id], discovery_ids=[h.hypothesis_id for h in proposals])
    row.record("E", start, resources=len(bundle.resource_accesses), hypotheses=len(proposals),
               controls=len(bundle.comparison.minimal_controls), oracle_lines=len(discovery))
    start = (time.perf_counter(), time.process_time())

    # Build real verified AnalysisBranch provenance and opponent responses from Stage A PVs
    verified_branches: list[AnalysisBranch] = []
    seen_branch_roots: set[str] = set()
    for target_action in (a, b):
        for pv_line in discovery:
            if pv_line[0] == target_action.move_uci and target_action.action_id not in seen_branch_roots:
                br = _build_verified_branch(hist, analysis.decision_id, target_action, pv_line)
                if br is not None:
                    verified_branches.append(br)
                    seen_branch_roots.add(target_action.action_id)
                break
    opponent_response_ids = tuple(
        dict.fromkeys(
            f"reply:{br.root_action.move_uci}:{br.continuation_uci[0]}"
            for br in verified_branches
            if br.continuation_uci
        )
    )
    alternative_defense_ids = tuple(
        dict.fromkeys(
            f"ctrl:{ctrl_id}" for ctrl_id in bundle.comparison.minimal_controls
        )
    )
    paired_searches = _select_paired_searches(analysis, a.action_id, b.action_id)

    scores = {c.action.move_uci: c.confirmed_eval.expected_score for c in analysis.candidates
              if c.confirmed_eval and c.confirmed_eval.expected_score is not None and c.action.move_uci}
    challenges = [falsify_hypothesis(h, bundle.comparison, history=hist, action_a=a,
                  action_b=b, discovery_continuations=discovery, candidate_evals_e=scores)
                  for h in proposals[:4]]
    proof = prove_forced_mate(hist, horizon_plies=1)
    checked = verify_proof_certificate(hist, proof)
    good_proof = (proof.verdict == ProofVerdict.PROVED and checked.passed
                  and proof.proof_tree_nodes["root"]["witness_move_uci"] == a.move_uci)
    selected = challenges[0] if challenges else None
    outcome = selected.outcome if selected else FalsificationOutcome.NOT_APPLICABLE
    proposed = proposals[0].proposed_mechanism if selected else "legal_move"
    survived = (selected is not None and outcome == FalsificationOutcome.SURVIVED
                and not selected.counterexamples_found and selected.validation_continuations_disjoint)
    mate_contrast = survived and good_proof and proposed == "mate_in_one_threat" and not right.is_checkmate()
    prevents_mate_contrast = (
        survived and proposed == "prevents_mate_in_one" and imm_pred == "prevents_mate_in_one"
    )
    check_contrast = survived and proposed == "checking_move" and left.is_check() and not right.is_check()
    pin_contrast = survived and proposed == "absolute_pin" and imm_pred == "absolute_pin" and len(imm_squares) == 2
    da_contrast = survived and proposed == "double_attack" and imm_pred == "double_attack" and len(imm_squares) >= 3
    contrast = mate_contrast or prevents_mate_contrast or check_contrast or pin_contrast or da_contrast
    predicate = proposed if contrast else "legal_move"
    row.evidence["challenges"] = [{"id": c.hypothesis_id, "outcome": c.outcome.value,
        "counterexamples": list(c.counterexamples_found), "probes": [p.probe_name for p in c.probes_executed]}
        for c in challenges]

    fact_squares = imm_squares if (pin_contrast or da_contrast) else (a.move_uci[2:4],)
    fact_pieces = imm_pieces if (pin_contrast or da_contrast) else ()
    fact_a = EvidenceFact(fact_id=identity_digest(fp, a.action_id, predicate), position_id=hist.current_position.position_id,
        history_id=hist.history_id, branch_id="root", decision_id=analysis.decision_id,
        perspective=hist.current_position.turn, ply=hist.ply_index, pieces=fact_pieces,
        squares=fact_squares, moves_uci=(a.move_uci,), predicate=predicate,
        numeric_value=None, unit=None, supporting_artifact_ids=(), analysis_config_hash=fp,
        uncertainty_note=None, evidence_tag=EvidenceTag(source=Source.CHESS_RULES,
        scope=Scope.SPECIFIC_ACTION, status=Status.VERIFIED, quantifier=Quantifier.EXISTS),
        verification_state=Status.VERIFIED)
    cert_facts: list[EvidenceFact] = [fact_a]
    if prevents_mate_contrast:
        fact_b = EvidenceFact(
            fact_id=identity_digest(fp, b.action_id, "allows_mate_in_one"),
            position_id=hist.current_position.position_id,
            history_id=hist.history_id,
            branch_id="root",
            decision_id=analysis.decision_id,
            perspective=hist.current_position.turn,
            ply=hist.ply_index,
            pieces=(),
            squares=(b.move_uci[2:4],),
            moves_uci=(b.move_uci,),
            predicate="allows_mate_in_one",
            numeric_value=None,
            unit=None,
            supporting_artifact_ids=(),
            analysis_config_hash=fp,
            uncertainty_note=None,
            evidence_tag=EvidenceTag(
                source=Source.CHESS_RULES,
                scope=Scope.SPECIFIC_ACTION,
                status=Status.VERIFIED,
                quantifier=Quantifier.EXISTS,
            ),
            verification_state=Status.VERIFIED,
        )
        cert_facts.append(fact_b)

    proofs = (proof,) if mate_contrast else ()
    ranking_verdict = RankingVerdict.UNAVAILABLE
    stability_arg = None
    regret_arg = None
    if (
        paired_searches
        and analysis.stability.stability_class == StabilityClass.SEARCH_PREFERRED
        and analysis.stability.ranking_stable
        and analysis.stability.signed_gap_stable
        and analysis.stability.outcome_stable
    ):
        ranking_verdict = RankingVerdict.STABLE_SEARCH_PREFERENCE
        stability_arg = analysis.stability
        regret_arg = analysis.regret_board
    cert = build_explanation_certificate(
        root_position_id=fact_a.position_id, history_id=hist.history_id, decision_id=analysis.decision_id,
        candidate_a=a.action_id, candidate_b=b.action_id, comparison_scope=Scope.SPECIFIC_ACTION,
        target_predicate=predicate, proposed_mechanism=proposed,
        supporting_fact_ids=tuple(f.fact_id for f in cert_facts),
        distinguishing_fact_ids=(fact_a.fact_id,),
        supporting_variation_ids=tuple(br.branch_id for br in verified_branches),
        opponent_response_ids=opponent_response_ids,
        alternative_defense_ids=alternative_defense_ids,
        counterexample_searches=(selected.hypothesis_id,) if selected else (),
        counterexamples_found=selected.counterexamples_found if selected else (),
        compensation_evidence=(), proof_ids=tuple(p.proof_id for p in proofs),
        engine_search_ids=tuple(sr.search_id for sr in paired_searches) if ranking_verdict == RankingVerdict.STABLE_SEARCH_PREFERENCE else (),
        evidence_limitations=(), ranking_verdict=ranking_verdict,
        mechanism_status=(
            MechanismStatus.PROVEN_BOUNDED_CONSEQUENCE
            if mate_contrast
            else MechanismStatus.VERIFIED_BOARD_DIFFERENCE
            if contrast
            else MechanismStatus.UNESTABLISHED
        ),
        attribution_status=AttributionStatus.UNESTABLISHED, falsification_outcome=outcome,
        dependency_fingerprint=fp)
    # If paired searches did not satisfy full independent stability replay, downgrade ranking_verdict cleanly
    verified = verify_explanation_certificate(
        hist,
        cert,
        facts=tuple(cert_facts),
        branches=tuple(verified_branches),
        proofs=proofs,
        searches=paired_searches if ranking_verdict == RankingVerdict.STABLE_SEARCH_PREFERENCE else (),
        stability=stability_arg,
    )
    if not verified.passed and ranking_verdict == RankingVerdict.STABLE_SEARCH_PREFERENCE:
        ranking_verdict = RankingVerdict.UNAVAILABLE
        stability_arg = None
        regret_arg = None
        cert = cert.model_copy(
            update={
                "engine_search_ids": (),
                "permitted_claim_strength": cert.permitted_claim_strength.model_copy(
                    update={"ranking_verdict": RankingVerdict.UNAVAILABLE}
                ),
            }
        )
        verified = verify_explanation_certificate(
            hist,
            cert,
            facts=tuple(cert_facts),
            branches=tuple(verified_branches),
            proofs=proofs,
        )

    row.evidence.update(
        certificate_pair=[cert.candidate_A, cert.candidate_B],
        certificate_challenges=list(cert.counterexample_searches),
        certificate_id=cert.certificate_id,
        certificate_counterexamples=list(cert.counterexamples_found),
        published_predicate=predicate,
        supporting_variation_ids=list(cert.supporting_variation_ids),
        opponent_response_ids=list(cert.opponent_response_ids),
        engine_search_ids=list(cert.engine_search_ids),
        ranking_verdict=cert.permitted_claim_strength.ranking_verdict.value,
        mechanism_status=cert.permitted_claim_strength.mechanism_status.value,
    )
    claims = compile_approved_claims(
        cert,
        root_history=hist,
        facts=tuple(cert_facts),
        branches=tuple(verified_branches),
        proofs_by_id={p.proof_id: p for p in proofs},
        searches=paired_searches if ranking_verdict == RankingVerdict.STABLE_SEARCH_PREFERENCE else (),
        stability=stability_arg,
        regret=regret_arg,
    ) if verified.passed else ()
    binding = _binding(hist, fp, fx.self_elo)
    plans = build_candidate_plans(binding=binding, approved_claims=claims, learner_rating=fx.self_elo) if claims else ()
    baseline = select_plan_deterministic(plans) if plans else None
    sealed = seal_selection(hist, fp, claims, baseline) if baseline else None
    accepted = bool(sealed and sealed.clause_traces and sealed.verification_result.passed)
    row.record(
        "F",
        start,
        challenges=len(challenges),
        probes=sum(len(c.probes_executed) for c in challenges),
        proofs=int(good_proof),
        proof_nodes=proof.nodes_expanded,
        branches=len(verified_branches),
        opponent_responses=len(opponent_response_ids),
        engine_searches=len(cert.engine_search_ids),
        accepted=accepted,
        explained=accepted and contrast,
        counterexamples=sum(len(c.counterexamples_found) for c in challenges),
        refuted_mate_contrast=good_proof and right.is_checkmate(),
        checked_contrasts=int(contrast),
        clauses=len(sealed.clause_traces) if accepted else 0,
    )
    if not accepted:
        row.abstention = "Independent verification failed"
        return row
    start = (time.perf_counter(), time.process_time())
    profile = PlayerProfile(profile_id="benchmark", profile_hash=identity_digest(fx.rating_band),
        rating=fx.self_elo, rating_system=None, is_hypothetical_rating=True,
        preferred_detail_level=1 + sum(fx.self_elo >= threshold for threshold in (1100, 1700, 2100)),
        preferred_style_id="analytical_direct", longitudinal_consent=False)
    # Unestablished mechanisms must explicitly omit the concept-specific lesson.
    concept_map = {
        "mate_in_one_threat": "mating_threat",
        "prevents_mate_in_one": "mating_threat",
        "checking_move": "checking_move",
        "absolute_pin": "absolute_pin",
        "double_attack": "double_attack",
    }
    concept_key = concept_map.get(predicate) if contrast else None
    concept = concepts.get(concept_key) if concept_key else None
    lesson = build_four_level_lesson(cert, concept, profile)
    row.record("G", start, level=lesson.detail_level_default,
               mechanism_taught=lesson.level_2_mechanism is not None, omitted=len(lesson.omitted_sections))
    if stage_h is not None:
        stage_h(row, hist, binding, claims, plans, baseline)
        if "H" in row.stages and getattr(stage_h, "enable_stage_i", False):
            try:
                _cost_arm(row, board, analysis)
            finally:
                stage_h.record_experimental(row)
    elif stage_i_pilot:
        _cost_arm(row, board, analysis)
    return row


def summarize(rows, budget, expected):
    ladder = []
    previous = None
    for key, name in STAGES.items():
        samples = [r for r in rows if key in r.stages]
        count = len(samples)
        status = "EXECUTED" if count and count == expected else "PARTIAL" if count else "IMPLEMENTED_NOT_EXECUTED"
        if key == "I" and not count:
            status = "EXPERIMENTAL"
        reason = {"H": "Paid selectors disabled", "I": "No approved matched-compute experiment"}.get(
            key, "Missing oracle observations or comparable alternatives")
        mean = statistics.mean(r.stages[key]["elapsed_ms"] for r in samples) if count else None
        predecessor = "G" if key == "I" and samples and "H" not in samples[0].stages else previous
        delta = statistics.mean(r.stages[key]["elapsed_ms"] - r.stages[predecessor]["elapsed_ms"]
                                for r in samples) if predecessor and samples else None
        metrics = Counter()
        for r in samples:
            metrics.update({k: v for k, v in r.stages[key].items() if k != "elapsed_ms"})
        summary = f"{count}/{expected} decisions, mean {mean:.3f} ms" if count else reason
        if delta is not None:
            summary += f", paired delta {delta:.3f} ms"
        ladder.append(dict(stage=key, name=name, status=status, count=count, node_cap_per_decision=budget, deadline_ms=DEADLINE_MS,
            nodes=sum(r.nodes for r in samples), mean_latency_ms=mean, paired_delta_ms=delta,
            mean_metrics={k: v/count for k, v in metrics.items()},
            summary=summary))
        previous = key
    return ladder
