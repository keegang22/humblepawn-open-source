"""Centralized brand, navigation, and legal contact constants for HumblePawn."""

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

# Legal policy versions recorded on account registration
TOS_VERSION = "2026-12-18"
PRIVACY_VERSION = "2026-12-28.1"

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
