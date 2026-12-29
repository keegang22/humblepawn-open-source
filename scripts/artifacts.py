"""Fetch only pinned artifacts. Verify the archive before reading its named member."""

import argparse
import json
import shutil
import tarfile
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from chess_coach.config import LOCK, LOCAL, assets, native_archive, verify_file, verify_local


def fetch(names: list[str]) -> None:
    locked = assets()
    LOCAL.mkdir(exist_ok=True)
    for name in names:
        asset = locked[name]
        with TemporaryDirectory(dir=LOCAL.parent) as tmp:
            dest = LOCAL / name
            if not dest.exists():
                download = Path(tmp) / name
                with (
                    urlopen(str(asset.url), timeout=180) as response,
                    download.open("wb") as stream,
                ):
                    shutil.copyfileobj(response, stream)
                verify_file(download, asset.sha256)
                download.replace(dest)
            verify_file(dest, asset.sha256)
            if asset.kind == "stockfish":
                binary = Path(tmp) / Path(asset.member).name
                if name.endswith(".zip"):
                    with zipfile.ZipFile(dest) as archive:
                        binary.write_bytes(archive.read(asset.member))
                else:
                    with tarfile.open(dest) as archive:
                        binary.write_bytes(archive.extractfile(asset.member).read())
                verify_file(binary, asset.binary_sha256)
                binary.chmod(0o755)
                binary.replace(LOCAL / binary.name)
        print(f"Verified {name}")


def fetch_tables() -> None:
    metadata = json.loads(LOCK.read_bytes())["syzygy"]
    root = LOCAL / "syzygy"
    root.mkdir(parents=True, exist_ok=True)
    for rel, digest in metadata["files"].items():
        dest = root / Path(rel).name
        if not dest.exists():
            with TemporaryDirectory(dir=LOCAL.parent) as tmp:
                download = Path(tmp) / dest.name
                with urlopen(metadata["base_url"] + dest.name, timeout=60) as src, download.open("wb") as stream:
                    shutil.copyfileobj(src, stream)
                verify_file(download, digest)
                download.replace(dest)
        verify_file(dest, digest)
        print(f"Verified {dest.name}")


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("command", choices=["fetch", "verify", "startup"])
    cli.add_argument(
        "--models", nargs="+", default=["maia3-5m"], choices=["maia3-5m", "maia3-23m", "maia3-79m"]
    )
    cli.add_argument("--all", action="store_true", help="also fetch non-native builds and source")
    args = cli.parse_args()
    if args.command == "fetch":
        fetch(list(assets()) if args.all else [native_archive(), *(m + ".pt" for m in args.models)])
        fetch_tables()
    else:
        for filename, digest in verify_local(require_defaults=args.command == "verify").items():
            print(f"{digest}  {filename}")
