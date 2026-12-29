"""Generate bounded, evidence-grounded concept recognition drills from legal play."""
from __future__ import annotations

from dataclasses import dataclass

import chess

from chess_coach.config import load_settings
from chess_coach.contracts.chess_domain import PositionHistory, identity_digest
from chess_coach.contracts.communication import EvidenceFact
from chess_coach.contracts.epistemic import (
    AttributionStatus, EvidenceTag, ExplanatoryRelation, FalsificationOutcome, MechanismStatus,
    Quantifier, RankingVerdict, Scope, Source, Status,
)
from chess_coach.contracts.reasoning import CounterfactualComparison, ExplanationCertificate
from chess_coach.counterfactual import compare_counterfactual
from chess_coach.counterfactual.search import BranchSearch
from chess_coach.contracts.evidence_graph import AdjudicationEvidence
from chess_coach.evidence import EvidenceGraph, build_explanation_certificate
from chess_coach.evidence.comparison import bind_comparison_evidence
from chess_coach.evidence.graph import _budget
from chess_coach.exact import SyzygyProber
from chess_coach.state import DEFAULT_RULE_CONFIGURATION, advance_history, enumerate_decision_actions
from chess_coach.stockfish import StockfishPool, search_stops_session
from chess_coach.verify import verify_explanation_certificate
from chess_coach.verify.education import PREDICATES, fork_reply_witnesses, replay_contrast


class InsufficientExerciseEvidence(ValueError):
    """An active concept is eligible but this input lacks a verified exercise set."""


@dataclass(frozen=True)
class Drill:
    history: PositionHistory
    choices: tuple[str, str]
    scores: tuple[int, int]
    correct_index: int


def _structure(board: chess.Board) -> tuple:
    return (int(board.pawns), tuple(sorted(p.symbol() for p in board.piece_map().values())))


def _fresh(history: PositionHistory) -> chess.Board:
    board = chess.Board(history.starting_fen)
    for move in history.moves_uci:
        board.push_uci(move)
    return board


def _positions(history: PositionHistory):
    """New positions from legal two-ply continuations, not memorized FENs."""
    board = _fresh(history)
    original = _structure(board)
    first_moves = sorted(board.legal_moves, key=lambda m: (not board.is_zeroing(m), m.uci()))
    for first in first_moves:
        one = board.copy(stack=True)
        one.push(first)
        if one.is_game_over():
            continue
        for second in sorted(one.legal_moves, key=lambda m: (not one.is_zeroing(m), m.uci())):
            two = one.copy(stack=True)
            two.push(second)
            if not two.is_game_over() and _structure(two) != original:
                yield first.uci(), second.uci(), two


def _select_drills(history: PositionHistory, concept_id: str, pair: tuple[str, str],
                   original_scores: tuple[int, int]) -> tuple[Drill, Drill, Drill]:
    predicate = PREDICATES[concept_id]
    higher = original_scores[0] > original_scores[1]
    threshold = original_scores[0]

    def qualifies(value):
        return value >= threshold if higher else value <= threshold

    selected: dict[str, Drill] = {}
    used_structures = {_structure(_fresh(history))}
    for first, second, board in _positions(history):
        key = _structure(board)
        if key in used_structures:
            continue
        scores = {}
        # Prefer the familiar candidates, but search other legal moves for a genuine
        # negative or boundary rather than inventing a replacement position.
        legal = sorted(board.legal_moves, key=lambda m: (m.uci() not in pair, m.uci()))
        for move in legal:
            try:
                scores[move.uci()] = predicate.measure(board, move)
            except ValueError:
                continue  # e.g. a queen promotion ends a queenless metric
        yes = [m for m, value in scores.items() if qualifies(value)]
        no = [m for m, value in scores.items() if not qualifies(value)]
        if not yes or not no:
            continue
        category = None
        if "POSITIVE_TRANSFER" not in selected and pair[0] in yes and pair[1] in no:
            category, good, bad, answer = "POSITIVE_TRANSFER", pair[0], pair[1], 0
        elif "NEGATIVE_DISCRIMINATION" not in selected:
            if pair[0] in no:
                category, good, bad, answer = "NEGATIVE_DISCRIMINATION", yes[0], pair[0], 1
            elif pair[1] in yes:
                category, good, bad, answer = "NEGATIVE_DISCRIMINATION", pair[1], no[0], 1
        if category is None and "BOUNDARY_CASE" not in selected:
            # A boundary tests the threshold exactly, rather than an arbitrary
            # unrelated third position.
            boundary = next((m for m in yes if scores[m] == threshold), None)
            near = min(no, key=lambda m: (abs(scores[m] - threshold), m))
            # The adjacent *attainable* value is the meaningful boundary for
            # discrete chess properties (e.g. castling may lose both rights).
            if boundary is not None:
                category, good, bad, answer = "BOUNDARY_CASE", boundary, near, 0
        if category is None and "POSITIVE_TRANSFER" not in selected:
            # Applying the same concept does not require the same move notation.
            category, good, bad, answer = "POSITIVE_TRANSFER", yes[0], no[0], 0
        if category is None and "NEGATIVE_DISCRIMINATION" not in selected:
            # Test actual non-application even for irreversible properties
            # (a lost castling right cannot be restored by a later move).
            category, good, bad, answer = "NEGATIVE_DISCRIMINATION", yes[0], no[0], 1
        if category:
            drill_history = advance_history(advance_history(history, first), second)
            selected[category] = Drill(drill_history, (good, bad), (scores[good], scores[bad]), answer)
            used_structures.add(key)
        if len(selected) == 3:
            return tuple(selected[c] for c in ("POSITIVE_TRANSFER", "NEGATIVE_DISCRIMINATION", "BOUNDARY_CASE"))
    raise InsufficientExerciseEvidence("Insufficient distinct legal transfer, discrimination or boundary evidence")


def check_live_contrast(graph: EvidenceGraph, node_id: str, history: PositionHistory,
                        choices: tuple[str, str], concept_id: str, scores: tuple[int, int]) -> None:
    """Refuse retired, transplanted or non-replayable upstream evidence."""
    try:
        nodes = graph.reconstruct(node_id)
    except (KeyError, ValueError) as exc:
        raise InsufficientExerciseEvidence("Exercise evidence is unavailable or invalidated") from exc
    if not nodes or not isinstance(nodes[-1].artifact, CounterfactualComparison):
        raise InsufficientExerciseEvidence("Exercise evidence is not a live M4 comparison")
    comparison = nodes[-1].artifact
    if replay_contrast(history, choices, concept_id, comparison) != scores:
        raise InsufficientExerciseEvidence("Exercise predicate differs from independently replayed evidence")


def certify_concept_contrast(graph: EvidenceGraph, node_id: str, history: PositionHistory,
                             choices: tuple[str, str], concept_id: str,
                             scores: tuple[int, int], *, extra_nodes: tuple[str, ...] = ()) -> tuple[ExplanationCertificate, str]:
    """Bind exact numeric observations to live M4 evidence and check via M5.

    The education certificate is not a recommendation or a causal mechanism
    claim. It is limited to two verified board observations.
    """
    check_live_contrast(graph, node_id, history, choices, concept_id, scores)
    node = graph.get(node_id)
    if node is None:
        raise InsufficientExerciseEvidence("Exercise comparison was retired")
    fingerprint = node.dependency_fingerprint
    comparison = node.artifact
    root_id = graph.add_artifact(history, dependency_fingerprint=fingerprint)
    facts = tuple(EvidenceFact(
        fact_id=identity_digest("education_fact", comparison.comparison_id, concept_id, move, score),
        position_id=history.current_position.position_id, history_id=history.history_id,
        branch_id="play:" + move, decision_id=comparison.decision_id, perspective="DECISION_MAKER",
        ply=history.ply_index, pieces=(), squares=(), moves_uci=(move,),
        predicate="education:" + concept_id, numeric_value=score, unit="registry_property_count",
        supporting_artifact_ids=(comparison.comparison_id,), analysis_config_hash=fingerprint,
        uncertainty_note=None,
        evidence_tag=EvidenceTag(source=Source.CHESS_RULES, scope=Scope.SPECIFIC_ACTION,
                                 status=Status.VERIFIED, quantifier=Quantifier.EXISTS,
                                 relation=ExplanatoryRelation.DIRECT_BOARD_CHANGE, conditions=()),
        verification_state=Status.VERIFIED,
    ) for move, score in zip(choices, scores, strict=True))
    ids = tuple(fact.fact_id for fact in facts)
    certificate = build_explanation_certificate(
        root_position_id=history.current_position.position_id, history_id=history.history_id,
        decision_id=comparison.decision_id, candidate_a=comparison.candidate_a_id,
        candidate_b=comparison.candidate_b_id, comparison_scope=Scope.SPECIFIC_ACTION,
        target_predicate=concept_id, proposed_mechanism="education:" + concept_id,
        supporting_fact_ids=ids, distinguishing_fact_ids=ids, supporting_variation_ids=(),
        opponent_response_ids=(), alternative_defense_ids=(), counterexample_searches=(),
        counterexamples_found=(), compensation_evidence=(), proof_ids=(), engine_search_ids=(),
        evidence_limitations=("Property recognition only; no objective preference or causal attribution.",),
        ranking_verdict=RankingVerdict.UNAVAILABLE, mechanism_status=MechanismStatus.VERIFIED_BOARD_DIFFERENCE,
        attribution_status=AttributionStatus.ILLUSTRATIVE_DIFFERENCE,
        falsification_outcome=FalsificationOutcome.NOT_APPLICABLE, dependency_fingerprint=fingerprint,
    )
    checked = verify_explanation_certificate(history, certificate, facts=facts)
    if not checked.passed:
        raise InsufficientExerciseEvidence("Independent exercise certificate verification failed")
    certificate = certificate.model_copy(update={"verification_status": Status.VERIFIED})
    fact_nodes = tuple(graph.add_artifact(fact, dependency_fingerprint=fingerprint,
                                          required=(root_id, node_id, *extra_nodes)) for fact in facts)
    cert_node = graph.add_artifact(certificate, dependency_fingerprint=fingerprint,
                                   required=(root_id, node_id, *fact_nodes))
    graph.reconstruct(cert_node)
    return certificate, cert_node


def generate_concept_drills(history: PositionHistory, concept_id: str, pair: tuple[str, str],
                             *, stockfish_pool: StockfishPool | None, syzygy: SyzygyProber | None,
                             source_evidence: tuple[EvidenceGraph, str] | None = None) -> list[tuple]:
    """Build and verify three drills. No exercise is committed before all checks pass."""
    predicate = PREDICATES[concept_id]
    if predicate.engine_required and (stockfish_pool is None or not stockfish_pool.ready):
        raise InsufficientExerciseEvidence("STOCKFISH_UNAVAILABLE: concept requires local objective probes")
    original = replay_contrast(history, pair, concept_id)
    if original[0] == original[1]:
        raise InsufficientExerciseEvidence("Candidate moves do not distinguish the verified teaching predicate")
    if source_evidence is not None:
        check_live_contrast(*source_evidence, history, pair, concept_id, original)
    drills = _select_drills(history, concept_id, pair, original)
    settings = load_settings()
    profile = settings.profiles.profiles["fast"]
    remaining = profile.max_nodes_per_game
    for index, (root, choices, scores) in enumerate(
            [(history, pair, original), *((d.history, d.choices, d.scores) for d in drills)]):
        # Re-run objective probes in the current session; previous search
        # results cannot silently consume a fresh session's node allowance.
        actions = {a.move_uci: a for a in enumerate_decision_actions(root) if a.move_uci}
        a, b = (actions[uci] for uci in choices)
        engine = stockfish_pool if predicate.engine_required else None
        cap = remaining // (4 - index)
        if engine is not None and cap < 1000:
            raise InsufficientExerciseEvidence("BUDGET_EXHAUSTED: exercise objective session")
        witnesses = ()
        if concept_id == "double_attack":
            board = _fresh(root)
            witnesses = tuple(fork_reply_witnesses(board, chess.Move.from_uci(m)) for m in choices)
            distinguishing = set(witnesses[0]) ^ set(witnesses[1])
            if not distinguishing:
                raise InsufficientExerciseEvidence("No distinguishing double-attack reply")
        bundle = compare_counterfactual(
            root, a, b, profile=profile, stockfish_pool=engine,
            syzygy=syzygy if engine is not None else None,
            objective_engine_available=engine is not None, node_cap=cap,
            critical_opponent_replies=tuple(sorted(distinguishing)) if witnesses else (),
        )
        additional_probes = ()
        if engine is not None:
            spent = sum(search.nodes_searched for search in bundle.searches)
            remaining -= spent
            if (remaining < 0 or any(search_stops_session(s) for s in bundle.searches)
                    or not all(any(p.moves_uci == (m,) and p.status in ("COMPLETE", "EXACT")
                                   for p in bundle.probe_observations) for m in choices)):
                raise InsufficientExerciseEvidence("Objective exercise probes incomplete or budget exhausted")
            # A double-attack drill relies on real matched reply investigations,
            # not on a heuristic conversion of geometric attack to material gain.
            relevant = [
                test for test in bundle.comparison.same_response_tests if
                test["reply_uci"] in distinguishing and any(
                    test["reply_uci"] in witness_set and info["legal"]
                    and len(info["double_attack_targets"]) >= 2 and not info["legal_captures_of_reply_piece"]
                    for info, witness_set in zip((test["after_a"], test["after_b"]), witnesses, strict=True)
                )
            ]
            if not relevant:
                raise InsufficientExerciseEvidence("M4 did not witness the independently reconstructed double attack")
            if not any(
                test["reply_uci"] in distinguishing and any(
                    test["reply_uci"] in witness_set and info["legal"]
                    and len(info["double_attack_targets"]) >= 2
                    and not info["legal_captures_of_reply_piece"]
                    and info.get("fixed_reply_probe", {}).get("status") in ("COMPLETE", "EXACT")
                    for info, witness_set in zip((test["after_a"], test["after_b"]), witnesses, strict=True)
                ) for test in relevant
            ):
                # M4's normal priority sample may prefer other engine replies.
                # Reserve matched probes specifically for the educational witness
                # from the unspent part of this same session.
                test = relevant[0]
                reply = test["reply_uci"]
                paths = tuple((move, reply) for move, info in
                              zip(choices, (test["after_a"], test["after_b"]), strict=True) if info["legal"])
                ledger = BranchSearch(root, engine, syzygy if syzygy is not None else SyzygyProber(),
                                      profile, DEFAULT_RULE_CONFIGURATION, min(cap - spent, remaining))
                additional_probes = ledger.probe(*paths)
                remaining -= sum(result.nodes_searched for result in ledger.results)
                if (remaining < 0 or any(p.status not in ("COMPLETE", "EXACT") for p in additional_probes)
                        or any(search_stops_session(s) for s in ledger.results)):
                    raise InsufficientExerciseEvidence("No verified objective reply probe")
        graph = EvidenceGraph()
        fingerprint = identity_digest("education", settings.concepts_registry.version, root.history_id, concept_id)
        node_id = bind_comparison_evidence(
            graph, root, (a, b), bundle, rule_config=DEFAULT_RULE_CONFIGURATION,
            dependency_fingerprint=fingerprint,
        )
        extras = []
        for probe in additional_probes:
            child = root
            for move in probe.moves_uci:
                child = advance_history(child, move)
            if child.history_id != probe.history_id:
                raise InsufficientExerciseEvidence("Objective witness history differs from replay")
            child_id = graph.add_artifact(child, dependency_fingerprint=fingerprint)
            if probe.search is not None:
                budget_id = graph.add_artifact(_budget(probe.search), dependency_fingerprint=fingerprint,
                                               required=(child_id,))
                extras.append(graph.add_artifact(probe.search, dependency_fingerprint=fingerprint,
                                                 required=(child_id, budget_id)))
            if probe.adjudication is not None:
                rule_id = graph.add_artifact(DEFAULT_RULE_CONFIGURATION, dependency_fingerprint=fingerprint)
                extras.append(graph.add_artifact(AdjudicationEvidence(
                    history_id=child.history_id, rule_config=DEFAULT_RULE_CONFIGURATION,
                    root_side=root.current_position.turn,
                    tablebase_manifest_digest=bundle.tablebase_manifest_digest,
                    evaluation=probe.adjudication.evaluation, utility_bounds=probe.adjudication.utility_bounds,
                ), dependency_fingerprint=fingerprint, required=(child_id, rule_id)))
        certify_concept_contrast(graph, node_id, root, choices, concept_id, scores, extra_nodes=tuple(extras))

    higher = original[0] > original[1]
    condition = f"at least {original[0]}" if higher else f"at most {original[0]}"
    specs = []
    for category, drill in zip(("POSITIVE_TRANSFER", "NEGATIVE_DISCRIMINATION", "BOUNDARY_CASE"), drills, strict=True):
        negative = category == "NEGATIVE_DISCRIMINATION"
        prompt = (f"Which listed move {'fails to satisfy' if negative else 'satisfies'} this exact board condition: "
                  f"{predicate.description} is {condition}? Judge only the stated property, not the best move.")
        explanation = (f"Fresh legal replay gives {drill.choices[0]}: {drill.scores[0]}; "
                       f"{drill.choices[1]}: {drill.scores[1]} for {predicate.description}. "
                       "This is a concept-recognition comparison, not an objective move recommendation.")
        specs.append((category, drill.history.current_position.fen_standard, prompt, drill.choices,
                      (drill.choices[drill.correct_index],), not negative, explanation))
    return specs
