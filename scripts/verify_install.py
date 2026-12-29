"""Check installed imports and provenance, including the metadata-only python-chess shim."""

import json
import platform
from importlib import import_module, metadata

from chess_coach.config import LOCK, load_settings

lock = json.loads(LOCK.read_bytes())
print(
    platform.platform(),
    platform.machine(),
    platform.python_implementation(),
    platform.python_version(),
)
if platform.python_implementation() != "CPython" or platform.python_version() != lock["python"]:
    raise RuntimeError("interpreter does not match artifacts/lock.json")
for package in (
    "psutil",
    "pyjwt",
    "chess",
    "python-chess",
    "maia3",
    "fastapi",
    "pydantic",
    "uvicorn",
    "httpx",
    "openai",
    "google-genai",
    "pytest",
    "torch",
    "numpy",
    "huggingface-hub",
    "pyyaml",
    "jsonschema",
):
    module = {"pyjwt": "jwt", "python-chess": "chess", "google-genai": "google.genai", "pyyaml": "yaml"}.get(
        package, package.replace("-", "_")
    )
    import_module(module)
    print(f"{package}=={metadata.version(package)}")
for module in ("chess.pgn", "chess.syzygy", "chess.engine", "maia3.models", "maia3.dataset"):
    import_module(module)
if metadata.version("chess") != "1.11.2" or metadata.version("python-chess") != "1.999":
    raise RuntimeError("unexpected chess package combination")
direct = json.loads(metadata.distribution("maia3").read_text("direct_url.json"))
if direct["vcs_info"]["commit_id"] != lock["maia3"]["commit"]:
    raise RuntimeError("Maia-3 revision mismatch")
load_settings()
print("Imports, pinned Maia-3 revision and settings OK")
