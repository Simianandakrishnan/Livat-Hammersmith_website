"""Shared helpers: synthetic data and a temporary copy of the config paths."""

from __future__ import annotations

import logging
import os
import sys
import tempfile
from pathlib import Path

import pandas as pd

PROJECT = Path(__file__).resolve().parent.parent
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

import cache_manager  # noqa: E402
import config  # noqa: E402
import redis_cache  # noqa: E402

_PATH_NAMES = [
    "PROJECT_DIR", "CACHE_DIR", "LOG_DIR", "BACKUP_DIR", "STAGING_ROOT",
    "MAIN_PAGES_FILE", "RESTAURANT_PAGES_FILE", "SHOP_PAGES_FILE",
    "BROWSER_RESTAURANT_FILE", "SEARCH_FILE", "DATA_FILE", "EVENTS_LOG",
    "LOGO_FILE", "REFRESH_LOG", "STATUS_FILE", "LOCK_FILE", "PROMOTED_FILES",
    "ENABLE_BROWSER_SCRAPING",
]
BASE = "https://preprod.livli.com/hammersmith/en"


class TempProject:
    """Point ``config`` at a temp folder; restore on cleanup."""

    def __init__(self):
        self._saved = {n: getattr(config, n) for n in _PATH_NAMES}
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        config.PROJECT_DIR = root
        config.CACHE_DIR = root / ".ai_cache"
        config.LOG_DIR = root / "search_logs"
        config.BACKUP_DIR = root / "backups"
        config.STAGING_ROOT = root / ".refresh_staging"
        config.MAIN_PAGES_FILE = root / "livli_pages.csv"
        config.RESTAURANT_PAGES_FILE = root / "livli_restaurant_pages.csv"
        config.SHOP_PAGES_FILE = root / "livli_shop_pages.csv"
        config.BROWSER_RESTAURANT_FILE = root / "livli_restaurant_pages_browser.csv"
        config.SEARCH_FILE = root / "livli_search_data.csv"
        config.DATA_FILE = root / "livli_search_data_clean.csv"
        config.LOGO_FILE = root / "shop_logos.json"
        config.EVENTS_LOG = config.LOG_DIR / "events.jsonl"
        config.REFRESH_LOG = config.LOG_DIR / "refresh.log"
        config.STATUS_FILE = config.LOG_DIR / "refresh_status.json"
        config.LOCK_FILE = root / ".refresh.lock"
        config.PROMOTED_FILES = [
            config.MAIN_PAGES_FILE, config.RESTAURANT_PAGES_FILE,
            config.SHOP_PAGES_FILE, config.BROWSER_RESTAURANT_FILE,
            config.SEARCH_FILE, config.DATA_FILE,
        ]
        config.LOG_DIR.mkdir()
        self.root = root

        # Every test gets its own in-memory fake Redis (no server needed) and
        # a fresh "server process" AI state.
        import fakeredis

        self._fake_server = fakeredis.FakeServer()
        self.redis = redis_cache.RedisCache(
            client_factory=lambda: fakeredis.FakeRedis(server=self._fake_server),
            retry_seconds=0,
        )
        redis_cache.set_cache(self.redis)
        cache_manager.reset_process_state()

    def redis_down(self, retry_seconds: float = 30):
        """Simulate Redis being switched off / unreachable."""
        def refuse():
            raise ConnectionError("Redis is down (simulated)")

        self.redis = redis_cache.RedisCache(client_factory=refuse, retry_seconds=retry_seconds)
        redis_cache.set_cache(self.redis)
        return self.redis

    def cleanup(self):
        # Close log handlers first: refresh.log is opened by setup_logging()
        # and stays open until the process exits; on Windows an open file
        # cannot be deleted by TemporaryDirectory.cleanup().
        for handler in list(logging.getLogger().handlers):
            handler.close()
            logging.getLogger().removeHandler(handler)
        redis_cache.set_cache(None)
        cache_manager.reset_process_state()
        for name, value in self._saved.items():
            setattr(config, name, value)
        self._tmp.cleanup()


def make_rows(count: int, prefix: str = "shop", extra: str = "sells many lovely things for visitors") -> pd.DataFrame:
    """Synthetic pages (no real scraped data)."""
    return pd.DataFrame({
        "title": [f"{prefix.title()} {i}" for i in range(count)],
        "url": [f"{BASE}/shops/{prefix}-{i}" for i in range(count)],
        "content": [f"{prefix.title()} {i} {extra}. Open daily." for i in range(count)],
    })


def synthetic_site(shops: int = 12, costa_content: str = "www.costa.co.uk Opening Hours hammersmith@livat.com") -> dict:
    """The three Requests CSVs a scrape would produce."""
    main = pd.DataFrame({
        "title": ["Home", "Shops", "Eat & Drink", "Get to us"],
        "url": [BASE, f"{BASE}/shops", f"{BASE}/eat-and-drink", f"{BASE}/get-to-us"],
        "content": [
            "Welcome to Livat Hammersmith, shops, food and events for everyone.",
            "Browse every shop at Livat Hammersmith, from fashion to homeware.",
            "Restaurants, cafes and takeaway at Livat Hammersmith for every taste.",
            "How to reach Livat Hammersmith by tube, bus, car and on foot today.",
        ],
    })
    restaurants = pd.DataFrame({
        "title": ["Costa Coffee", "Wasabi"],
        "url": [f"{BASE}/eat-and-drink/costa-coffee", f"{BASE}/eat-and-drink/wasabi"],
        "content": [costa_content, "Wasabi serves fresh sushi and hot dishes for lunch every day."],
    })
    return {"main": main, "restaurants": restaurants, "shops": make_rows(shops)}


def crawl_summary(site: dict, failed: dict | None = None, listing_failed: dict | None = None) -> dict:
    """What scrape.REPORT.summary() would say for a synthetic site."""
    failed = dict(failed or {})
    listing_failed = dict(listing_failed or {})
    by_section = {
        "main": len(site["main"]),
        "restaurants": len(site["restaurants"]),
        "shops": len(site["shops"]),
    }
    discovered = sum(by_section.values()) + len(failed)
    return {
        "is_complete": not failed and not listing_failed,
        "discovered": discovered,
        "downloaded_ok": discovered - len(failed),
        "failed": failed,
        "gone": {},
        "listing_failed": listing_failed,
        "rendered_listings": [],
        "by_section": by_section,
    }


def write_site(site: dict, folder: Path) -> None:
    """Write a synthetic site into ``folder`` using the live file names."""
    site["main"].to_csv(folder / config.MAIN_PAGES_FILE.name, index=False)
    site["restaurants"].to_csv(folder / config.RESTAURANT_PAGES_FILE.name, index=False)
    site["shops"].to_csv(folder / config.SHOP_PAGES_FILE.name, index=False)
