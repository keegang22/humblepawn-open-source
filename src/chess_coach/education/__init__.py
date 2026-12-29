"""21. 4-level lesson planner, 3-category exercise generator, and FSRS/SRS scheduler (REQ-025).

Enforces:
- Loads teaching concepts exclusively from ACTIVE entries in `configs/concepts_registry.yaml`
  (zero REGISTERED_ONLY concepts emitted).
- Generates structured 4-level lessons omitting unsupported sections cleanly.
- Produces all 3 mandatory exercise categories (`POSITIVE_TRANSFER`, `NEGATIVE_DISCRIMINATION`,
  `BOUNDARY_CASE`) with solutions stored server-side and strictly hidden from public exercise
  views until attempt submission.
- Implements FSRS spaced-repetition scheduling updating stability, difficulty, and next review.
"""

from __future__ import annotations

import threading
import secrets
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any, Literal

import chess

from chess_coach.config import load_settings
from chess_coach.contracts.chess_domain import PlayerProfile, PositionHistory, identity_digest
from chess_coach.contracts.communication import VerificationResult
from chess_coach.contracts.education import TeachingConcept
from chess_coach.contracts.epistemic import FalsificationOutcome, MechanismStatus, ProofVerdict, Status
from chess_coach.contracts.reasoning import ExplanationCertificate
from chess_coach.counterfactual import compare_counterfactual
from chess_coach.falsification import falsify_hypothesis
from chess_coach.education.drills import generate_concept_drills, check_live_contrast
from chess_coach.evidence import EvidenceGraph
from chess_coach.exact import SyzygyProber
from chess_coach.stockfish import StockfishPool
from chess_coach.verify.contrast import CONCEPT_OF
from chess_coach.verify.education import PREDICATES, replay_contrast
from chess_coach.hypotheses import generate_and_rank_hypotheses
from chess_coach.player_model import PlayerModelStore
from chess_coach.proof import prove_forced_mate, verify_proof_certificate
from chess_coach.state import advance_history, build_position_history, enumerate_decision_actions
from chess_coach.verify import verify_position_history


ExerciseCategory = Literal[
    "POSITIVE_TRANSFER",
    "NEGATIVE_DISCRIMINATION",
    "BOUNDARY_CASE",
]

FSRSRating = Literal[1, 2, 3, 4]


@dataclass(frozen=True)
class FourLevelLesson:
    """Progressive 4-level pedagogical lesson built from a verified ExplanationCertificate."""

    lesson_id: str
    concept_id: str | None
    detail_level_default: Literal[1, 2, 3, 4]
    level_1_summary: str
    level_2_mechanism: str | None
    level_3_recognition_and_boundaries: dict[str, Any] | None
    level_4_deep_study: dict[str, Any]
    omitted_sections: tuple[str, ...]


@dataclass(frozen=True)
class ExercisePublic:
    """Public exercise payload strictly hiding solution moves and answers before submission."""

    exercise_id: str
    concept_id: str
    category: ExerciseCategory
    fen: str
    prompt: str
    candidate_choices_uci: tuple[str, ...]
    recognition_cues: tuple[str, ...]
    solution_hidden: Literal[True] = True


@dataclass(frozen=True)
class ExerciseRecord:
    """Internal server-side exercise record holding the verified solution."""

    public: ExercisePublic
    acceptable_moves_uci: tuple[str, ...]
    expected_concept_applies: bool
    solution_explanation: str


@dataclass(frozen=True)
class FSRSCard:
    """FSRS spaced-repetition memory state for a learner-concept pair."""

    card_id: str
    concept_id: str
    stability_days: float = 1.0
    difficulty: float = 5.0
    reps: int = 0
    lapses: int = 0
    last_interval_days: float = 0.0
    next_interval_days: float = 1.0
    retrievability: float = 1.0


@dataclass(frozen=True)
class ExerciseAttemptResult:
    """Result returned after submitting an exercise attempt, revealing the verified solution."""

    exercise_id: str
    category: ExerciseCategory
    submitted_move_uci: str
    is_legal_move: bool
    is_correct: bool
    acceptable_moves_uci: tuple[str, ...]
    expected_concept_applies: bool
    solution_explanation: str
    updated_card: FSRSCard


def load_active_teaching_concepts() -> dict[str, TeachingConcept]:
    """Load TeachingConcept objects strictly for ACTIVE entries in concepts_registry.yaml."""
    settings = load_settings()
    reg = settings.concepts_registry
    active: dict[str, TeachingConcept] = {}
    for entry in reg.concepts:
        if entry.implementation_status != "ACTIVE":
            continue
        family = entry.formal_definition.split(":", 1)[0].strip() if ":" in entry.formal_definition else "General"
        active[entry.concept_id] = TeachingConcept(
            concept_id=entry.concept_id,
            version=reg.version,
            family=family,
            formal_definition=entry.formal_definition,
            recognition_cues=entry.board_predicates,
            boundary_conditions=entry.counterexamples,
            allowed_wording=entry.allowed_wording,
            forbidden_wording=entry.forbidden_wording,
            implementation_status="ACTIVE",
        )
    return active


def build_four_level_lesson(
    certificate: ExplanationCertificate,
    concept: TeachingConcept | None,
    profile: PlayerProfile | None = None,
    *,
    verification: VerificationResult | None = None,
) -> FourLevelLesson:
    """Build a lesson with only a summary when the concept is unestablished."""
    if concept is not None and load_active_teaching_concepts().get(concept.concept_id) != concept:
        raise ValueError(f"cannot build lesson for non-ACTIVE concept {concept.concept_id!r}")
    concept_id = concept.concept_id if concept else None
    strength = certificate.permitted_claim_strength
    verified = (verification.passed and verification.target_artifact_id == certificate.certificate_id
                if verification is not None else certificate.verification_status == Status.VERIFIED)
    teaching_predicate = ("mating_threat" if certificate.target_predicate in
                          ("mate_in_one_threat", "prevents_mate_in_one")
                          else CONCEPT_OF.get(certificate.target_predicate, certificate.target_predicate))
    has_mech = (verified
                and strength.mechanism_status != MechanismStatus.UNESTABLISHED
                and concept is not None and teaching_predicate == concept.concept_id)
    omitted: list[str] = []

    l1 = (
        f"Compare {certificate.candidate_A} and {certificate.candidate_B}: "
        f"ranking status is {strength.ranking_verdict.value.lower().replace('_', ' ')}."
    )

    l2: str | None = None
    l3: dict[str, Any] | None = None
    if has_mech and concept is not None:
        label = "Verified board difference" if strength.mechanism_status == MechanismStatus.VERIFIED_BOARD_DIFFERENCE else "Verified mechanism"
        l2 = (
            f"{label} ({concept.concept_id}): {concept.formal_definition} "
            f"[status: {strength.mechanism_status.value}]."
        )
        l3 = {
            "concept_id": concept.concept_id,
            "recognition_cues": list(concept.recognition_cues),
            "boundary_conditions": list(concept.boundary_conditions),
            "allowed_wording": list(concept.allowed_wording),
        }
    else:
        omitted.extend(["level_2_mechanism", "level_3_recognition_and_boundaries"])

    l4 = {
        "certificate_id": certificate.certificate_id,
        "supporting_variation_ids": list(certificate.supporting_variation_ids),
        "counterexample_searches": list(certificate.counterexample_searches),
        "evidence_limitations": list(certificate.evidence_limitations),
    }

    default_level: Literal[1, 2, 3, 4] = profile.preferred_detail_level if profile is not None else 2
    lesson_id = identity_digest(
        "lesson",
        certificate.certificate_id,
        concept_id,
        default_level,
    )[:24]
    return FourLevelLesson(
        lesson_id=lesson_id,
        concept_id=concept_id,
        detail_level_default=default_level,
        level_1_summary=l1,
        level_2_mechanism=l2,
        level_3_recognition_and_boundaries=l3,
        level_4_deep_study=l4,
        omitted_sections=tuple(omitted),
    )


def fsrs_retrievability(elapsed_days: float, stability_days: float) -> float:
    """Compute FSRS power-law forgetting curve retrievability R(t, S) in (0, 1]."""
    t = max(0.0, float(elapsed_days))
    s = max(0.1, float(stability_days))
    return (1.0 + t / (9.0 * s)) ** (-1.0)


def schedule_fsrs_review(
    card: FSRSCard,
    rating: FSRSRating,
    *,
    elapsed_days: float = 0.0,
    target_retention: float = 0.9,
) -> FSRSCard:
    """Update FSRS stability, difficulty, and next review interval from rating 1..4."""
    r = fsrs_retrievability(elapsed_days, card.stability_days)
    # Difficulty bounded in [1.0, 10.0]: Again raises difficulty, Easy lowers it
    diff_delta = {1: 1.2, 2: 0.4, 3: -0.15, 4: -0.6}[rating]
    new_diff = min(10.0, max(1.0, card.difficulty + diff_delta))

    if rating == 1:
        # Lapse: shrink stability and increment lapse count
        new_stability = max(0.5, card.stability_days * 0.45)
        new_lapses = card.lapses + 1
    else:
        # Recall: expand stability scaled by difficulty, retrievability, and rating bonus
        rating_mult = {2: 1.25, 3: 1.85, 4: 2.5}[rating]
        difficulty_factor = max(0.35, (11.0 - new_diff) / 10.0)
        spacing_bonus = 1.0 + (1.0 - r) * 0.8
        new_stability = min(
            3650.0,
            max(0.5, card.stability_days * (1.0 + (rating_mult - 1.0) * difficulty_factor * spacing_bonus)),
        )
        new_lapses = card.lapses

    # Solve R(I, S) = target_retention => I = 9 * S * (1/target_retention - 1)
    clamped_ret = min(0.98, max(0.70, target_retention))
    next_interval = max(1.0, round(9.0 * new_stability * (1.0 / clamped_ret - 1.0), 2))
    if rating == 1:
        next_interval = 1.0

    return FSRSCard(
        card_id=card.card_id,
        concept_id=card.concept_id,
        stability_days=round(new_stability, 4),
        difficulty=round(new_diff, 4),
        reps=card.reps + 1,
        lapses=new_lapses,
        last_interval_days=round(max(0.0, elapsed_days), 2),
        next_interval_days=next_interval,
        retrievability=round(r, 6),
    )


def _mating_replies(position: chess.Board, candidate: str) -> tuple[str, ...]:
    child = position.copy(stack=True)
    child.push_uci(candidate)
    if child.is_game_over():
        return ()
    replies = []
    for reply in sorted(child.legal_moves, key=lambda m: m.uci()):
        child.push(reply)
        if child.is_checkmate():
            replies.append(reply.uci())
        child.pop()
    return tuple(replies)


def _checked_mate_contrast(history: PositionHistory, defense: str, distractor: str, *, applies: bool):
    """Produce M4 comparison and independently replayed M5 bounded proofs, never trust flags."""
    if not verify_position_history(history).passed:
        raise ValueError("Invalid exercise history")
    actions = {a.move_uci: a for a in enumerate_decision_actions(history) if a.action_id.startswith("play:")}
    a, b = actions[defense], actions[distractor]
    bundle = compare_counterfactual(history, a, b)
    proofs = []
    for move in (defense, distractor):
        child = advance_history(history, move)
        proof = prove_forced_mate(child, horizon_plies=1)
        if not verify_proof_certificate(child, proof).passed:
            raise ValueError("Exercise proof verification failed")
        proofs.append(proof)
    expected = (ProofVerdict.DISPROVED_WITHIN_HORIZON,
                ProofVerdict.PROVED if applies else ProofVerdict.DISPROVED_WITHIN_HORIZON)
    if tuple(p.verdict for p in proofs) != expected:
        raise ValueError("Exercise mate contrast was not independently established")
    reports = []
    if applies:
        hypotheses = generate_and_rank_hypotheses(bundle.comparison, history=history, action_a=a, action_b=b,
                                                  resource_accesses=bundle.resource_accesses, threats=bundle.threats)
        for hyp in hypotheses:
            if hyp.proposed_mechanism.startswith("prevents_mating_threat_"):
                reports.append(falsify_hypothesis(hyp, bundle.comparison, history=history, action_a=a, action_b=b))
        if not any(r.outcome == FalsificationOutcome.SURVIVED for r in reports):
            raise ValueError("Mating contrast did not survive falsification")
    return bundle, tuple(proofs), tuple(reports)


def _structural_signature(position: chess.Board) -> tuple:
    return (int(position.pawns), tuple(sorted(p.symbol() for p in position.piece_map().values())))


def _distinct_drill_histories(history: PositionHistory, board: chess.Board, defense: str, distractor: str):
    """Search new legal two-ply continuations, split by the actual bounded mate predicate.

    Require a changed pawn structure or piece inventory, not merely updated counters
    or a color reflection. Reuse the cue but not the memorized board arrangement.
    """
    used = {_structural_signature(board)}
    positive = negative = boundary = None
    for first in sorted(board.legal_moves, key=lambda m: m.uci()):
        child = board.copy(stack=True)
        child.push(first)
        if child.is_game_over():
            continue
        for second in sorted(child.legal_moves, key=lambda m: m.uci()):
            candidate = child.copy(stack=True)
            candidate.push(second)
            if (candidate.is_game_over() or _structural_signature(candidate) in used
                    or any(chess.Move.from_uci(m) not in candidate.legal_moves for m in (defense, distractor))):
                continue
            safe = not _mating_replies(candidate, defense)
            unsafe = bool(_mating_replies(candidate, distractor))
            if not safe:
                continue
            if (unsafe and positive is None) or (not unsafe and negative is None) or (unsafe and boundary is None):
                drill = advance_history(advance_history(history, first.uci()), second.uci())
                if unsafe and positive is None:
                    positive = drill
                    used.add(_structural_signature(candidate))
                elif not unsafe:
                    negative = drill
                    used.add(_structural_signature(candidate))
                else:
                    candidate.push_uci(distractor)
                    if _structural_signature(candidate) in used:
                        continue
                    boundary = advance_history(drill, distractor)
                    used.add(_structural_signature(candidate))
            if positive is not None and negative is not None and boundary is not None:
                return positive, negative, boundary
    raise ValueError("No structurally distinct verified transfer, discrimination and boundary positions")


class ExerciseStore:
    """In-memory server-side store keeping exercise solutions hidden prior to attempt submission."""

    def __init__(self, *, player_store: PlayerModelStore | None = None, player_id: str | None = None,
                 game_id: str | None = None, longitudinal_consent: bool = False,
                 is_ephemeral: bool = True, is_demo: bool = False) -> None:
        self._lock = threading.Lock()
        self._player_store = player_store.for_account(player_id) if player_store is not None and player_id else None
        self._player_id = player_id
        self._game_id = game_id
        self._flags = dict(longitudinal_consent=longitudinal_consent, is_ephemeral=is_ephemeral, is_demo=is_demo)
        self._persistent = bool(self._player_store and self._game_id and PlayerModelStore.eligible(**self._flags))
        self._records: dict[str, ExerciseRecord] = {}
        self._cards: dict[str, FSRSCard] = {}

    def generate_exercise_set(
        self,
        *,
        root_history: PositionHistory,
        concept: TeachingConcept,
        positive_move_uci: str,
        negative_distractor_uci: str,
        boundary_fen: str | None = None,
        boundary_solution_uci: str | None = None,
        stockfish_pool: StockfishPool | None = None,
        syzygy: SyzygyProber | None = None,
        source_evidence: tuple[EvidenceGraph, str] | None = None,
    ) -> tuple[ExercisePublic, ...]:
        """Generate all 3 mandatory exercise categories with server-side hidden answers."""
        if load_active_teaching_concepts().get(concept.concept_id) != concept or concept.concept_id not in PREDICATES:
            raise ValueError(f"cannot generate exercises for non-ACTIVE or altered concept {concept.concept_id!r}")

        if not verify_position_history(root_history).passed:
            raise ValueError("Invalid exercise root history")
        board = chess.Board(root_history.starting_fen)
        for uci in root_history.moves_uci:
            board.push(chess.Move.from_uci(uci))
        legal_ucis = [m.uci() for m in board.legal_moves]
        if positive_move_uci not in legal_ucis:
            raise ValueError(f"positive_move_uci {positive_move_uci!r} is illegal in root position")
        if negative_distractor_uci not in legal_ucis:
            raise ValueError(f"negative_distractor_uci {negative_distractor_uci!r} is illegal in root position")

        if concept.concept_id == "mating_threat":
            if source_evidence is not None:
                pair = (positive_move_uci, negative_distractor_uci)
                check_live_contrast(*source_evidence, root_history, pair, concept.concept_id,
                                    replay_contrast(root_history, pair, concept.concept_id))
            refutations = _mating_replies(board, negative_distractor_uci)
            if not refutations or _mating_replies(board, positive_move_uci):
                raise ValueError("Require a verified mate in one after the distractor and none after the defense")
            if board.is_game_over():
                raise ValueError("Terminal root")
            root_fen = board.fen()
            choices = (positive_move_uci, negative_distractor_uci)
            transfer, discrimination, boundary_history = _distinct_drill_histories(
                root_history, board, positive_move_uci, negative_distractor_uci)
            _checked_mate_contrast(transfer, *choices, applies=True)
            _checked_mate_contrast(discrimination, *choices, applies=False)
            transfer_board = chess.Board(transfer.current_position.fen_standard)
            negative_board = chess.Board(discrimination.current_position.fen_standard)
            transfer_refutation = _mating_replies(transfer_board, negative_distractor_uci)[0]
            if boundary_fen is None:
                boundary = chess.Board(boundary_history.current_position.fen_standard)
            else:
                boundary = chess.Board(boundary_fen)
                boundary_history = build_position_history(boundary_fen, ())
            if (not boundary.is_valid() or boundary.is_game_over() or
                    _structural_signature(boundary) in {_structural_signature(b) for b in (board, transfer_board, negative_board)}):
                raise ValueError("Require a distinct, valid and ongoing boundary position")
            mate_moves, other_moves = [], []
            for move in list(boundary.legal_moves):
                boundary.push(move)
                (mate_moves if boundary.is_checkmate() else other_moves).append(move.uci())
                boundary.pop()
            if not mate_moves or not other_moves or (boundary_solution_uci and boundary_solution_uci not in mate_moves):
                raise ValueError("Invalid boundary mate solution or no contrast")
            proof = prove_forced_mate(boundary_history, horizon_plies=1)
            if proof.verdict != ProofVerdict.PROVED or not verify_proof_certificate(boundary_history, proof).passed:
                raise ValueError("Boundary mate proof verification failed")
            actions = {a.move_uci: a for a in enumerate_decision_actions(boundary_history) if a.move_uci}
            compare_counterfactual(boundary_history, actions[mate_moves[0]], actions[other_moves[0]])
            specs = [
                ("POSITIVE_TRANSFER", transfer_board.fen(), "Which move prevents immediate checkmate?",
                 choices, (positive_move_uci,), True,
                 f"{negative_distractor_uci} allows {transfer_refutation} mate. {positive_move_uci} prevents mate in one."),
                ("NEGATIVE_DISCRIMINATION", negative_board.fen(),
                 "Which listed move demonstrates that the original mating threat no longer requires the same defense?",
                 choices, (negative_distractor_uci,), False,
                 f"After {negative_distractor_uci}, the opponent has no legal mate in one. "
                 "The original mating-threat defense is not necessary to prevent immediate mate."),
                ("BOUNDARY_CASE", boundary.fen(), "Which move actually gives checkmate?",
                 tuple(mate_moves + other_moves[:3]), tuple(mate_moves), True,
                 f"The mating moves are {', '.join(mate_moves)}. The king has no legal reply."),
            ]

        else:
            if boundary_fen is not None or boundary_solution_uci is not None:
                raise ValueError("Explicit boundary overrides are not accepted for this predicate")
            specs = generate_concept_drills(
                root_history, concept.concept_id, (positive_move_uci, negative_distractor_uci),
                stockfish_pool=stockfish_pool, syzygy=syzygy, source_evidence=source_evidence,
            )

        publics: list[ExercisePublic] = []
        records: list[ExerciseRecord] = []
        with self._lock:
            for category, fen, prompt, ch, acceptable, applies, expl in specs:
                ex_id = secrets.token_hex(12)
                shuffled = list(ch)
                secrets.SystemRandom().shuffle(shuffled)
                pub = ExercisePublic(
                    exercise_id=ex_id,
                    concept_id=concept.concept_id,
                    category=category,
                    fen=fen,
                    prompt=prompt,
                    candidate_choices_uci=tuple(shuffled),
                    recognition_cues=concept.recognition_cues,
                )
                rec = ExerciseRecord(
                    public=pub,
                    acceptable_moves_uci=acceptable,
                    expected_concept_applies=applies,
                    solution_explanation=expl,
                )
                if len(self._records) >= 96:
                    del self._records[next(iter(self._records))]
                records.append(rec)
                if not self._persistent:
                    self._records[ex_id] = rec
                publics.append(pub)
        if self._persistent and not self._player_store.save_exercises(
                self._player_id, self._game_id, [asdict(rec) for rec in records], **self._flags):
            raise PermissionError("Longitudinal consent unavailable")
        return tuple(publics)

    def get_public_exercise(self, exercise_id: str) -> ExercisePublic | None:
        if self._persistent:
            payload = self._player_store.load_exercise(self._player_id, exercise_id)
            return _record_from_payload(payload).public if payload else None
        with self._lock:
            rec = self._records.get(exercise_id)
            return rec.public if rec is not None else None

    def submit_attempt(
        self,
        exercise_id: str,
        submitted_move_uci: str,
        *,
        elapsed_days: float = 0.0,
    ) -> ExerciseAttemptResult:
        """Grade a submitted move against hidden server-side solution and update FSRS card."""
        if self._persistent:
            def updater(payload, old_card, elapsed):
                rec = _record_from_payload(payload)
                card = FSRSCard(**old_card) if old_card else _new_card(rec.public.concept_id, exercise_id)
                result = _grade(rec, card, submitted_move_uci, elapsed)
                return asdict(result.updated_card), result
            result = self._player_store.review_exercise(self._player_id, exercise_id, updater, **self._flags)
            if result is None:
                raise KeyError("Exercise unavailable")
            return result
        with self._lock:
            rec = self._records.get(exercise_id)
            if rec is None:
                raise KeyError("Exercise unavailable")
            key = rec.public.concept_id
            card = self._cards.get(key, _new_card(key))
            result = _grade(rec, card, submitted_move_uci, elapsed_days)
            self._cards[key] = result.updated_card
            return result


def _record_from_payload(payload: dict) -> ExerciseRecord:
    pub = dict(payload["public"])
    pub["candidate_choices_uci"] = tuple(pub["candidate_choices_uci"])
    pub["recognition_cues"] = tuple(pub["recognition_cues"])
    return ExerciseRecord(ExercisePublic(**pub), tuple(payload["acceptable_moves_uci"]),
                          payload["expected_concept_applies"], payload["solution_explanation"])


def _new_card(concept_id: str, exercise_id: str | None = None) -> FSRSCard:
    return FSRSCard(card_id=identity_digest("fsrs", concept_id, exercise_id)[:16], concept_id=concept_id)


def _grade(rec: ExerciseRecord, card: FSRSCard, submitted_move_uci: str, elapsed_days: float) -> ExerciseAttemptResult:
    board = chess.Board(rec.public.fen)
    clean = submitted_move_uci.strip()
    try:
        legal = chess.Move.from_uci(clean) in board.legal_moves
    except ValueError:
        legal = False
    correct = legal and clean in rec.acceptable_moves_uci
    updated = schedule_fsrs_review(card, 3 if correct else 1, elapsed_days=elapsed_days)
    return ExerciseAttemptResult(rec.public.exercise_id, rec.public.category, clean, legal,
                                 correct, rec.acceptable_moves_uci, rec.expected_concept_applies,
                                 rec.solution_explanation, updated)


__all__ = [
    "ExerciseAttemptResult",
    "ExerciseCategory",
    "ExercisePublic",
    "ExerciseRecord",
    "ExerciseStore",
    "FSRSCard",
    "FSRSRating",
    "FourLevelLesson",
    "build_four_level_lesson",
    "fsrs_retrievability",
    "load_active_teaching_concepts",
    "schedule_fsrs_review",
]
