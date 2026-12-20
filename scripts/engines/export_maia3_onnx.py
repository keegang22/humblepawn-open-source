#!/usr/bin/env python3
"""Export real CSSLab/maia3 PyTorch checkpoints to ONNX (opset 17) and verify parity.

Pinned dependency requirements (verified against maia3==0.1.0):
  - maia3==0.1.0 (https://github.com/CSSLab/maia3, AGPL-3.0)
  - torch>=2.2 (tested with 2.16.0)
  - python-chess
  - numpy
  - huggingface-hub>=0.23
  - onnx>=1.16
  - onnxruntime>=1.18
  - Optional for --quantize fp16: onnxconverter-common
  - Optional for --quantize int8: onnxruntime (dynamic quantization built in)

This script is part of the Corresponding Source for exported Maia-3 .onnx artifacts
under AGPL-3.0 Section 1 / Section 13.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import inspect
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import chess
import numpy as np

# Fixed evaluation positions spanning opening, middlegame, Black-to-move, and promotion tactics.
FIXED_TEST_POSITIONS: tuple[tuple[str, str, int, int], ...] = (
    ("startpos", chess.STARTING_FEN, 1500, 1500),
    (
        "sicilian_najdorf",
        "rnbqkb1r/1p2pppp/p2p1n2/8/3NP3/2N5/PPP2PPP/R1BQKB1R w KQkq - 0 6",
        1900,
        1900,
    ),
    (
        "ruy_lopez_black_turn",
        "r1bqkbnr/1ppp1ppp/p1n5/1B2p3/4P3/5N2/PPPP1PPP/RNBQK2R b KQkq - 1 3",
        1200,
        1200,
    ),
    (
        "middlegame_tactic_black",
        "r2q1rk1/pp2bppp/2n1bn2/2pp4/3P4/2NBPN2/PPQ2PPP/R1B2RK1 b - - 4 10",
        1600,
        1500,
    ),
    (
        "promotion_endgame",
        "4k3/2P5/8/8/8/8/6p1/4K3 w - - 0 1",
        1800,
        1800,
    ),
)

DEFAULT_MODELS = ("maia3-5m", "maia3-23m")
MODEL_79M = "maia3-79m"


def compute_sha256(file_path: Path) -> str:
    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _masked_softmax_probs(logits_1d: np.ndarray, legal_mask: np.ndarray) -> np.ndarray:
    masked = np.where(legal_mask, logits_1d.astype(np.float64), -np.inf)
    max_val = np.max(masked)
    exp = np.where(legal_mask, np.exp(masked - max_val), 0.0)
    total = np.sum(exp)
    if total <= 0.0:
        raise RuntimeError("No legal move received positive probability mass.")
    return exp / total


def _build_model_and_inputs(model_name: str, *, local_files_only: bool, trust_checkpoint: bool):
    import torch
    from maia3.model_registry import apply_model_config, resolve_checkpoint_path, resolve_model_spec
    from maia3.models import MAIA3Model

    spec = resolve_model_spec(model_name)
    cfg = SimpleNamespace(
        device="cpu",
        history=8,
        use_padding=True,
        include_time_info=False,
        dim_emb=128,
        dim_vit=256,
        num_blocks=8,
        num_heads=8,
        mlp_ratio=2.0,
        dropout=0.0,
        head_hid_dim=256,
        use_gab=True,
        gab_gen_size=64,
        gab_per_square_dim=0,
        gab_intermediate_dim=64,
        use_rms_norm=True,
        omit_qkv_biases=True,
        activation="gelu",
        use_relative_bias=False,
        use_absolute_pe=False,
        trust_checkpoint=trust_checkpoint,
    )
    apply_model_config(cfg, spec)

    ckpt_path = resolve_checkpoint_path(spec, local_files_only=local_files_only)
    model = MAIA3Model(cfg).to("cpu")
    ckpt = torch.load(ckpt_path, map_location="cpu", weights_only=not trust_checkpoint)
    state_dict = (
        ckpt["model_state_dict"]
        if isinstance(ckpt, dict) and "model_state_dict" in ckpt
        else ckpt
    )
    # Match maia3/uci.py rename compatibility for checkpoints trained with "smolgen" naming.
    renamed = {k.replace("smolgen", "gab"): v for k, v in state_dict.items()}
    missing, unexpected = model.load_state_dict(renamed, strict=False)
    if missing or unexpected:
        raise RuntimeError(
            f"State dict mismatch for {spec.name}: missing={missing[:5]}, unexpected={unexpected[:5]}"
        )
    model.eval()
    return spec, cfg, model, Path(ckpt_path)


def _export_single_onnx(
    model: Any,
    cfg: Any,
    output_path: Path,
    *,
    opset_version: int,
) -> None:
    import torch
    import torch.nn as nn

    # Replace nn.RMSNorm with primitive ops for ONNX opset 17 export compatibility.
    class _ExportableRMSNorm(nn.Module):
        def __init__(self, norm: nn.Module) -> None:
            super().__init__()
            self.normalized_shape = tuple(norm.normalized_shape)
            self.eps = norm.eps
            self.weight = (
                nn.Parameter(norm.weight.detach().clone())
                if getattr(norm, "weight", None) is not None
                else None
            )

        def forward(self, x: torch.Tensor) -> torch.Tensor:
            dims = tuple(range(-len(self.normalized_shape), 0))
            eps = self.eps if self.eps is not None else torch.finfo(x.dtype).eps
            variance = x.pow(2).mean(dim=dims, keepdim=True)
            normed = x * torch.rsqrt(variance + eps)
            return normed * self.weight if self.weight is not None else normed

    def _replace_rms_norm(module: nn.Module) -> None:
        rms_cls = getattr(nn, "RMSNorm", None)
        if rms_cls is None:
            return
        for name, child in list(module.named_children()):
            if isinstance(child, rms_cls):
                setattr(module, name, _ExportableRMSNorm(child))
            else:
                _replace_rms_norm(child)

    export_model = copy.deepcopy(model).eval()
    _replace_rms_norm(export_model)

    # 12 piece planes per history ply plus 4 clock channels or 1 turn/pad plane.
    input_channels = 12 * cfg.history + (4 if cfg.include_time_info else 1)
    dummy_tokens = torch.zeros((1, 64, input_channels), dtype=torch.float32)
    dummy_self_elo = torch.tensor([1500], dtype=torch.long)
    dummy_oppo_elo = torch.tensor([1500], dtype=torch.long)

    export_kwargs: dict[str, Any] = {
        "input_names": ["tokens", "self_elos", "oppo_elos"],
        "output_names": ["logits_move", "logits_value", "logits_ponder"],
        "dynamic_axes": {
            "tokens": {0: "batch"},
            "self_elos": {0: "batch"},
            "oppo_elos": {0: "batch"},
            "logits_move": {0: "batch"},
            "logits_value": {0: "batch"},
            "logits_ponder": {0: "batch"},
        },
        "opset_version": opset_version,
        "do_constant_folding": True,
    }
    sig = inspect.signature(torch.onnx.export)
    if "dynamo" in sig.parameters:
        # Use legacy TorchScript ONNX exporter when PyTorch defaults to dynamo.
        export_kwargs["dynamo"] = False

    torch.onnx.export(
        export_model,
        (dummy_tokens, dummy_self_elo, dummy_oppo_elo),
        str(output_path),
        **export_kwargs,
    )


def _apply_quantization(source_fp32: Path, target_path: Path, mode: str) -> None:
    if mode == "fp16":
        try:
            import onnx
            from onnxconverter_common import float16
        except ImportError as exc:
            raise RuntimeError(
                "FP16 export requires 'onnxconverter-common'. Install it with: pip install onnxconverter-common"
            ) from exc
        model = onnx.load(str(source_fp32))
        # Keep fp32 I/O tensors so JS callers pass standard Float32Array buffers.
        model_fp16 = float16.convert_float_to_float16(model, keep_io_types=True)
        onnx.save(model_fp16, str(target_path))
        return

    if mode == "int8":
        try:
            from onnxruntime.quantization import QuantType, quantize_dynamic
        except ImportError as exc:
            raise RuntimeError(
                "INT8 quantization requires 'onnxruntime'. Install it with: pip install onnxruntime"
            ) from exc
        quantize_dynamic(
            model_input=str(source_fp32),
            model_output=str(target_path),
            weight_type=QuantType.QUInt8,
        )
        return

    raise ValueError(f"Unsupported quantization mode: {mode}")


def _run_ort_logits_for_cases(
    onnx_path: Path,
    input_channels: int,
    cases: list[tuple[str, np.ndarray, int, int]],
) -> tuple[str, list[np.ndarray]]:
    """Run ONNX inference using Python onnxruntime, falling back to onnxruntime-web in Node."""
    try:
        import onnxruntime as ort

        session = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
        outputs: list[np.ndarray] = []
        for _label, tokens_np, self_elo, oppo_elo in cases:
            ort_out = session.run(
                None,
                {
                    "tokens": tokens_np.astype(np.float32),
                    "self_elos": np.array([self_elo], dtype=np.int64),
                    "oppo_elos": np.array([oppo_elo], dtype=np.int64),
                },
            )
            outputs.append(ort_out[0][0].astype(np.float32))
        return "onnxruntime", outputs
    except ModuleNotFoundError:
        pass

    node_bin = shutil.which("node")
    script_dir = Path(__file__).resolve().parent
    helper_mjs = script_dir / "verify_onnx_node.mjs"
    ort_node_mjs = (
        script_dir.parents[1]
        / "frontend"
        / "node_modules"
        / "onnxruntime-web"
        / "dist"
        / "ort.node.min.mjs"
    )
    if not node_bin or not helper_mjs.is_file() or not ort_node_mjs.is_file():
        raise RuntimeError(
            "Neither Python 'onnxruntime' nor Node + frontend/node_modules/onnxruntime-web/dist/ort.node.min.mjs is available."
        )

    with tempfile.TemporaryDirectory(prefix="maia3-parity-") as tmp_dir_raw:
        tmp_dir = Path(tmp_dir_raw)
        req_cases: list[dict[str, Any]] = []
        out_paths: list[Path] = []
        for idx, (label, tokens_np, self_elo, oppo_elo) in enumerate(cases):
            tok_path = tmp_dir / f"tokens_{idx}.f32"
            out_path = tmp_dir / f"logits_{idx}.f32"
            tokens_np.astype(np.float32).tofile(tok_path)
            req_cases.append(
                {
                    "label": label,
                    "tokensFile": str(tok_path),
                    "selfElo": int(self_elo),
                    "oppoElo": int(oppo_elo),
                    "outLogitsFile": str(out_path),
                }
            )
            out_paths.append(out_path)

        req_path = tmp_dir / "request.json"
        req_path.write_text(
            json.dumps(
                {
                    "modelPath": str(onnx_path.resolve()),
                    "channels": int(input_channels),
                    "cases": req_cases,
                }
            ),
            encoding="utf-8",
        )
        proc = subprocess.run(
            [node_bin, str(helper_mjs), str(req_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"Node onnxruntime-web parity runner failed (exit {proc.returncode}): "
                f"{(proc.stderr or proc.stdout).strip()}"
            )
        outputs = [np.fromfile(p, dtype=np.float32) for p in out_paths]
        return "onnxruntime-web-node", outputs


def _verify_onnx_parity(
    pt_model: Any,
    cfg: Any,
    onnx_path: Path,
    *,
    max_allowed_prob_error: float,
) -> dict[str, Any]:
    import torch
    from maia3.dataset import get_historical_tokens, get_legal_moves_mask, tokenize_board
    from maia3.utils import get_all_possible_moves, mirror_move

    all_moves = get_all_possible_moves()
    all_moves_dict = {m: i for i, m in enumerate(all_moves)}
    idx_to_move = {i: m for m, i in all_moves_dict.items()}

    prepared: list[tuple[str, chess.Board, np.ndarray, np.ndarray, int, int]] = []
    input_channels = 0
    for label, fen, self_elo, oppo_elo in FIXED_TEST_POSITIONS:
        board = chess.Board(fen)
        history = [tokenize_board(board)]
        tokens = get_historical_tokens(
            history, cfg, base=0.0, inc=0.0, clk_left_before=0.0, clk_ponder=0.0
        ).unsqueeze(0)
        input_channels = int(tokens.shape[-1])
        self_t = torch.tensor([self_elo], dtype=torch.long)
        oppo_t = torch.tensor([oppo_elo], dtype=torch.long)

        with torch.no_grad():
            pt_move, _pt_val, _pt_ponder = pt_model(tokens, self_t, oppo_t)
        pt_logits = pt_move[0].float().numpy()
        prepared.append((label, board, tokens.numpy(), pt_logits, self_elo, oppo_elo))

    verifier_name, ort_logits_list = _run_ort_logits_for_cases(
        onnx_path,
        input_channels,
        [(label, tok, self_e, oppo_e) for label, _b, tok, _pt, self_e, oppo_e in prepared],
    )

    max_prob_error = 0.0
    top1_matches = 0
    top5_matches = 0
    details: list[dict[str, Any]] = []

    for (label, board, _tok, pt_logits, _self_e, _oppo_e), ort_logits in zip(
        prepared, ort_logits_list
    ):
        legal_mask = get_legal_moves_mask(board, all_moves_dict).numpy().astype(bool)
        pt_probs = _masked_softmax_probs(pt_logits, legal_mask)
        ort_probs = _masked_softmax_probs(ort_logits, legal_mask)

        pos_max_err = float(np.max(np.abs(pt_probs - ort_probs)))
        max_prob_error = max(max_prob_error, pos_max_err)

        k = min(5, int(np.sum(legal_mask)))
        pt_top = [int(i) for i in np.argsort(-pt_probs)[:k]]
        ort_top = [int(i) for i in np.argsort(-ort_probs)[:k]]
        top1_ok = pt_top[0] == ort_top[0]
        top5_ok = pt_top == ort_top
        if top1_ok:
            top1_matches += 1
        if top5_ok:
            top5_matches += 1

        def _decode(idx: int) -> str:
            uci = idx_to_move[idx]
            return mirror_move(uci) if board.turn == chess.BLACK else uci

        details.append(
            {
                "position": label,
                "top1_match": top1_ok,
                "top5_match": top5_ok,
                "pt_top1": _decode(pt_top[0]),
                "ort_top1": _decode(ort_top[0]),
                "max_prob_error": pos_max_err,
            }
        )

    total = len(FIXED_TEST_POSITIONS)
    passed = (
        top1_matches == total
        and top5_matches == total
        and max_prob_error < max_allowed_prob_error
    )
    if not passed:
        raise RuntimeError(
            f"ONNX parity verification FAILED for {onnx_path.name}: "
            f"top1={top1_matches}/{total}, top5={top5_matches}/{total}, "
            f"max_prob_error={max_prob_error:.3e} (limit < {max_allowed_prob_error:.1e})"
        )

    return {
        "verifier": verifier_name,
        "positions_tested": total,
        "top1_matches": top1_matches,
        "top5_matches": top5_matches,
        "max_prob_error": max_prob_error,
        "max_allowed_prob_error": max_allowed_prob_error,
        "details": details,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Export real CSSLab/maia3 checkpoints to ONNX opset 17 with parity verification."
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("dist-engines/maia3"),
        help="Directory where verified .onnx files and export_metadata.json will be written.",
    )
    parser.add_argument(
        "--include-79m",
        action="store_true",
        help="Also export maia3-79m (~316 MB raw fp32; desktop-only warning tier).",
    )
    parser.add_argument(
        "--quantize",
        choices=("none", "fp16", "int8"),
        default="none",
        help="Optional post-export quantization mode.",
    )
    parser.add_argument(
        "--opset",
        type=int,
        default=17,
        help="ONNX opset version (default: 17).",
    )
    parser.add_argument(
        "--local-files-only",
        action="store_true",
        help="Use only checkpoints already cached locally in Hugging Face hub.",
    )
    parser.add_argument(
        "--trust-checkpoint",
        action="store_true",
        help="Allow non-weights_only torch.load for legacy checkpoints.",
    )
    parser.add_argument(
        "--max-prob-error",
        type=float,
        default=None,
        help="Max legal-move probability error allowed (defaults: 1e-4 for fp32, 5e-3 for fp16, 5e-2 for int8).",
    )
    args = parser.parse_args(argv)

    try:
        import onnx  # noqa: F401
    except ImportError as exc:
        raise SystemExit(
            f"Missing required export dependency ({exc}). Run:\n"
            "  .\\backend\\.venv\\Scripts\\python.exe -m pip install onnx"
        ) from exc

    has_py_ort = False
    try:
        import onnxruntime  # noqa: F401

        has_py_ort = True
    except ModuleNotFoundError:
        ort_node_mjs = (
            Path(__file__).resolve().parents[2]
            / "frontend"
            / "node_modules"
            / "onnxruntime-web"
            / "dist"
            / "ort.node.min.mjs"
        )
        if not (shutil.which("node") and ort_node_mjs.is_file()):
            raise SystemExit(
                "Missing ONNX Runtime verifier: install 'onnxruntime' in the venv "
                "or ensure Node and frontend/node_modules/onnxruntime-web are installed."
            )
    if not has_py_ort:
        print("[verify] Using onnxruntime-web (WASM in Node) fallback for parity check.")

    args.out_dir.mkdir(parents=True, exist_ok=True)
    targets = list(DEFAULT_MODELS)
    if args.include_79m:
        targets.append(MODEL_79M)

    default_err_limit = {"none": 1e-4, "fp16": 5e-3, "int8": 5e-2}[args.quantize]
    max_err_limit = default_err_limit if args.max_prob_error is None else args.max_prob_error

    metadata: dict[str, Any] = {
        "opset": args.opset,
        "quantize": args.quantize,
        "models": {},
    }

    for model_name in targets:
        print(f"[export] Loading real checkpoint for {model_name}...")
        spec, cfg, pt_model, ckpt_path = _build_model_and_inputs(
            model_name,
            local_files_only=args.local_files_only,
            trust_checkpoint=args.trust_checkpoint,
        )

        fp32_path = args.out_dir / f"{spec.name}.onnx"
        print(f"[export] Exporting {spec.name} (opset {args.opset}) -> {fp32_path}")
        _export_single_onnx(pt_model, cfg, fp32_path, opset_version=args.opset)

        final_path = fp32_path
        if args.quantize != "none":
            suffix = args.quantize
            quant_path = args.out_dir / f"{spec.name}.{suffix}.onnx"
            print(f"[export] Quantizing {spec.name} ({args.quantize}) -> {quant_path}")
            _apply_quantization(fp32_path, quant_path, args.quantize)
            final_path = quant_path

        print(f"[verify] Checking PyTorch vs ONNX parity for {final_path.name}...")
        parity = _verify_onnx_parity(
            pt_model,
            cfg,
            final_path,
            max_allowed_prob_error=max_err_limit,
        )
        sha256 = compute_sha256(final_path)
        byte_size = final_path.stat().st_size

        metadata["models"][spec.name] = {
            "id": spec.name,
            "repo_id": spec.repo_id,
            "source_url": spec.url,
            "checkpoint_file": ckpt_path.name,
            "fileName": final_path.name,
            "bytes": byte_size,
            "sha256": sha256,
            "quantize": args.quantize,
            "parity": parity,
        }
        print(
            f"[ok] {final_path.name}: {byte_size / (1024 * 1024):.2f} MB | "
            f"sha256={sha256} | max_prob_err={parity['max_prob_error']:.3e}"
        )

    meta_path = args.out_dir / "export_metadata.json"
    meta_path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    print(f"[done] Wrote {meta_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
