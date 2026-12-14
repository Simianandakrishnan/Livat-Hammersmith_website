"""Central configuration for the Livat Hammersmith search project.

Every path and tunable number lives here so the Streamlit app, the refresh
pipeline and the tests all agree. Nothing in this file is an absolute path:
everything is built from the folder that contains this file.

Any value that is useful to change without editing code can be overridden
with an environment variable (see the ``LIVAT_*`` names below).
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlparse


def _env_flag(name: str, default: bool) -> bool:
    """Read a True/False setting from the environment."""
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() not in ("0", "false", "off", "no", "")


def _env_number(name: str, default: float, cast=float):
    """Read a number from the environment, falling back to the default."""
    try:
        return cast(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


# ------------------------------------------------------------------
# Website to scrape (configurable)
# ------------------------------------------------------------------
# The project currently targets the PRE-PRODUCTION site. Do not change the
# default in this file: the switch to the approved production domain is made
# with the LIVAT_SITE_URL environment variable (see README, section 11), so
# nobody changes the target by accident.
DEFAULT_SITE_URL = "https://preprod.livli.com/hammersmith/en"


def _read_site_url() -> str:
    """The site root: LIVAT_SITE_URL if set, otherwise the default.

    A wrong value stops the program with a clear message instead of quietly
    scraping the wrong site.
    """
    raw = os.getenv("LIVAT_SITE_URL", "").strip()
    if not raw:
        return DEFAULT_SITE_URL
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.query or parsed.fragment:
        raise ValueError(
            "LIVAT_SITE_URL must look like https://host/path (no ?query or #fragment); "
            f"got {raw!r}"
        )
    return raw.rstrip("/")


SITE_URL = _read_site_url()                 # e.g. https://preprod.livli.com/hammersmith/en
SITE_DOMAIN = urlparse(SITE_URL).netloc     # e.g. preprod.livli.com

# Where the restaurant and shop listings live, relative to SITE_URL.
RESTAURANTS_SECTION = "eat-and-drink"
SHOPS_SECTION = "shops"

# ------------------------------------------------------------------
# Folders and files
# ------------------------------------------------------------------
PROJECT_DIR = Path(__file__).resolve().parent

CACHE_DIR = PROJECT_DIR / ".ai_cache"          # existing embedding cache
LOG_DIR = PROJECT_DIR / "search_logs"          # existing analytics folder
BACKUP_DIR = PROJECT_DIR / "backups"           # previous good datasets
STAGING_ROOT = PROJECT_DIR / ".refresh_staging"  # temporary scrape output

# Raw scraper outputs (names unchanged from the original project).
MAIN_PAGES_FILE = PROJECT_DIR / "livli_pages.csv"
RESTAURANT_PAGES_FILE = PROJECT_DIR / "livli_restaurant_pages.csv"
SHOP_PAGES_FILE = PROJECT_DIR / "livli_shop_pages.csv"
BROWSER_RESTAURANT_FILE = PROJECT_DIR / "livli_restaurant_pages_browser.csv"

# Combined file, and the final cleaned file the Streamlit app reads.
SEARCH_FILE = PROJECT_DIR / "livli_search_data.csv"
DATA_FILE = PROJECT_DIR / "livli_search_data_clean.csv"

# Per-shop logo/picture cache.
LOGO_FILE = PROJECT_DIR / "shop_logos.json"

EVENTS_LOG = LOG_DIR / "events.jsonl"          # search analytics (existing)
REFRESH_LOG = LOG_DIR / "refresh.log"          # refresh pipeline log
STATUS_FILE = LOG_DIR / "refresh_status.json"  # last refresh result
LOCK_FILE = PROJECT_DIR / ".refresh.lock"      # prevents overlapping jobs

# Files the pipeline replaces, in the order they are promoted.
# The file the app watches (DATA_FILE) is deliberately LAST.
PROMOTED_FILES = [
    MAIN_PAGES_FILE,
    RESTAURANT_PAGES_FILE,
    SHOP_PAGES_FILE,
    BROWSER_RESTAURANT_FILE,
    SEARCH_FILE,
    DATA_FILE,
]

# ------------------------------------------------------------------
# Scheduling
# ------------------------------------------------------------------
REFRESH_INTERVAL_HOURS = 5  # documented value; Task Scheduler enforces it

# A lock older than this is treated as left over from a crashed run.
LOCK_STALE_SECONDS = int(_env_number("LIVAT_LOCK_STALE_SECONDS", 2 * 3600, int))

# ------------------------------------------------------------------
# Redis cache (the ONLY cache the project uses for data)
# ------------------------------------------------------------------
# Redis holds: the cleaned CSV rows, the search records, click counts and the
# AI embeddings. Cache keys contain the CSV's modified-time/size or a content
# hash, so changed content can never be answered from old cache entries.
# If Redis is switched off or not running, the app still works: it simply
# reads the CSV directly (and Smart Search recomputes embeddings on start-up).
REDIS_ENABLED = _env_flag("LIVAT_REDIS", True)            # set LIVAT_REDIS=0 to turn off
REDIS_URL = os.getenv("LIVAT_REDIS_URL", "redis://127.0.0.1:6379/0")
REDIS_PREFIX = "livat:"                                    # every key starts with this
REDIS_CONNECT_TIMEOUT = _env_number("LIVAT_REDIS_TIMEOUT", 1.0)   # seconds
REDIS_RETRY_SECONDS = int(_env_number("LIVAT_REDIS_RETRY", 30, int))  # wait before re-trying a dead server

# Time-to-live (expiry) of each kind of cached value, in seconds.
CSV_CACHE_TTL_SECONDS = int(_env_number("LIVAT_CSV_TTL", 1800, int))   # CSV rows + search records
CLICK_COUNTS_TTL_SECONDS = 60
LAST_GOOD_TTL_SECONDS = 7 * 24 * 3600      # fallback copy of the last CSV that loaded fine
EMBEDDING_TTL_SECONDS = 30 * 24 * 3600     # embeddings are keyed by content hash

# Embedding sets kept per model (newest first). Older ones are removed.
EMBEDDING_FILES_TO_KEEP = 3

# ------------------------------------------------------------------
# Optional Playwright (browser) scraping
# ------------------------------------------------------------------
# Requests is always the primary scraper. When this is True the pipeline
# additionally runs the Playwright restaurant scraper and uses its text only
# if it is valid AND better. Turn off with:  set LIVAT_BROWSER_SCRAPING=0
ENABLE_BROWSER_SCRAPING = _env_flag("LIVAT_BROWSER_SCRAPING", True)

# Browser text must be at least this many times longer than the Requests
# text to count as "more complete" (1.10 = at least 10% longer).
BROWSER_MIN_GAIN_RATIO = _env_number("LIVAT_BROWSER_GAIN_RATIO", 1.10)

# Phrases that mean the browser landed on an error page, not real content.
ERROR_PAGE_MARKERS = (
    "page you're looking for is gone",
    "page not found",
    "404 not found",
    "something went wrong",
)

# Browser content for these titles must mention at least one of the terms.
REQUIRED_TERMS_BY_TITLE = {
    "costa coffee": ("costa coffee",),
}

# ------------------------------------------------------------------
# Data validation (a new dataset must pass ALL of these to go live)
# ------------------------------------------------------------------
REQUIRED_COLUMNS = ("title", "url", "content")
MIN_CONTENT_CHARS = 50          # same threshold the existing scripts use
MIN_ROWS = int(_env_number("LIVAT_MIN_ROWS", 10, int))
# New dataset must keep at least this share of the previous row count.
MIN_ROW_RATIO = _env_number("LIVAT_MIN_ROW_RATIO", 0.6)
# At least this share of pages must have real content.
MIN_CONTENT_RATIO = _env_number("LIVAT_MIN_CONTENT_RATIO", 0.5)
ALLOWED_URL_DOMAIN = SITE_DOMAIN  # every URL must belong to the configured site

# ------------------------------------------------------------------
# Discovery and crawl completeness
# ------------------------------------------------------------------
# Time limit for the optional browser steps (seconds). When it is used up,
# the remaining browser work is skipped and Requests data is used instead.
BROWSER_TIME_BUDGET_SECONDS = int(_env_number("LIVAT_BROWSER_BUDGET", 600, int))

# Deletions are only published after a COMPLETE crawl: every discovered page
# downloaded successfully and every listing page was read. A page that answers
# HTTP 404/410 is "gone" (the server says it does not exist). Anything else
# that fails (timeouts, connection errors, 5xx, 429, 403...) makes the crawl
# incomplete and the previous data stays live.
GONE_STATUS_CODES = (404, 410)

# ------------------------------------------------------------------
# Retries and housekeeping
# ------------------------------------------------------------------
HTTP_RETRIES = 3
HTTP_BACKOFF_SECONDS = 1.0
HTTP_TIMEOUT_SECONDS = int(_env_number("LIVAT_HTTP_TIMEOUT", 20, int))
BACKUPS_TO_KEEP = 5
LOG_MAX_BYTES = 1_000_000
LOG_BACKUP_COUNT = 5
