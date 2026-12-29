"""M0 compatibility checks only. No evaluation, policy extraction or game analysis."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import chess.engine
import torch
from maia3.dataset import get_historical_tokens, tokenize_board
from maia3.model_registry import resolve_model_spec
from maia3.models import MAIA3Model

from chess_coach.config import LOCAL, assets, native_archive, verify_local


def check_engine(binary: Path) -> None:
    engine = chess.engine.SimpleEngine.popen_uci(str(binary), timeout=15)
    try:
        if engine.id["name"] != "Stockfish 19":
            raise RuntimeError("unexpected engine name")
        engine.configure({"Threads": 1, "UCI_ShowWDL": True, "Clear Hash": None})
        engine.ping()
        print(engine.id["name"], "UCI ready")
    finally:
        engine.quit()


def check_model(path: Path) -> None:
    cfg = SimpleNamespace(**resolve_model_spec(path.stem).config)
    model = MAIA3Model(cfg).float().eval()
    checkpoint = torch.load(path, map_location="cpu", weights_only=True)
    state = checkpoint.get("model_state_dict", checkpoint)
    # Same legacy parameter rename as the pinned upstream loader, with strict checking.
    model.load_state_dict({k.replace("smolgen", "gab"): v for k, v in state.items()}, strict=True)
    with torch.inference_mode():
        frame = tokenize_board(chess.Board())
        tokens = get_historical_tokens([frame], cfg, 0, 0, 0, 0)
        elos = torch.tensor([1500, 1600])
        heads = model(torch.stack([tokens, tokens]), elos, elos)
        shapes = [tuple(t.shape) for t in heads]
        if shapes != [(2, 4352), (2, 3), (2,)] or not all(
            t.dtype == torch.float32 and torch.isfinite(t).all() for t in heads
        ):
            raise RuntimeError("unexpected Maia-3 forward pass")
        print(path.name, "strict FP32 finite", shapes)


if __name__ == "__main__":
    inventory = verify_local(require_defaults=True)
    torch.set_num_threads(1)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(check_engine, LOCAL / Path(assets()[native_archive()].member).name).result()
    for name in inventory:
        if name.endswith(".pt"):
            check_model(LOCAL / name)
