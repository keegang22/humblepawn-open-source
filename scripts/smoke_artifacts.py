"""M0 compatibility checks only. No evaluation or game analysis."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import chess.engine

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


if __name__ == "__main__":
    verify_local(require_defaults=True)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(check_engine, LOCAL / Path(assets()[native_archive()].member).name).result()
