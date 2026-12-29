"""Hosted Maia policy v1. Only the optional local CSSLab model runs here."""

from __future__ import annotations

import hashlib
import json
import math
import os
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import chess

from backend.app.paths import BACKEND_DIR, IN_CHECKOUT

HISTORY_FRAMES = 8
POLICY_SIZE = 4352


def _asset_root() -> Path:
    configured = os.getenv("MAIA_ASSET_ROOT")
    if configured is not None:
        root = Path(configured)
        if not root.is_absolute():
            raise ValueError("MAIA_ASSET_ROOT must be absolute")
        return root
    if IN_CHECKOUT:
        return BACKEND_DIR.parent / "artifacts"
    raise FileNotFoundError("Set MAIA_ASSET_ROOT for installed Maia inference")


def _load_checkpoint(model_name: str, directory: Path | None) -> tuple[Any, str]:
    """Pin the model identity and verify the same open file that PyTorch consumes."""
    if model_name not in ("maia3-5m", "maia3-23m", "maia3-79m"):
        raise ValueError("Unsupported Maia model")
    filename = f"{model_name}.pt"
    root = _asset_root()
    if directory is None:
        directory = root / "local"
    lock = json.loads((root / "lock.json").read_text(encoding="utf-8"))
    asset = lock["assets"][filename]
    if asset["kind"] != "maia3":
        raise ValueError("Unexpected asset type")
    with (directory / filename).open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != asset["sha256"]:
            raise ValueError("Maia checkpoint integrity failure")
        stream.seek(0)
        import torch

        checkpoint = torch.load(stream, map_location="cpu", weights_only=True)
    state = checkpoint.get("model_state_dict", checkpoint)
    renamed = {key.replace("smolgen", "gab"): value for key, value in state.items()}
    if not renamed or len(renamed) != len(state):
        raise ValueError("Invalid Maia checkpoint structure")
    return renamed, digest


def _validated_logits(outputs: Any) -> Any:
    import torch

    if not isinstance(outputs, tuple) or len(outputs) != 3:
        raise ValueError("Invalid Maia output heads")
    for tensor, shape in zip(outputs, ((1, POLICY_SIZE), (1, 3), (1,)), strict=True):
        if (not isinstance(tensor, torch.Tensor) or tensor.shape != shape
                or tensor.dtype != torch.float32 or tensor.device.type != "cpu"
                or not torch.isfinite(tensor).all().item()):
            raise ValueError("Invalid Maia output tensor")
    return outputs[0][0]


def validate_distribution(board: chess.Board, probabilities: dict[str, float]) -> None:
    if not probabilities or probabilities.keys() != {move.uci() for move in board.legal_moves}:
        raise ValueError("Maia legal move coverage mismatch")
    if any(not math.isfinite(p) or not 0 <= p <= 1 for p in probabilities.values()):
        raise ValueError("Invalid Maia probability")
    if not math.isclose(math.fsum(probabilities.values()), 1.0, abs_tol=1e-6):
        raise ValueError("Unnormalized Maia policy")


class HostedMaiaPolicyV1:
    """CPU FP32, batch size one, eight chronological frames and full legal policy."""

    def __init__(self, model_name: str, directory: Path | None = None) -> None:
        self.model_name = model_name
        self.directory = directory
        self._model: Any = None
        self.checkpoint_sha256: str | None = None

    def _load(self) -> None:
        state, digest = _load_checkpoint(self.model_name, self.directory)
        import torch
        from maia3.model_registry import resolve_model_spec
        from maia3.models import MAIA3Model
        from maia3.utils import get_all_possible_moves

        spec = resolve_model_spec(self.model_name)
        self._cfg = SimpleNamespace(**spec.config)
        if (spec.checkpoint_filename != f"{self.model_name}.pt"
                or self._cfg.history != HISTORY_FRAMES or self._cfg.include_time_info):
            raise ValueError("Unsupported Maia configuration")
        self._indices = {move: i for i, move in enumerate(get_all_possible_moves())}
        if len(self._indices) != POLICY_SIZE:
            raise ValueError("Invalid Maia vocabulary")
        model = MAIA3Model(self._cfg).to(device="cpu", dtype=torch.float32)
        model.load_state_dict(state, strict=True)
        model.eval()
        self.checkpoint_sha256 = digest
        self._model = model

    def predict(self, board: chess.Board, self_elo: int, oppo_elo: int) -> dict[str, float]:
        if self._model is None:
            self._load()
        import torch
        from maia3.dataset import get_historical_tokens, tokenize_board
        from maia3.utils import mirror_move

        recent = board.copy(stack=HISTORY_FRAMES - 1)
        replay = recent.root()
        if not replay.is_valid():
            raise ValueError("Invalid Maia history")
        with torch.inference_mode():
            frames = deque([tokenize_board(replay)], maxlen=HISTORY_FRAMES)
            for move in recent.move_stack:
                if move not in replay.legal_moves:
                    raise ValueError("Illegal Maia history")
                replay.push(move)
                frames.append(tokenize_board(replay))
            if replay.fen(en_passant="fen") != recent.fen(en_passant="fen"):
                raise ValueError("Maia history mismatch")
            tokens = get_historical_tokens(frames, self._cfg, 0, 0, 0, 0).unsqueeze(0)
            logits = _validated_logits(self._model(
                tokens, torch.tensor([self_elo], dtype=torch.long),
                torch.tensor([oppo_elo], dtype=torch.long),
            ))
            moves = [move.uci() for move in recent.legal_moves]
            indices = [
                self._indices[uci if recent.turn == chess.WHITE else mirror_move(uci)]
                for uci in moves
            ]
            if not indices or len(set(indices)) != len(moves):
                raise ValueError("Invalid Maia legal move mapping")
            probabilities = torch.softmax(logits[indices], dim=0).tolist()
        result = dict(zip(moves, probabilities, strict=True))
        validate_distribution(recent, result)
        return result
