"""Console entry point for the standalone API and optional R2 diagnostic."""

from __future__ import annotations

import argparse
import os

import uvicorn

from backend.app.paths import HOME


def main() -> int:
    parser = argparse.ArgumentParser(description="Start the local chess coaching API.")
    parser.epilog = f"Local data directory: {HOME}"
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int)
    parser.add_argument("--check-manifest", action="store_true",
                        help="Validate the configured public R2 catalog and exit.")
    args = parser.parse_args()
    if args.check_manifest:
        from backend.app.engines.manifest import load_manifest

        try:
            catalog = load_manifest()
        except ValueError as exc:
            parser.error(str(exc))
        print(f"Catalog {catalog.manifestVersion}: {', '.join([*catalog.stockfish, *catalog.maia3])}")
        return 0

    if args.port is None:
        try:
            args.port = int(os.getenv("PORT") or "8000")
        except ValueError:
            parser.error("PORT must be an integer between 1 and 65535.")
    if not 1 <= args.port <= 65535:
        parser.error("Port must be between 1 and 65535.")
    uvicorn.run("backend.app.main:app", host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
