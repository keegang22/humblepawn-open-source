"""Centralized brand, navigation, and legal contact constants for HumblePawn."""

import os
import re

APP_NAME = "HumblePawn"
SITE_URL = "https://www.humblepawn.org"
SITE_ORIGINS = (SITE_URL, "https://humblepawn.org")
ANALYSIS_NAV_LABEL = "Analysis"
ANALYZE_ACTION_LABEL = "Analyze"
PUZZLES_NAV_LABEL = "Puzzles"
PLAY_AI_NAV_LABEL = "Play AI"
STATS_NAV_LABEL = "Stats"

# Owner contact, support, and repository URLs.
CONTACT_EMAIL = "keegan22@keemail.me"
SUPPORT_URL = "https://ko-fi.com/ransom22"
SOURCE_CODE_URL = "https://github.com/keegang22/humblepawn-open-source"

NON_AFFILIATION_NOTICE = (
    "HumblePawn is an independent project and is not affiliated with, "
    "endorsed by, or sponsored by Chess.com, Lichess, OpenAI, or Google."
)

USER_AGENT = f"{APP_NAME}/1.0 (+{SITE_URL})"


def chesscom_user_agent() -> str:
    """Chess.com asks for a contact address. The operator opts in; nothing is sent by default."""
    contact = os.getenv("CHESSCOM_CONTACT_EMAIL", "").strip()
    if re.fullmatch(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", contact):
        return f"{APP_NAME}/1.0 (+{SITE_URL}; contact: {contact})"
    return USER_AGENT

# Legal policy versions recorded on account registration
TOS_VERSION = "2026-12-29"
PRIVACY_VERSION = "2026-12-30"

# Authentication session cookie configuration
AUTH_COOKIE_NAME = "chess4_session"
AUTH_SESSION_MAX_AGE_SECONDS = 30 * 24 * 60 * 60  # 30 days

# Browser engine CDN & optional cross-origin isolation configuration
DEFAULT_ENGINE_CDN_BASE_URL = "https://assets.humblepawn.org"


def get_engine_cdn_base_url() -> str:
    """Return normalized CDN base URL (no trailing slash) for browser-cached engine assets."""
    import os

    raw = (
        os.getenv("ENGINE_CDN_BASE_URL")
        or os.getenv("VITE_ENGINE_CDN_BASE_URL")
        or DEFAULT_ENGINE_CDN_BASE_URL
    ).strip()
    if not raw:
        return DEFAULT_ENGINE_CDN_BASE_URL
    return raw.rstrip("/")


def is_coop_coep_enabled() -> bool:
    """Return True only when ENABLE_COOP_COEP is explicitly enabled."""
    import os

    return os.getenv("ENABLE_COOP_COEP", "false").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def get_engine_execution_mode() -> str:
    """`local` runs native Stockfish on the server; `client_wasm` scores positions in the browser."""
    import os

    mode = os.getenv("ENGINE_EXECUTION_MODE", "local").strip().lower() or "local"
    if mode not in {"local", "client_wasm"}:
        raise ValueError("ENGINE_EXECUTION_MODE must be 'local' or 'client_wasm'")
    return mode
