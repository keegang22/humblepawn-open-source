"""Locations shared by the source checkout, installed CLI and ASGI server."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parents[1]
IN_CHECKOUT = (BACKEND_DIR / "pyproject.toml").is_file()
DEFAULT_HOME = BACKEND_DIR if IN_CHECKOUT else Path.home() / ".chess-coach"
HOME = Path(os.environ.get("CHESS_COACH_HOME") or DEFAULT_HOME).expanduser().resolve()
ENV_FILE = HOME / ".env"
load_dotenv(ENV_FILE, override=False)
