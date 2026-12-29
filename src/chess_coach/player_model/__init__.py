"""20. Observable misconception taxonomy, interactive diagnosis, and consented player model (REQ-024).

Enforces strict epistemic and privacy boundaries:
- Classifies behavior strictly into the 8 observable categories of `BehavioralHypothesis`
  without inventing private mental states ("mind-reading").
- Optional interactive self-report diagnosis validates moves on a fresh chess.Board and
  computes `earliest_self_report_divergence_ply`.
- Longitudinal persistence is strictly opt-in (`longitudinal_consent=True`) and strictly
  excludes ephemeral/demo games (`is_ephemeral=True`).
- Normalizes recurring error rates by independently detected opportunities with Wilson 95%
  confidence intervals and suppresses weakness declarations below minimum sample thresholds.
- Supports complete permanent erasure via `delete_player(player_id)`.
"""

from __future__ import annotations

import math
import json
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import chess

from chess_coach.contracts.chess_domain import PositionHistory, identity_digest
from .persistence import PLAYER_TABLES, RelationalAdapter
from chess_coach.contracts.education import BehavioralHypothesis
from chess_coach.contracts.epistemic import EvidenceTag, Quantifier, Scope, Source, Status
from chess_coach.contracts.oracles import HumanPolicy

BehavioralCategory = Literal[
    "OBSERVABLE_ACTION",
    "OBSERVABLE_CONSEQUENCE",
    "ATTRACTIVE_CHARACTERISTIC",
    "MODEL_PREDICTED_TENDENCY",
    "PLAYER_SELF_REPORT",
    "POSSIBLE_MISCONCEPTION",
    "ESTABLISHED_KNOWLEDGE_GAP",
    "UNKNOWN_RATIONALE",
]


@dataclass(frozen=True)
class SelfReportDiagnosis:
    """Result of validating a player's self-reported calculation against a reference line."""

    hypothesis: BehavioralHypothesis
    proposed_line_valid: bool
    first_illegal_ply: int | None
    earliest_divergence_ply: int | None
    matched_prefix_plies: int


@dataclass(frozen=True)
class ConceptExposureStats:
    """Opportunity-normalized recurring-error statistics for a single player and concept."""

    player_id: str
    concept_id: str
    opportunities: int
    errors: int
    conditional_error_rate: float | None
    severity_sum: float
    recency_weighted_error_rate: float | None
    wilson_ci_95: tuple[float, float] | None
    distinct_games: int
    weakness_declared: bool
    suppression_reason: str | None
    game_balanced_error_rate: float | None = None
    within_game_correlation: float | None = None


def wilson_score_interval(
    errors: int,
    opportunities: int,
    z: float = 1.959963984540054,
) -> tuple[float, float]:
    """Compute exact 95% Wilson score confidence interval for binomial proportion."""
    if opportunities <= 0:
        raise ValueError("opportunities must be positive")
    if errors < 0 or errors > opportunities:
        raise ValueError("errors must satisfy 0 <= errors <= opportunities")
    n = float(opportunities)
    p = errors / n
    z2 = z * z
    denom = 1.0 + z2 / n
    center = (p + z2 / (2.0 * n)) / denom
    half = (z / denom) * math.sqrt((p * (1.0 - p) + z2 / (4.0 * n)) / n)
    return (max(0.0, center - half), min(1.0, center + half))


def classify_observable_behavior(
    *,
    decision_id: str,
    played_move_uci: str,
    category: BehavioralCategory | None = None,
    observable_labels: Sequence[str] = (),
    human_policy: HumanPolicy | None = None,
    opportunity_stats: ConceptExposureStats | None = None,
) -> BehavioralHypothesis:
    """Emit an observable, non-mind-reading BehavioralHypothesis with explicit provenance."""
    chosen_category: BehavioralCategory
    source: Source
    status: Status
    scope: Scope
    quant: Quantifier
    labels = list(observable_labels)

    if category is not None:
        chosen_category = category
        if category == "PLAYER_SELF_REPORT":
            source, status, scope, quant = (
                Source.PLAYER_SELF_REPORT,
                Status.VERIFIED,
                Scope.SPECIFIC_ACTION,
                Quantifier.EXISTS,
            )
        elif category == "MODEL_PREDICTED_TENDENCY":
            source, status, scope, quant = (
                Source.HUMAN_POLICY_MODEL,
                Status.MODEL_PREDICTED,
                Scope.POLICY_WEIGHTED_CONTINUATIONS,
                Quantifier.POLICY_EXPECTATION,
            )
        elif category == "ESTABLISHED_KNOWLEDGE_GAP":
            source, status, scope, quant = (
                Source.EDUCATIONAL_RULE,
                Status.CONDITIONAL,
                Scope.SPECIFIC_PLAYER_HISTORY,
                Quantifier.SOME_EXAMINED,
            )
        elif category == "POSSIBLE_MISCONCEPTION":
            source, status, scope, quant = (
                Source.EDUCATIONAL_RULE,
                Status.HYPOTHESIZED,
                Scope.SPECIFIC_ACTION,
                Quantifier.EXISTS,
            )
        elif category in ("OBSERVABLE_ACTION", "OBSERVABLE_CONSEQUENCE", "ATTRACTIVE_CHARACTERISTIC"):
            source, status, scope, quant = (
                Source.CHESS_RULES,
                Status.VERIFIED,
                Scope.SPECIFIC_ACTION,
                Quantifier.EXISTS,
            )
        else:
            source, status, scope, quant = (
                Source.EDUCATIONAL_RULE,
                Status.UNKNOWN,
                Scope.SPECIFIC_ACTION,
                Quantifier.EXISTS,
            )
    elif opportunity_stats is not None and opportunity_stats.weakness_declared:
        chosen_category = "ESTABLISHED_KNOWLEDGE_GAP"
        source, status, scope, quant = (
            Source.EDUCATIONAL_RULE,
            Status.CONDITIONAL,
            Scope.SPECIFIC_PLAYER_HISTORY,
            Quantifier.SOME_EXAMINED,
        )
        labels.append(f"recurring_gap:{opportunity_stats.concept_id}")
    elif (
        human_policy is not None
        and human_policy.status == "AVAILABLE"
        and human_policy.raw_legal_probs.get(played_move_uci, 0.0) >= 0.25
    ):
        chosen_category = "MODEL_PREDICTED_TENDENCY"
        source, status, scope, quant = (
            Source.HUMAN_POLICY_MODEL,
            Status.MODEL_PREDICTED,
            Scope.POLICY_WEIGHTED_CONTINUATIONS,
            Quantifier.POLICY_EXPECTATION,
        )
        labels.append("high_human_policy_prior")
    elif labels:
        chosen_category = "OBSERVABLE_ACTION"
        source, status, scope, quant = (
            Source.CHESS_RULES,
            Status.VERIFIED,
            Scope.SPECIFIC_ACTION,
            Quantifier.EXISTS,
        )
    else:
        chosen_category = "UNKNOWN_RATIONALE"
        source, status, scope, quant = (
            Source.EDUCATIONAL_RULE,
            Status.UNKNOWN,
            Scope.SPECIFIC_ACTION,
            Quantifier.EXISTS,
        )
        labels.append("rationale_not_observable_from_move_alone")

    behavior_id = identity_digest("behavior", decision_id, played_move_uci, chosen_category, labels)[:24]
    return BehavioralHypothesis(
        behavior_id=behavior_id,
        decision_id=decision_id,
        category=chosen_category,
        misconception_labels=tuple(dict.fromkeys(labels)),
        earliest_self_report_divergence_ply=None,
        evidence_tag=EvidenceTag(
            source=source,
            scope=scope,
            status=status,
            quantifier=quant,
        ),
    )


def diagnose_player_self_report(
    root_history: PositionHistory,
    proposed_line_uci: Sequence[str],
    reference_line_uci: Sequence[str],
    *,
    decision_id: str,
) -> SelfReportDiagnosis:
    """Validate a player's self-reported line on a fresh board and find earliest divergence ply."""
    board = chess.Board(root_history.starting_fen)
    for uci in root_history.moves_uci:
        board.push(chess.Move.from_uci(uci))

    first_illegal_ply: int | None = None
    legal_proposed: list[str] = []
    for idx, raw_uci in enumerate(proposed_line_uci):
        try:
            move = chess.Move.from_uci(raw_uci.strip())
        except ValueError:
            first_illegal_ply = idx
            break
        if move not in board.legal_moves:
            first_illegal_ply = idx
            break
        board.push(move)
        legal_proposed.append(move.uci())

    # Compare legal proposed line against reference line ply-by-ply
    earliest_div: int | None = None
    matched = 0
    limit = min(len(legal_proposed), len(reference_line_uci))
    for idx in range(limit):
        if legal_proposed[idx] != reference_line_uci[idx]:
            earliest_div = idx
            break
        matched += 1

    if earliest_div is None:
        if first_illegal_ply is not None:
            earliest_div = first_illegal_ply
        elif len(legal_proposed) != len(reference_line_uci):
            earliest_div = limit

    labels: list[str] = []
    if first_illegal_ply is not None:
        labels.append(f"illegal_move_in_self_report_at_ply_{first_illegal_ply}")
    elif earliest_div is not None:
        labels.append(f"divergence_from_reference_at_ply_{earliest_div}")
    else:
        labels.append("self_report_matches_reference_line")

    beh = BehavioralHypothesis(
        behavior_id=identity_digest("self_report", decision_id, list(proposed_line_uci), earliest_div)[:24],
        decision_id=decision_id,
        category="PLAYER_SELF_REPORT",
        misconception_labels=tuple(labels),
        earliest_self_report_divergence_ply=earliest_div,
        evidence_tag=EvidenceTag(
            source=Source.PLAYER_SELF_REPORT,
            scope=Scope.SPECIFIC_CONTINUATION,
            status=Status.VERIFIED,
            quantifier=Quantifier.EXISTS,
        ),
    )
    return SelfReportDiagnosis(
        hypothesis=beh,
        proposed_line_valid=(first_illegal_ply is None),
        first_illegal_ply=first_illegal_ply,
        earliest_divergence_ply=earliest_div,
        matched_prefix_plies=matched,
    )


class PlayerModelStore:
    """Trusted account repository; bind to the authenticated account before exposing it to callers."""

    def __init__(self, db_path: Path | None = None, *, adapter: RelationalAdapter | None = None,
                 account_id: str | None = None, clock: Callable[[], float] = time.time,
                 require_explicit_consent: bool = False) -> None:
        self.adapter = adapter or RelationalAdapter.configured(db_path)
        self.account_id = self._valid_id(account_id) if account_id is not None else None
        self.clock = clock
        self._require_explicit_consent = bool(require_explicit_consent)
        self._closed = False
        self.adapter.initialize()

    @staticmethod
    def _valid_id(value: str) -> str:
        if not isinstance(value, str) or not value or len(value) > 128 or any(ord(ch) < 33 or ord(ch) > 126 for ch in value):
            raise ValueError("Invalid account scope")
        return value

    def _scope(self, player_id: str) -> str:
        if self._closed:
            raise RuntimeError("Account repository is closed")
        player = self._valid_id(player_id)
        if self.account_id is not None and player != self.account_id:
            raise PermissionError("Account scope mismatch")
        return player

    def for_account(self, account_id: str) -> PlayerModelStore:
        """Bind a trusted service repository to a single authenticated user_id."""
        return PlayerModelStore(
            adapter=self.adapter,
            account_id=self._scope(account_id),
            clock=self.clock,
            require_explicit_consent=self._require_explicit_consent,
        )

    @staticmethod
    def eligible(*, longitudinal_consent: bool, is_ephemeral: bool, is_demo: bool) -> bool:
        return longitudinal_consent is True and is_ephemeral is False and is_demo is False

    def get_consent(self, player_id: str) -> bool:
        """Return True only when an explicit longitudinal_consent=1 record exists."""
        player_id = self._scope(player_id)
        with self.adapter.transaction() as conn:
            return self.adapter.lock_consent(conn, player_id) == 1

    def set_consent(self, player_id: str, consent: bool) -> None:
        """Explicit account preference update; never implicitly re-enable a revoked account."""
        player_id = self._scope(player_id)
        if type(consent) is not bool:
            raise ValueError("Consent must be an explicit boolean")
        with self.adapter.transaction(write=True) as conn:
            self.adapter.execute(conn,
                "INSERT INTO longitudinal_consent(player_id,consent) VALUES (?,?) "
                "ON CONFLICT(player_id) DO UPDATE SET consent=excluded.consent", (player_id, int(consent)))

    def _authorize_write(self, conn, player_id: str) -> bool:
        if self._require_explicit_consent:
            return self.adapter.lock_consent(conn, player_id) == 1
        # A trusted first explicit opt-in may create the consent preference. A revoked
        # preference cannot be overwritten by stale analysis or exercise submissions.
        self.adapter.execute(conn, "INSERT INTO longitudinal_consent(player_id,consent) VALUES (?,1) "
                             "ON CONFLICT(player_id) DO NOTHING", (player_id,))
        return self.adapter.lock_consent(conn, player_id) == 1

    def record_opportunity_event(
        self, *, player_id: str, concept_id: str, game_id: str, decision_id: str,
        had_error: bool, severity: float = 0.0, longitudinal_consent: bool = False,
        is_ephemeral: bool = True, is_demo: bool = False, recorded_at: float | None = None,
    ) -> bool:
        """Record one independently detected opportunity from a trusted engine caller."""
        player_id = self._scope(player_id)
        if not self.eligible(longitudinal_consent=longitudinal_consent, is_ephemeral=is_ephemeral, is_demo=is_demo):
            return False
        ts = self.clock() if recorded_at is None else float(recorded_at)
        if not math.isfinite(ts) or not math.isfinite(severity) or severity < 0 or type(had_error) is not bool:
            raise ValueError("Invalid opportunity event")
        with self.adapter.transaction(write=True) as conn:
            if not self._authorize_write(conn, player_id):
                return False
            self.adapter.execute(conn,
                """INSERT INTO longitudinal_opportunities
                   (player_id,concept_id,game_id,decision_id,had_error,severity,recorded_at)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(player_id,concept_id,game_id,decision_id) DO NOTHING""",
                (player_id, concept_id, game_id, decision_id, int(had_error), severity, ts))
        return True

    def record_mating_decision(self, *, player_id: str, game, ply: int,
                               longitudinal_consent: bool = False, is_demo: bool = True) -> bool:
        """Detect genuine immediate-mate-defense opportunities from an owned saved game.

        The future application adapter supplies trusted account/game provenance, not
        client-submitted IDs. Record only when at least one legal action avoids mate
        in one and another allows it, including successful decisions.
        """
        from chess_coach.state import board_from_history
        from chess_coach.tactics import find_mate_in_one_moves
        from chess_coach.verify import verify_position_history

        player_id = self._scope(player_id)
        if not self.eligible(longitudinal_consent=longitudinal_consent,
                             is_ephemeral=game.context.is_ephemeral, is_demo=is_demo):
            return False
        if not 0 <= ply < len(game.moves_uci):
            raise ValueError("Decision outside game")
        history = game.histories[ply]
        if not verify_position_history(history).passed:
            raise ValueError("Invalid game history")
        board = board_from_history(history)
        if board.is_game_over():
            return False
        errors = set()
        safe = set()
        for move in board.legal_moves:
            child = board.copy(stack=True)
            child.push(move)
            (errors if not child.is_game_over() and find_mate_in_one_moves(child) else safe).add(move.uci())
        played = game.moves_uci[ply]
        if not errors or not safe or played not in errors | safe:
            return False
        return self.record_opportunity_event(
            player_id=player_id, concept_id="mating_threat", game_id=game.context.game_id,
            decision_id=identity_digest("opportunity", game.context.game_id, ply),
            had_error=played in errors, severity=float(played in errors),
            longitudinal_consent=longitudinal_consent, is_ephemeral=game.context.is_ephemeral,
            is_demo=is_demo)

    def get_concept_stats(
        self,
        player_id: str,
        concept_id: str,
        *,
        min_opportunities: int = 5,
        min_distinct_games: int = 2,
        weakness_rate_threshold: float = 0.35,
        recency_half_life_days: float = 30.0,
        now_ts: float | None = None,
    ) -> ConceptExposureStats:
        """Compute opportunity-normalized rates, Wilson CI, and sample-gated weakness flag."""
        player_id = self._scope(player_id)
        with self.adapter.transaction() as conn:
            rows = self.adapter.execute(conn,
                """
                SELECT game_id, had_error, severity, recorded_at
                FROM longitudinal_opportunities
                WHERE player_id = ? AND concept_id = ?
                  AND EXISTS (SELECT 1 FROM longitudinal_consent c
                              WHERE c.player_id=longitudinal_opportunities.player_id AND c.consent=1)
                ORDER BY recorded_at ASC, game_id, decision_id
                """,
                (player_id, concept_id),
            ).fetchall()

        rows = [tuple(r[k] for k in ("game_id", "had_error", "severity", "recorded_at"))
                if isinstance(r, dict) else tuple(r) for r in rows]
        n = len(rows)
        if n == 0:
            return ConceptExposureStats(
                player_id=player_id,
                concept_id=concept_id,
                opportunities=0,
                errors=0,
                conditional_error_rate=None,
                severity_sum=0.0,
                recency_weighted_error_rate=None,
                wilson_ci_95=None,
                distinct_games=0,
                weakness_declared=False,
                suppression_reason="NO_OPPORTUNITIES_RECORDED",
            )

        now = self.clock() if now_ts is None else float(now_ts)
        half_life_sec = max(1.0, recency_half_life_days * 86400.0)
        errors = sum(int(r[1]) for r in rows)
        sev_sum = sum(float(r[2]) for r in rows)
        by_game: dict[str, list[int]] = {}
        for game, err, _, _ in rows:
            by_game.setdefault(str(game), []).append(int(err))
        distinct_games = len(by_game)
        balanced = sum(sum(group) / len(group) for group in by_game.values()) / distinct_games
        rate = errors / float(n)
        ci = wilson_score_interval(errors, n)
        # Ordered within-game pairs permit an exchangeable binary correlation
        # estimate; it is undefined if no pairs exist or outcome variance is zero.
        pairs = sum(len(group) * (len(group) - 1) for group in by_game.values())
        jointly_wrong = sum(sum(group) * (sum(group) - 1) for group in by_game.values())
        correlation = (max(-1.0, min(1.0, (jointly_wrong / pairs - rate * rate) / (rate * (1-rate))))
                       if pairs and 0 < rate < 1 else None)

        w_num = 0.0
        w_den = 0.0
        for _, err, _, rec_ts in rows:
            age = max(0.0, now - float(rec_ts))
            w = 0.5 ** (age / half_life_sec)
            w_num += w * int(err)
            w_den += w
        recency_rate = (w_num / w_den) if w_den > 0.0 else rate

        suppression_reason: str | None = None
        weakness = False
        if n < min_opportunities:
            suppression_reason = f"INSUFFICIENT_OPPORTUNITIES:{n}<{min_opportunities}"
        elif distinct_games < min_distinct_games:
            suppression_reason = f"INSUFFICIENT_DISTINCT_GAMES:{distinct_games}<{min_distinct_games}"
        elif ci[0] < weakness_rate_threshold or balanced < weakness_rate_threshold:
            suppression_reason = "BELOW_WEAKNESS_THRESHOLD"
        else:
            weakness = rate >= weakness_rate_threshold

        return ConceptExposureStats(
            player_id=player_id,
            concept_id=concept_id,
            opportunities=n,
            errors=errors,
            conditional_error_rate=round(rate, 6),
            severity_sum=round(sev_sum, 6),
            recency_weighted_error_rate=round(recency_rate, 6),
            wilson_ci_95=(round(ci[0], 6), round(ci[1], 6)),
            distinct_games=distinct_games,
            weakness_declared=weakness,
            suppression_reason=suppression_reason,
            game_balanced_error_rate=round(balanced, 6),
            within_game_correlation=round(correlation, 6) if correlation is not None else None,
        )

    def list_player_concepts(self, player_id: str) -> tuple[str, ...]:
        player_id = self._scope(player_id)
        with self.adapter.transaction() as conn:
            rows = self.adapter.execute(conn,
                "SELECT DISTINCT o.concept_id FROM longitudinal_opportunities o "
                "JOIN longitudinal_consent c ON c.player_id=o.player_id AND c.consent=1 "
                "WHERE o.player_id=? ORDER BY o.concept_id",
                (player_id,)).fetchall()
        return tuple(str(r["concept_id"] if isinstance(r, dict) else r[0]) for r in rows)

    def ranked_concepts(self, player_id: str) -> tuple[ConceptExposureStats, ...]:
        stats = [self.get_concept_stats(player_id, concept) for concept in self.list_player_concepts(player_id)]
        # Rank by conservative conditional rate, not raw error count.
        return tuple(sorted(stats, key=lambda row: (not row.weakness_declared,
            -(row.wilson_ci_95 or (0.0, 0.0))[0], row.concept_id)))

    def save_exercises(self, player_id: str, game_id: str, records: Sequence[dict], *,
                       longitudinal_consent: bool = False, is_ephemeral: bool = True,
                       is_demo: bool = False) -> bool:
        player_id = self._scope(player_id)
        if not self.eligible(longitudinal_consent=longitudinal_consent, is_ephemeral=is_ephemeral, is_demo=is_demo):
            return False
        with self.adapter.transaction(write=True) as conn:
            if not self._authorize_write(conn, player_id):
                return False
            for record in records:
                public = record["public"]
                self.adapter.execute(conn, "INSERT INTO longitudinal_exercises "
                    "(player_id,exercise_id,concept_id,game_id,record_json) VALUES (?,?,?,?,?) "
                    "ON CONFLICT(player_id,exercise_id) DO NOTHING",
                    (player_id, public["exercise_id"], public["concept_id"], game_id, json.dumps(record)))
        return True

    def load_exercise(self, player_id: str, exercise_id: str) -> dict | None:
        player_id = self._scope(player_id)
        with self.adapter.transaction() as conn:
            row = self.adapter.execute(conn, "SELECT e.record_json FROM longitudinal_exercises e "
                "JOIN longitudinal_consent c ON c.player_id=e.player_id AND c.consent=1 "
                "WHERE e.player_id=? AND e.exercise_id=?", (player_id, exercise_id)).fetchone()
        return json.loads(row["record_json"] if isinstance(row, dict) else row[0]) if row else None

    def review_exercise(self, player_id: str, exercise_id: str, updater: Callable, *,
                        longitudinal_consent: bool = False, is_ephemeral: bool = True,
                        is_demo: bool = False):
        """Apply a review and persist its due date atomically, only for an existing owned exercise."""
        player_id = self._scope(player_id)
        if not self.eligible(longitudinal_consent=longitudinal_consent, is_ephemeral=is_ephemeral, is_demo=is_demo):
            return None
        with self.adapter.transaction(write=True) as conn:
            if self.adapter.lock_consent(conn, player_id) != 1:
                return None
            record = self.adapter.execute(conn, "SELECT concept_id,record_json FROM longitudinal_exercises "
                "WHERE player_id=? AND exercise_id=?", (player_id, exercise_id)).fetchone()
            if record is None:
                return None
            concept, payload = (record["concept_id"], record["record_json"]) if isinstance(record, dict) else record
            old = self.adapter.execute(conn, "SELECT card_json,reviewed_at FROM longitudinal_reviews "
                "WHERE player_id=? AND exercise_id=?", (player_id, exercise_id)).fetchone()
            old_card, last = ((old["card_json"], old["reviewed_at"]) if isinstance(old, dict) else old) if old else (None, None)
            now = self.clock()
            updated, result = updater(json.loads(payload), json.loads(old_card) if old_card else None,
                                      max(0.0, (now - last) / 86400) if last is not None else 0.0)
            self.adapter.execute(conn, "INSERT INTO longitudinal_reviews "
                "(player_id,exercise_id,concept_id,card_json,reviewed_at,due_at) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(player_id,exercise_id) DO UPDATE SET card_json=excluded.card_json,"
                "reviewed_at=excluded.reviewed_at,due_at=excluded.due_at",
                (player_id, exercise_id, concept, json.dumps(updated), now, now + updated["next_interval_days"] * 86400))
            return result

    def due_reviews(self, player_id: str) -> tuple[tuple[str, float], ...]:
        player_id = self._scope(player_id)
        with self.adapter.transaction() as conn:
            rows = self.adapter.execute(conn, "SELECT r.exercise_id,r.due_at FROM longitudinal_reviews r "
                "JOIN longitudinal_consent c ON c.player_id=r.player_id AND c.consent=1 "
                "WHERE r.player_id=? AND r.due_at<=? ORDER BY r.due_at,r.exercise_id", (player_id, self.clock())).fetchall()
        return tuple((r["exercise_id"], r["due_at"]) if isinstance(r, dict) else tuple(r) for r in rows)

    def _erase(self, conn, player_id: str) -> tuple[int, bool]:
        self.adapter.lock_consent(conn, player_id)
        deleted = sum(self.adapter.execute(conn, f"DELETE FROM {table} WHERE player_id=?", (player_id,)).rowcount
                      for table in PLAYER_TABLES)
        self.adapter.execute(conn, "DELETE FROM longitudinal_consent WHERE player_id=?", (player_id,))
        erased = all(self.adapter.execute(conn, f"SELECT 1 FROM {table} WHERE player_id=? LIMIT 1",
                                         (player_id,)).fetchone() is None
                     for table in (*PLAYER_TABLES, "longitudinal_consent"))
        return deleted, erased

    def erase_once(self, player_id: str, nonce: str, expires: int) -> tuple[int, bool] | None:
        """Consume a signed grant and hard-delete all longitudinal rows atomically."""
        import hashlib
        player_id = self._scope(player_id)
        if (not isinstance(nonce, str) or not nonce or nonce != nonce.strip() or len(nonce) > 128
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in nonce)):
            return None
        try:
            digest = hashlib.sha256(nonce.encode("utf-8", errors="strict")).hexdigest()
        except UnicodeEncodeError:
            return None
        now = int(self.clock())
        if expires <= now:
            return None
        with self.adapter.transaction(write=True) as conn:
            self.adapter.execute(conn, "DELETE FROM consumed_grants WHERE expires<=?", (now,))
            used = self.adapter.execute(conn, "INSERT INTO consumed_grants(digest,expires) VALUES (?,?) "
                "ON CONFLICT(digest) DO NOTHING", (digest, expires))
            if used.rowcount != 1:
                return None
            return self._erase(conn, player_id)

    def delete_player(self, player_id: str) -> int:
        player_id = self._scope(player_id)
        with self.adapter.transaction(write=True) as conn:
            count, erased = self._erase(conn, player_id)
            if not erased:
                raise RuntimeError("Longitudinal erasure failed")
            return count

    def close(self) -> None:
        """Close this account repository; connections are already transaction-scoped."""
        self._closed = True


__all__ = [
    "BehavioralCategory",
    "ConceptExposureStats",
    "PlayerModelStore",
    "SelfReportDiagnosis",
    "classify_observable_behavior",
    "diagnose_player_self_report",
    "wilson_score_interval",
]
