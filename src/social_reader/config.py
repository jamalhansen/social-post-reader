"""Configuration for social-post-reader.

Personal settings live in ~/.config/local-first/social-post-reader.toml (the fleet
convention; the file itself is kept in personal-infra/config/ and symlinked in).
Environment variables override TOML values where noted.

Example ~/.config/local-first/social-post-reader.toml:

    [social]
    keywords = ["duckdb", "python", "local ai", "sqlite", "llm", "sql"]
    mastodon_instances = ["mastodon.social", "fosstodon.org"]

    [profile]
    description = \"\"\"
    I write and teach SQL, Python, and data engineering for working developers.
    I run the "Vibe Coded and Lived to Tell" blog series about building local-first
    AI tools. My day job involves data pipelines and internal tooling at a large
    financial institution. Active series: local-first AI tools, SQL for analysts.
    I'm interested in: local LLMs, DuckDB, SQLite, teaching pedagogy, developer
    experience, data engineering patterns.
    \"\"\"

    [settings]
    threshold = 0.5
    max_candidates = 5
    provider = "local"
    store = "~/.local-first/social-post-reader.db"
"""

import os
from pathlib import Path

from local_first_common.config import load_config

_cfg = load_config("social-post-reader")

# ── Social sources ────────────────────────────────────────────────────────────
_social_cfg = _cfg.get("social", {})

KEYWORDS: list[str] = _social_cfg.get(
    "keywords",
    ["duckdb", "python", "local ai", "sqlite", "llm", "sql"],
)
MASTODON_INSTANCES: list[str] = _social_cfg.get("mastodon_instances", ["mastodon.social", "fosstodon.org"])
INCLUDE_LINK_POSTS: bool = _social_cfg.get("include_link_posts", False)
BLUESKY_SORT: str = _social_cfg.get("bluesky_sort", "latest")  # "top" = most engaged within since_hours
SKIP_REPLIES: bool = _social_cfg.get("skip_replies", False)  # leave out Bluesky posts that answer someone else

# ── Profile for angle generation ─────────────────────────────────────────────
_profile_cfg = _cfg.get("profile", {})

_FALLBACK_PROFILE = (
    "I write about SQL, Python, data engineering, and local-first AI tools. "
    "I'm interested in local LLMs, DuckDB, SQLite, teaching, and developer tooling."
)
PROFILE: str = _profile_cfg.get("description", _FALLBACK_PROFILE).strip()

# ── Settings ──────────────────────────────────────────────────────────────────
_settings = _cfg.get("settings", {})

DEFAULT_THRESHOLD: float = _settings.get("threshold", 0.5)
DEFAULT_MAX_CANDIDATES: int = _settings.get("max_candidates", 5)
DEFAULT_TOP_PICKS: int = _settings.get("top_picks", 3)  # the day's picks, rated with /rate-replies
DEFAULT_PROVIDER: str = os.environ.get("MODEL_PROVIDER") or _settings.get("provider", "local")
DEFAULT_SINCE_HOURS: int = _settings.get("since_hours", 48)
DEFAULT_SCORE_LIMIT: int = _settings.get("score_limit", 75)
DEFAULT_MIN_WORDS: int = _settings.get("min_words", 10)


def _resolve_db_path() -> str:
    """Resolve the SQLite DB path with three-tier priority:

    1. SOCIAL_POST_READER_STORE env var
    2. [settings] store in ~/.config/local-first/social-post-reader.toml
    3. ~/sync/social-reader/social-post-reader.db — if the directory exists
       (place the DB in a cloud-synced folder by creating ~/sync/social-reader/)
    4. ~/.local-first/local-first.db — shared coordination DB (legacy fallback)
    """
    if os.environ.get("SOCIAL_POST_READER_STORE"):
        return os.path.expanduser(os.environ["SOCIAL_POST_READER_STORE"])
    if _settings.get("store"):
        return os.path.expanduser(_settings["store"])
    sync_dir = Path.home() / "sync" / "social-reader"
    if sync_dir.exists():
        return str(sync_dir / "social-post-reader.db")
    return str(Path.home() / ".local-first" / "local-first.db")


STORE_PATH: str = _resolve_db_path()

# ── Bluesky auth ──────────────────────────────────────────────────────────────
# Generate an App Password: Bluesky → Settings → Privacy and Security → App Passwords
BLUESKY_HANDLE: str = os.environ.get("BLUESKY_HANDLE", "")
BLUESKY_APP_PASSWORD: str = os.environ.get("BLUESKY_APP_PASSWORD", "")  # nosec B105

# ── Obsidian ─────────────────────────────────────────────────────────────────
# Daily notes folder under $OBSIDIAN_VAULT (transcription-summarizer uses the same).
DAILY_NOTE_DIR: str = os.environ.get("OBSIDIAN_DAILY_NOTE_DIR", "Timeline")
