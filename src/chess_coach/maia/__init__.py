"""05. Direct PyTorch FP32 batched Maia-3 inference and post-hoc temperature calibration (REQ-008).

Verified upstream CSSLab/maia3 inspection (pinned commit 1e13597c42d4858b7cfd7cfdae01e297263364b2):
- maia3/dataset.py (tokenize_board, lines 16-30):
    (64, 12) float32 tensor indexed by chess.SQUARES (0..63); PIECE_MAP {P:1,N:2,B:3,R:4,Q:5,K:6}
    with White in channels 0..5 and Black in channels 6..11. Each frame with turn == chess.BLACK
    is mirrored via board.mirror() (flips ranks & swaps piece colors).
- maia3/dataset.py (get_historical_tokens, lines 44-66):
    Concatenates chronological deque of up to 8 tokenized frames -> (64, 12*k); left-pads short
    histories by repeating earliest frame history[0] to 8 frames (64, 96).
- maia3/utils.py (get_all_possible_moves, lines 23-46; mirror_move, lines 56-66):
    4,352 policy logits: indices 0..4095 are from_sq*64 + to_sq (rank-major a1..h8);
    indices 4096..4351 are 256 promotions ordered by source file (a-h), target file (a-h),
    and promotion piece (q, r, b, n) on rank 7 -> rank 8 in side-to-move White coordinates.
- maia3/models.py (MAIA3Model.interpolate_elo, lines 337-349; forward, lines 351-400):
    Clamps SelfElo and OppoElo to [0, 5000]. Forward returns (logits_move[B,4352],
    logits_value[B,3], logits_ponder[B]).
- maia3/uci.py (wdl_from_value_logits, lines 196-200; score_moves, lines 340-354):
    logits_value order is [loss, draw, win] from the side-to-move's perspective.
    When stepping to a child board, SelfElo and OppoElo swap roles.

Operational invariants:
- Direct PyTorch FP32 inference (model.eval(), torch.inference_mode(), weights_only=True,
  strict=True, NO AMP, NO .half(), NO maia3-uci subprocess).
- Masks illegal logits to -inf before log_softmax; zero mass on illegal moves & draw claims.
- Never invents missing player ratings (returns status="UNAVAILABLE" unless is_hypothetical_elo=True).
- Keeps value_head_wdl strictly tagged Source.HUMAN_POLICY_MODEL (never objective cp).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import chess
import torch
from maia3.model_registry import resolve_model_spec
from maia3.models import MAIA3Model
from maia3.utils import get_all_possible_moves, mirror_move

from chess_coach import config
from chess_coach.config import assets, verify_file
from chess_coach.contracts.chess_domain import PositionHistory, identity_digest
from chess_coach.contracts.epistemic import (
    EvidenceTag,
    Quantifier,
    Scope,
    Source,
    Status,
)
from chess_coach.contracts.oracles import HumanPolicy, ModelVariant, WDLDistribution
from chess_coach.state import board_from_history

ELO_MIN: int = 0
ELO_MAX: int = 5000
HISTORY_FRAMES: int = 8

PIECE_CHANNEL_OFFSET: dict[chess.PieceType, int] = {
    chess.PAWN: 0,
    chess.KNIGHT: 1,
    chess.BISHOP: 2,
    chess.ROOK: 3,
    chess.QUEEN: 4,
    chess.KING: 5,
}

ALL_MAIA3_MOVES: tuple[str, ...] = tuple(get_all_possible_moves())
MAIA3_MOVE_TO_IDX: dict[str, int] = {mv: idx for idx, mv in enumerate(ALL_MAIA3_MOVES)}
MAIA3_IDX_TO_MOVE: dict[int, str] = {idx: mv for idx, mv in enumerate(ALL_MAIA3_MOVES)}


@dataclass(frozen=True)
class Maia3Request:
    """Single position inference request for Maia-3."""

    history: PositionHistory
    self_elo: int | None
    oppo_elo: int | None
    is_hypothetical_elo: bool = False
    calibration_temperature: float | None = None
    sampling_temperature: float | None = None


def tokenize_board_frame(board: chess.Board) -> torch.Tensor:
    """Tokenize one chess.Board into (64, 12) FP32 matching maia3/dataset.py:tokenize_board."""
    tokens = torch.zeros((64, 12), dtype=torch.float32)
    oriented = board.mirror() if board.turn == chess.BLACK else board
    for sq in chess.SQUARES:
        piece = oriented.piece_at(sq)
        if piece is not None:
            channel = PIECE_CHANNEL_OFFSET[piece.piece_type] + (
                6 if piece.color == chess.BLACK else 0
            )
            tokens[sq, channel] = 1.0
    return tokens


def build_history_tensor(history: PositionHistory) -> tuple[torch.Tensor, int]:
    """Build the (64, 96) FP32 8-frame history tensor from PositionHistory.prior_8_fens.

    Matches maia3/dataset.py:get_historical_tokens: each frame is tokenized individually in
    its own side-to-move orientation, and histories shorter than 8 frames are left-padded
    by repeating the earliest frame.
    """
    fens = history.prior_8_fens[-HISTORY_FRAMES:]
    if not fens:
        fens = (history.current_position.fen_legal_ep,)
    frames = [tokenize_board_frame(chess.Board(fen)) for fen in fens]
    used = len(frames)
    stacked = torch.cat(frames, dim=1)  # (64, 12 * used)
    if used < HISTORY_FRAMES:
        pad = frames[0].repeat(1, HISTORY_FRAMES - used)
        stacked = torch.cat([pad, stacked], dim=1)
    return stacked, used


def legal_move_index_map(board: chess.Board) -> dict[str, int]:
    """Map real-board legal UCI moves to canonical White-perspective Maia-3 logit indices."""
    mapping: dict[str, int] = {}
    is_black = board.turn == chess.BLACK
    for move in sorted(board.legal_moves, key=lambda m: m.uci()):
        real_uci = move.uci()
        canonical_uci = mirror_move(real_uci) if is_black else real_uci
        idx = MAIA3_MOVE_TO_IDX.get(canonical_uci)
        if idx is not None:
            mapping[real_uci] = idx
    return mapping


def _probs_to_permille(probs: tuple[float, float, float]) -> tuple[int, int, int]:
    scaled = [max(0.0, float(p)) * 1000.0 for p in probs]
    ints = [int(v) for v in scaled]
    rem = 1000 - sum(ints)
    order = sorted(range(3), key=lambda idx: scaled[idx] - ints[idx], reverse=True)
    for idx in order[: max(0, rem)]:
        ints[idx] += 1
    return ints[0], ints[1], ints[2]


def _masked_log_softmax_distribution(
    raw_logits: torch.Tensor,
    legal_map: dict[str, int],
    *,
    temperature: float = 1.0,
) -> tuple[dict[str, float], dict[str, float]]:
    """Mask illegal logits to -inf, apply log_softmax in FP64/FP32, and return (probs, log_probs)."""
    if temperature <= 0.0:
        raise ValueError("temperature must be strictly positive")
    masked = torch.full_like(raw_logits, float("-inf"), dtype=torch.float64)
    indices = list(legal_map.values())
    idx_tensor = torch.tensor(indices, dtype=torch.long, device=raw_logits.device)
    masked[idx_tensor] = raw_logits[idx_tensor].to(torch.float64) / float(temperature)
    log_probs_t = torch.log_softmax(masked, dim=-1)
    probs_t = torch.exp(log_probs_t)

    probs: dict[str, float] = {}
    log_probs: dict[str, float] = {}
    for real_uci, idx in legal_map.items():
        probs[real_uci] = float(probs_t[idx].item())
        log_probs[real_uci] = float(log_probs_t[idx].item())

    total = sum(probs.values())
    if total > 0.0 and not math.isclose(total, 1.0, abs_tol=1e-9):
        probs = {k: v / total for k, v in probs.items()}
    return probs, log_probs


def resolve_verified_maia3_checkpoint(
    model_variant: ModelVariant = "maia3-5m",
    directory: Path | None = None,
) -> tuple[Path, str]:
    """Verify and return (checkpoint_path, sha256) against artifacts/lock.json."""
    filename = f"{model_variant}.pt"
    locked = assets()
    if filename not in locked:
        raise ValueError(f"model variant {model_variant!r} is not in artifacts/lock.json")
    base = config.LOCAL if directory is None else directory
    ckpt_path = base / filename
    if not ckpt_path.is_file():
        raise FileNotFoundError(f"Maia-3 checkpoint missing at {ckpt_path}")
    digest = verify_file(ckpt_path, locked[filename].sha256)
    return ckpt_path, digest


def fit_temperature_scaling(
    logits_batch: torch.Tensor,
    legal_masks: torch.Tensor,
    target_indices: torch.Tensor,
    *,
    t_min: float = 0.25,
    t_max: float = 4.0,
    steps: int = 80,
) -> float:
    """Post-hoc single-parameter temperature scaling minimizing NLL on held-out calibration splits (Section 6H)."""
    if logits_batch.ndim != 2 or legal_masks.shape != logits_batch.shape:
        raise ValueError("logits_batch and legal_masks must share 2-D shape (N, V)")
    if logits_batch.size(0) == 0:
        raise ValueError("calibration batch cannot be empty")

    masked_logits = logits_batch.to(torch.float64).masked_fill(~legal_masks.bool(), float("-inf"))
    targets = target_indices.to(torch.long)

    def nll_at(temp: float) -> float:
        lp = torch.log_softmax(masked_logits / temp, dim=-1)
        picked = lp[torch.arange(targets.size(0)), targets]
        return float(-picked.mean().item())

    # Coarse log-grid search + golden-section refinement for deterministic convergence
    grid = [
        t_min * ((t_max / t_min) ** (i / max(1, steps)))
        for i in range(steps + 1)
    ]
    best_idx = min(range(len(grid)), key=lambda i: nll_at(grid[i]))
    lo = grid[max(0, best_idx - 1)]
    hi = grid[min(len(grid) - 1, best_idx + 1)]
    phi = (math.sqrt(5.0) - 1.0) / 2.0
    for _ in range(32):
        c = hi - phi * (hi - lo)
        d = lo + phi * (hi - lo)
        if nll_at(c) < nll_at(d):
            hi = d
        else:
            lo = c
    return round((lo + hi) / 2.0, 6)


def make_unavailable_policy(
    history: PositionHistory,
    *,
    model_variant: ModelVariant,
    checkpoint_sha256: str,
    reason: str,
    self_elo: int = 0,
    oppo_elo: int = 0,
    is_hypothetical_elo: bool = False,
) -> HumanPolicy:
    """Construct a valid status='UNAVAILABLE' HumanPolicy with zero fabricated predictions."""
    return HumanPolicy(
        policy_id=identity_digest("maia3_unavailable", history.history_id, model_variant, reason),
        history_id=history.history_id,
        model_variant=model_variant,
        checkpoint_sha256=checkpoint_sha256,
        self_elo=self_elo,
        oppo_elo=oppo_elo,
        is_hypothetical_elo=is_hypothetical_elo,
        history_frames_used=min(len(history.prior_8_fens), HISTORY_FRAMES),
        raw_legal_probs={},
        raw_legal_log_probs={},
        calibrated_legal_probs=None,
        calibration_temperature=None,
        temperature_adjusted_probs=None,
        sampled_move_uci=None,
        value_head_wdl=None,
        status="UNAVAILABLE",
        evidence_tag=EvidenceTag(
            source=Source.UNAVAILABLE,
            scope=Scope.CURRENT_POSITION,
            status=Status.UNKNOWN,
            quantifier=Quantifier.EXISTS,
            conditions=(reason,),
        ),
    )


class Maia3Engine:
    """Direct PyTorch FP32 batched Maia-3 inference engine (no maia3-uci subprocess)."""

    def __init__(
        self,
        model_variant: ModelVariant = "maia3-5m",
        *,
        artifact_dir: Path | None = None,
        device: str = "cpu",
        calibration_temperature: float | None = None,
        allow_unavailable: bool = False,
    ) -> None:
        self.model_variant: ModelVariant = model_variant
        self.device = torch.device(device)
        self.default_calibration_temperature = calibration_temperature
        self.checkpoint_sha256: str = "0" * 64
        self._model: MAIA3Model | None = None
        self._unavailable_reason: str | None = None

        try:
            ckpt_path, digest = resolve_verified_maia3_checkpoint(model_variant, artifact_dir)
            self.checkpoint_sha256 = digest
            spec = resolve_model_spec(model_variant)
            cfg = SimpleNamespace(**spec.config)
            model = MAIA3Model(cfg).to(device=self.device, dtype=torch.float32)
            ckpt = torch.load(ckpt_path, map_location=self.device, weights_only=True)
            state_dict = (
                ckpt["model_state_dict"]
                if isinstance(ckpt, dict) and "model_state_dict" in ckpt
                else ckpt
            )
            renamed = {k.replace("smolgen", "gab"): v for k, v in state_dict.items()}
            model.load_state_dict(renamed, strict=True)
            model.eval()
            self._model = model
        except Exception as exc:
            if not allow_unavailable:
                raise
            self._unavailable_reason = f"MAIA3_UNAVAILABLE:{type(exc).__name__}"

    @property
    def available(self) -> bool:
        return self._model is not None

    def predict_batch(self, requests: Sequence[Maia3Request]) -> list[HumanPolicy]:
        """Run a single batched FP32 torch.inference_mode() forward pass over valid requests."""
        results: list[HumanPolicy | None] = [None] * len(requests)
        active_indices: list[int] = []
        active_tokens: list[torch.Tensor] = []
        active_frames_used: list[int] = []
        active_legal_maps: list[dict[str, int]] = []
        active_self_elos: list[int] = []
        active_oppo_elos: list[int] = []

        for idx, req in enumerate(requests):
            if self._model is None:
                results[idx] = make_unavailable_policy(
                    req.history,
                    model_variant=self.model_variant,
                    checkpoint_sha256=self.checkpoint_sha256,
                    reason=self._unavailable_reason or "MAIA3_UNAVAILABLE",
                    self_elo=req.self_elo or 0,
                    oppo_elo=req.oppo_elo or 0,
                    is_hypothetical_elo=req.is_hypothetical_elo,
                )
                continue
            if req.self_elo is None or req.oppo_elo is None:
                results[idx] = make_unavailable_policy(
                    req.history,
                    model_variant=self.model_variant,
                    checkpoint_sha256=self.checkpoint_sha256,
                    reason="MISSING_PLAYER_RATINGS",
                    is_hypothetical_elo=req.is_hypothetical_elo,
                )
                continue
            board = board_from_history(req.history)
            legal_map = legal_move_index_map(board)
            if not legal_map:
                results[idx] = make_unavailable_policy(
                    req.history,
                    model_variant=self.model_variant,
                    checkpoint_sha256=self.checkpoint_sha256,
                    reason="NO_LEGAL_BOARD_MOVES",
                    self_elo=req.self_elo,
                    oppo_elo=req.oppo_elo,
                    is_hypothetical_elo=req.is_hypothetical_elo,
                )
                continue

            tokens_96, frames_used = build_history_tensor(req.history)
            active_indices.append(idx)
            active_tokens.append(tokens_96)
            active_frames_used.append(frames_used)
            active_legal_maps.append(legal_map)
            active_self_elos.append(req.self_elo)
            active_oppo_elos.append(req.oppo_elo)

        if active_indices and self._model is not None:
            batch_tokens = torch.stack(active_tokens, dim=0).to(
                device=self.device, dtype=torch.float32
            )
            batch_self = torch.tensor(active_self_elos, dtype=torch.long, device=self.device)
            batch_oppo = torch.tensor(active_oppo_elos, dtype=torch.long, device=self.device)
            with torch.inference_mode():
                logits_move, logits_value, _ = self._model(batch_tokens, batch_self, batch_oppo)

            for batch_pos, req_idx in enumerate(active_indices):
                req = requests[req_idx]
                assert req.self_elo is not None and req.oppo_elo is not None
                legal_map = active_legal_maps[batch_pos]
                move_logits = logits_move[batch_pos].to(torch.float32)
                raw_probs, raw_log_probs = _masked_log_softmax_distribution(
                    move_logits, legal_map, temperature=1.0
                )

                cal_temp = (
                    req.calibration_temperature
                    if req.calibration_temperature is not None
                    else self.default_calibration_temperature
                )
                cal_probs: dict[str, float] | None = None
                if cal_temp is not None:
                    cal_probs, _ = _masked_log_softmax_distribution(
                        move_logits, legal_map, temperature=cal_temp
                    )

                temp_probs: dict[str, float] | None = None
                if req.sampling_temperature is not None:
                    temp_probs, _ = _masked_log_softmax_distribution(
                        move_logits, legal_map, temperature=req.sampling_temperature
                    )

                # Value head: upstream order is [loss, draw, win] for side to move
                val_softmax = torch.softmax(logits_value[batch_pos].to(torch.float32), dim=-1)
                loss_p, draw_p, win_p = (
                    float(val_softmax[0].item()),
                    float(val_softmax[1].item()),
                    float(val_softmax[2].item()),
                )
                w_pm, d_pm, l_pm = _probs_to_permille((win_p, draw_p, loss_p))
                value_wdl = WDLDistribution(
                    win_permille=w_pm,
                    draw_permille=d_pm,
                    loss_permille=l_pm,
                    perspective=req.history.current_position.turn,
                    source=Source.HUMAN_POLICY_MODEL,
                )

                conditions: list[str] = []
                if not (ELO_MIN <= req.self_elo <= ELO_MAX) or not (
                    ELO_MIN <= req.oppo_elo <= ELO_MAX
                ):
                    conditions.append("ELO_CLAMPED_TO_MODEL_RANGE")
                if req.is_hypothetical_elo:
                    conditions.append("HYPOTHETICAL_ELO_PROFILE")

                policy_id = identity_digest(
                    "maia3",
                    req.history.history_id,
                    self.model_variant,
                    self.checkpoint_sha256,
                    req.self_elo,
                    req.oppo_elo,
                    cal_temp,
                )
                results[req_idx] = HumanPolicy(
                    policy_id=policy_id,
                    history_id=req.history.history_id,
                    model_variant=self.model_variant,
                    checkpoint_sha256=self.checkpoint_sha256,
                    self_elo=req.self_elo,
                    oppo_elo=req.oppo_elo,
                    is_hypothetical_elo=req.is_hypothetical_elo,
                    history_frames_used=active_frames_used[batch_pos],
                    raw_legal_probs=raw_probs,
                    raw_legal_log_probs=raw_log_probs,
                    calibrated_legal_probs=cal_probs,
                    calibration_temperature=cal_temp,
                    temperature_adjusted_probs=temp_probs,
                    sampled_move_uci=None,
                    value_head_wdl=value_wdl,
                    status="AVAILABLE",
                    evidence_tag=EvidenceTag(
                        source=Source.HUMAN_POLICY_MODEL,
                        scope=Scope.CURRENT_POSITION,
                        status=Status.MODEL_PREDICTED,
                        quantifier=Quantifier.POLICY_EXPECTATION,
                        conditions=tuple(conditions),
                    ),
                )

        return [r for r in results if r is not None]

    def predict(
        self,
        history: PositionHistory,
        *,
        self_elo: int | None,
        oppo_elo: int | None,
        is_hypothetical_elo: bool = False,
        calibration_temperature: float | None = None,
        sampling_temperature: float | None = None,
    ) -> HumanPolicy:
        """Convenience single-position prediction delegating to predict_batch."""
        return self.predict_batch(
            [
                Maia3Request(
                    history=history,
                    self_elo=self_elo,
                    oppo_elo=oppo_elo,
                    is_hypothetical_elo=is_hypothetical_elo,
                    calibration_temperature=calibration_temperature,
                    sampling_temperature=sampling_temperature,
                )
            ]
        )[0]


__all__ = [
    "ALL_MAIA3_MOVES",
    "ELO_MAX",
    "ELO_MIN",
    "HISTORY_FRAMES",
    "MAIA3_IDX_TO_MOVE",
    "MAIA3_MOVE_TO_IDX",
    "Maia3Engine",
    "Maia3Request",
    "build_history_tensor",
    "fit_temperature_scaling",
    "legal_move_index_map",
    "make_unavailable_policy",
    "resolve_verified_maia3_checkpoint",
    "tokenize_board_frame",
]
