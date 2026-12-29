"""03. Exact FIDE terminal adjudication and checksum-verified Syzygy WDL/DTZ probing (REQ-005)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import chess
import chess.syzygy

from chess_coach.audit import SyzygyCache, make_syzygy_cache_key
from chess_coach.config import LOCK, verify_file
from chess_coach.contracts.chess_domain import PositionHistory, RuleConfiguration, identity_digest
from chess_coach.contracts.epistemic import (
    EvalType,
    EvidenceTag,
    Perspective,
    Quantifier,
    Scope,
    Side,
    Source,
    Status,
)
from chess_coach.contracts.oracles import EvaluationScore, WDLDistribution
from chess_coach.state import (
    DEFAULT_RULE_CONFIGURATION,
    adjudicate_terminal,
    board_from_history,
    canonical_fide_key,
)


@dataclass(frozen=True)
class ExactAdjudication:
    """Typed exact/conditional adjudication plus sound game-theoretic utility interval [L, H]."""

    evaluation: EvaluationScore
    utility_bounds: tuple[float, float]
    notice: str | None = None


def _draw_score(
    eval_type: EvalType,
    perspective: Perspective,
    source: Source,
    conditions: tuple[str, ...] = (),
) -> EvaluationScore:
    return EvaluationScore(
        eval_type=eval_type,
        perspective=perspective,
        cp=None,
        mate_in_moves=None,
        mate_delivering=None,
        wdl=WDLDistribution(
            win_permille=0,
            draw_permille=1000,
            loss_permille=0,
            perspective=perspective,
            source=source,
        ),
        expected_score=0.5,
        tb_wdl=0 if source == Source.EXACT_TABLEBASE else None,
        tb_dtz=0 if source == Source.EXACT_TABLEBASE else None,
        tb_rounding_ambiguous=False,
        bound_type="EXACT",
        evidence_tag=EvidenceTag(
            source=source,
            scope=Scope.CURRENT_POSITION,
            status=Status.VERIFIED,
            quantifier=Quantifier.FOR_ALL,
            conditions=conditions,
        ),
    )


def _unknown_score(perspective: Perspective, reason: str) -> ExactAdjudication:
    return ExactAdjudication(
        evaluation=EvaluationScore(
            eval_type=EvalType.UNKNOWN,
            perspective=perspective,
            cp=None,
            mate_in_moves=None,
            mate_delivering=None,
            wdl=None,
            expected_score=None,
            tb_wdl=None,
            tb_dtz=None,
            tb_rounding_ambiguous=False,
            bound_type=None,
            evidence_tag=EvidenceTag(
                source=Source.UNAVAILABLE,
                scope=Scope.CURRENT_POSITION,
                status=Status.UNKNOWN,
                quantifier=Quantifier.EXISTS,
                conditions=(reason,),
            ),
        ),
        utility_bounds=(0.0, 1.0),
        notice=reason,
    )


def adjudicate_fide_terminal_score(
    history: PositionHistory,
    rule_config: RuleConfiguration = DEFAULT_RULE_CONFIGURATION,
    *,
    root_side: Side | None = None,
    perspective: Perspective = "DECISION_MAKER",
) -> ExactAdjudication | None:
    """Evaluate FIDE 2023 automatic terminals in strict precedence order."""
    term = adjudicate_terminal(history, rule_config)
    if term is None:
        return None
    ref_side: Side = (
        (root_side or history.current_position.turn)
        if perspective == "DECISION_MAKER" else perspective
    )
    if term.kind == "CHECKMATE":
        delivering = term.winner == ref_side
        bounds = (1.0, 1.0) if delivering else (0.0, 0.0)
        wdl = WDLDistribution(
            win_permille=1000 if delivering else 0,
            draw_permille=0,
            loss_permille=0 if delivering else 1000,
            perspective=perspective,
            source=Source.CHESS_RULES,
        )
        return ExactAdjudication(
            evaluation=EvaluationScore(
                eval_type=EvalType.TERMINAL_CHECKMATE,
                perspective=perspective,
                cp=None,
                mate_in_moves=0,
                mate_delivering=delivering,
                wdl=wdl,
                expected_score=1.0 if delivering else 0.0,
                tb_wdl=None,
                tb_dtz=None,
                tb_rounding_ambiguous=False,
                bound_type="EXACT",
                evidence_tag=EvidenceTag(
                    source=Source.CHESS_RULES,
                    scope=Scope.CURRENT_POSITION,
                    status=Status.VERIFIED,
                    quantifier=Quantifier.FOR_ALL,
                    conditions=("FIDE_ART_5_1_1_CHECKMATE_PRECEDENCE",),
                ),
            ),
            utility_bounds=bounds,
            notice=None,
        )
    if term.kind == "STALEMATE":
        return ExactAdjudication(
            evaluation=_draw_score(
                EvalType.TERMINAL_STALEMATE,
                perspective,
                Source.CHESS_RULES,
                conditions=("FIDE_ART_5_2_1_STALEMATE",),
            ),
            utility_bounds=(0.5, 0.5),
            notice=None,
        )
    return ExactAdjudication(
        evaluation=_draw_score(
            EvalType.TERMINAL_RULE_DRAW,
            perspective,
            Source.CHESS_RULES,
            conditions=(term.kind,),
        ),
        utility_bounds=(0.5, 0.5),
        notice=term.kind,
    )


def classify_syzygy_probe(
    raw_wdl: int,
    raw_dtz: int,
    *,
    halfmove_clock: int,
    has_castling_rights: bool,
    has_legal_en_passant: bool = False,
    occurrence_count: int = 1,
    history_complete: bool = True,
    halfmove_clock_trustworthy: bool = True,
    intended_repetition_claim: bool = False,
    reversible_repetition_risk: bool = False,
    side_to_move: Side,
    root_side: Side,
    perspective: Perspective = "DECISION_MAKER",
) -> ExactAdjudication:
    """Classify a Syzygy (wdl, dtz) probe with castling, DTZ rounding, and cursed/blessed guards.

    Rules (Section 7 Algorithm 2):
    - Castling rights present -> skip Syzygy (SYZYGY_CASTLING_EXCLUDED).
    - wdl == 0 -> EXACT_TABLEBASE_RESULT, [0.5, 0.5].
    - |wdl| == 2 with h + |dtz| <= 98 (and no EP/repetition ambiguity) -> EXACT_TABLEBASE_RESULT.
    - |wdl| == 2 with h + |dtz| in {99, 100, 101} -> CONDITIONAL_TABLEBASE_RESULT (tb_rounding_ambiguous=True).
    - |wdl| == 2 with h + |dtz| > 101 -> CONDITIONAL_TABLEBASE_RESULT (50-move draw interaction).
    - |wdl| == 1 (cursed win / blessed loss) -> CONDITIONAL_TABLEBASE_RESULT (never false exact win/loss).
    """
    if has_castling_rights:
        return _unknown_score(perspective, "SYZYGY_CASTLING_EXCLUDED")

    if type(raw_wdl) is not int or raw_wdl not in (-2, -1, 0, 1, 2):
        return _unknown_score(perspective, f"SYZYGY_INVALID_WDL:{raw_wdl}")
    if (type(raw_dtz) is not int or (raw_wdl == 0 and raw_dtz != 0)
            or (raw_wdl != 0 and raw_wdl * raw_dtz <= 0)):
        return _unknown_score(perspective, "SYZYGY_INCONSISTENT_DTZ")

    target_side: Side = root_side if perspective == "DECISION_MAKER" else perspective
    invert = side_to_move != target_side
    signed_wdl: Literal[-2, -1, 0, 1, 2] = (-raw_wdl) if invert else raw_wdl  # type: ignore[assignment]
    signed_dtz = -raw_dtz if invert else raw_dtz

    if signed_wdl == 0:
        return ExactAdjudication(
            evaluation=_draw_score(
                EvalType.EXACT_TABLEBASE_RESULT,
                perspective,
                Source.EXACT_TABLEBASE,
                conditions=("SYZYGY_EXACT_DRAW",),
            ),
            utility_bounds=(0.5, 0.5),
            notice=None,
        )

    # Cursed win (+1) or blessed loss (-1): 50-move rule interferes under FIDE rules
    if abs(signed_wdl) == 1:
        conds = ["SYZYGY_CURSED_WIN" if signed_wdl == 1 else "SYZYGY_BLESSED_LOSS"]
        if halfmove_clock > 0:
            conds.append(f"HALFMOVE_CLOCK={halfmove_clock}")
        return ExactAdjudication(
            evaluation=EvaluationScore(
                eval_type=EvalType.CONDITIONAL_TABLEBASE_RESULT,
                perspective=perspective,
                cp=None,
                mate_in_moves=None,
                mate_delivering=None,
                wdl=None,
                expected_score=None,
                tb_wdl=signed_wdl,
                tb_dtz=signed_dtz,
                tb_rounding_ambiguous=False,
                bound_type=None,
                evidence_tag=EvidenceTag(
                    source=Source.EXACT_TABLEBASE,
                    scope=Scope.CURRENT_POSITION,
                    status=Status.CONDITIONAL,
                    quantifier=Quantifier.EXISTS,
                    conditions=tuple(conds),
                ),
            ),
            utility_bounds=(0.0, 1.0),
            notice=conds[0],
        )

    # |wdl| == 2: apply h + |dtz| rounding guard and repetition/EP interaction checks
    ply_sum = halfmove_clock + abs(raw_dtz)
    if ply_sum in {99, 100, 101}:
        return ExactAdjudication(
            evaluation=EvaluationScore(
                eval_type=EvalType.CONDITIONAL_TABLEBASE_RESULT,
                perspective=perspective,
                cp=None,
                mate_in_moves=None,
                mate_delivering=None,
                wdl=None,
                expected_score=None,
                tb_wdl=signed_wdl,
                tb_dtz=signed_dtz,
                tb_rounding_ambiguous=True,
                bound_type=None,
                evidence_tag=EvidenceTag(
                    source=Source.EXACT_TABLEBASE,
                    scope=Scope.CURRENT_POSITION,
                    status=Status.CONDITIONAL,
                    quantifier=Quantifier.EXISTS,
                    conditions=("SYZYGY_DTZ_ROUNDING_AMBIGUOUS", f"H_PLUS_DTZ={ply_sum}"),
                ),
            ),
            utility_bounds=(0.0, 1.0),
            notice="SYZYGY_DTZ_ROUNDING_AMBIGUOUS",
        )

    if (ply_sum > 101 or has_legal_en_passant or occurrence_count >= 2
            or not history_complete or not halfmove_clock_trustworthy
            or intended_repetition_claim or reversible_repetition_risk):
        reasons: list[str] = []
        if ply_sum > 101:
            reasons.append("SYZYGY_FIFTY_MOVE_INTERACTION")
        if has_legal_en_passant:
            reasons.append("SYZYGY_EN_PASSANT_INTERACTION")
        if occurrence_count >= 2 or intended_repetition_claim or reversible_repetition_risk:
            reasons.append("SYZYGY_REPETITION_INTERACTION")
        if not history_complete:
            reasons.append("HISTORY_INCOMPLETE")
        if not halfmove_clock_trustworthy:
            reasons.append("HALFMOVE_CLOCK_UNTRUSTED")
        return ExactAdjudication(
            evaluation=EvaluationScore(
                eval_type=EvalType.CONDITIONAL_TABLEBASE_RESULT,
                perspective=perspective,
                cp=None,
                mate_in_moves=None,
                mate_delivering=None,
                wdl=None,
                expected_score=None,
                tb_wdl=signed_wdl,
                tb_dtz=signed_dtz,
                tb_rounding_ambiguous=False,
                bound_type=None,
                evidence_tag=EvidenceTag(
                    source=Source.EXACT_TABLEBASE,
                    scope=Scope.CURRENT_POSITION,
                    status=Status.CONDITIONAL,
                    quantifier=Quantifier.EXISTS,
                    conditions=tuple(reasons),
                ),
            ),
            utility_bounds=(0.0, 1.0),
            notice=reasons[0],
        )

    # Certified exact win (2) or loss (-2) with h + |dtz| <= 98
    is_win = signed_wdl == 2
    wdl = WDLDistribution(
        win_permille=1000 if is_win else 0,
        draw_permille=0,
        loss_permille=0 if is_win else 1000,
        perspective=perspective,
        source=Source.EXACT_TABLEBASE,
    )
    return ExactAdjudication(
        evaluation=EvaluationScore(
            eval_type=EvalType.EXACT_TABLEBASE_RESULT,
            perspective=perspective,
            cp=None,
            mate_in_moves=None,
            mate_delivering=None,
            wdl=wdl,
            expected_score=1.0 if is_win else 0.0,
            tb_wdl=signed_wdl,
            tb_dtz=signed_dtz,
            tb_rounding_ambiguous=False,
            bound_type="EXACT",
            evidence_tag=EvidenceTag(
                source=Source.EXACT_TABLEBASE,
                scope=Scope.CURRENT_POSITION,
                status=Status.VERIFIED,
                quantifier=Quantifier.FOR_ALL,
                conditions=(f"H_PLUS_DTZ={ply_sum}<=98",),
            ),
        ),
        utility_bounds=(1.0, 1.0) if is_win else (0.0, 0.0),
        notice=None,
    )


def verify_syzygy_directory(
    directory: Path,
    *,
    expected_digests: dict[str, str] | None = None,
) -> dict[str, str]:
    """Verify every .rtbw/.rtbz file in `directory` against expected SHA-256 digests."""
    if expected_digests is None:
        lock_data = json.loads(LOCK.read_bytes())
        expected_digests = {
            name.removeprefix("syzygy/"): digest
            for name, digest in lock_data.get("syzygy", {}).get("files", {}).items()
        }
    verified: dict[str, str] = {}
    if not directory.is_dir():
        raise FileNotFoundError(f"Syzygy directory does not exist: {directory}")
    for path in sorted(directory.rglob("*")):
        if not path.is_file() or path.suffix not in {".rtbw", ".rtbz"}:
            continue
        rel = path.relative_to(directory).as_posix()
        if rel not in expected_digests:
            raise ValueError(f"unlisted Syzygy tablebase file rejected: {rel}")
        verified[rel] = verify_file(path, expected_digests[rel])
    return verified


def local_tablebase(*, cache: SyzygyCache[tuple[int, int]] | None = None) -> SyzygyProber:
    from chess_coach.config import LOCAL

    files = json.loads(LOCK.read_bytes())["syzygy"]["files"]
    directory = LOCAL / "syzygy"
    if not directory.is_dir():
        return SyzygyProber()
    return SyzygyProber(directory, max_pieces=3, cache=cache, expected_digests={
        path.removeprefix("syzygy/"): digest for path, digest in files.items()
        if path.startswith("syzygy/")
    })


class SyzygyProber:
    """Checksum-verified Syzygy tablebase prober with FIDE terminal precedence."""

    def __init__(
        self,
        directory: Path | None = None,
        *,
        max_pieces: int = 5,
        expected_digests: dict[str, str] | None = None,
        tablebase: chess.syzygy.Tablebase | None = None,
        cache: SyzygyCache[tuple[int, int]] | None = None,
    ) -> None:
        if not 2 <= max_pieces <= 7:
            raise ValueError("Syzygy piece limit must be between two and seven")
        self.directory = directory
        self.max_pieces = max_pieces
        self._cache: SyzygyCache[tuple[int, int]] = cache if cache is not None else SyzygyCache()
        self.verified_digests: dict[str, str] = {}
        self._tb: chess.syzygy.Tablebase | None = tablebase
        if tablebase is None and directory is not None:
            self.verified_digests = verify_syzygy_directory(
                directory, expected_digests=expected_digests
            )
            if self.verified_digests:
                self._tb = chess.syzygy.open_tablebase(str(directory))
        self.manifest_digest = identity_digest(self.verified_digests)
        if self._tb is not None and self.verified_digests:
            # A paired highest-cardinality table establishes the mounted probe ceiling.
            paired_tables = self._tb.wdl.keys() & self._tb.dtz.keys()
            self.max_pieces = min(max_pieces, max((len(key) - 1 for key in paired_tables), default=2))

    @property
    def available(self) -> bool:
        return self._tb is not None

    def close(self) -> None:
        if self._tb is not None:
            self._tb.close()
            self._tb = None
        self._cache.clear()

    def adjudicate(
        self,
        history: PositionHistory,
        rule_config: RuleConfiguration = DEFAULT_RULE_CONFIGURATION,
        *,
        root_side: Side | None = None,
        perspective: Perspective = "DECISION_MAKER",
    ) -> ExactAdjudication:
        """Adjudicate exact FIDE terminal first, then probe verified Syzygy tables if eligible."""
        terminal = adjudicate_fide_terminal_score(
            history,
            rule_config,
            root_side=root_side,
            perspective=perspective,
        )
        if terminal is not None:
            return terminal

        board = board_from_history(history)
        if board.castling_rights:
            return _unknown_score(perspective, "SYZYGY_CASTLING_EXCLUDED")
        if self._tb is None:
            return _unknown_score(perspective, "SYZYGY_UNAVAILABLE")
        piece_count = chess.popcount(board.occupied)
        if piece_count > self.max_pieces:
            return _unknown_score(perspective, "SYZYGY_PIECE_COUNT_EXCEEDED")

        key = make_syzygy_cache_key(history, self.manifest_digest)
        # Cache the raw oracle answer only. Rule claims and repetition are adjudicated per history.
        probe = self._cache.get(key) if self.verified_digests else None
        if probe is None:
            try:
                raw_wdl = self._tb.get_wdl(board)
                raw_dtz = self._tb.get_dtz(board)
            except chess.syzygy.MissingTableError:
                return _unknown_score(perspective, "SYZYGY_INCOMPLETE_TABLES")
            if raw_wdl is None or raw_dtz is None:
                return _unknown_score(perspective, "SYZYGY_INCOMPLETE_TABLES")
            probe = (raw_wdl, raw_dtz)
            if self.verified_digests:
                self._cache.put(key, probe)

        repetition_risk = False
        if (rule_config.allow_threefold_claim or rule_config.enforce_fivefold_auto) and (
            max(history.canonical_key_counts.values(), default=0) >= 2
        ):
            walk = board.copy(stack=True)
            seen = {canonical_fide_key(walk)}
            for _ in range(history.ply_index - history.irreversible_reset_ply):
                walk.pop()
                position_key = canonical_fide_key(walk)
                if position_key in seen:
                    repetition_risk = True
                    break
                seen.add(position_key)

        eff_root: Side = (
            root_side
            if root_side is not None
            else (history.current_position.turn if perspective == "DECISION_MAKER" else perspective)
        )
        return classify_syzygy_probe(
            *probe,
            halfmove_clock=board.halfmove_clock,
            has_castling_rights=bool(board.castling_rights),
            has_legal_en_passant=board.has_legal_en_passant(),
            occurrence_count=history.current_occurrence_count,
            history_complete=rule_config.history_complete,
            halfmove_clock_trustworthy=rule_config.halfmove_clock_trustworthy,
            intended_repetition_claim=(
                rule_config.allow_threefold_claim and rule_config.history_complete
                and 2 <= max(history.canonical_key_counts.values(), default=0)
                and board.can_claim_threefold_repetition()
            ),
            reversible_repetition_risk=repetition_risk,
            side_to_move=history.current_position.turn,
            root_side=eff_root,
            perspective=perspective,
        )


__all__ = [
    "ExactAdjudication",
    "SyzygyProber",
    "adjudicate_fide_terminal_score",
    "classify_syzygy_probe",
    "verify_syzygy_directory",
]
