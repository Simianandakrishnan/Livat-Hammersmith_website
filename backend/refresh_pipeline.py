"""Refresh the Livat search data. Run by hand or by Windows Task Scheduler.

    python refresh_pipeline.py              # normal refresh
    python refresh_pipeline.py --dry-run    # do everything except go live
    python refresh_pipeline.py --force      # skip the "dataset shrank" check
    python refresh_pipeline.py --no-browser # skip optional Playwright step
    python refresh_pipeline.py --allow-partial  # publish new/changed pages even
                                            # if some downloads failed (deletes nothing)

Flow (nothing touches the live CSVs until every step has passed):

    1. take a lock                   (no two refreshes at once)
    2. scrape with Requests          (existing scrape.py, output -> staging;
                                      optional browser reads JavaScript listings)
       -> the crawl must be COMPLETE (see below), otherwise stop here
    3. optional Playwright scrape    (every DISCOVERED restaurant page)
    4. combine pages                 (existing prepare_search_data.py)
    5. merge better browser content  (merge_browser_data.py)
    6. clean                         (existing clean_browser_data.py)
    7. validate the new dataset
    8. back up the live files, then swap the new ones in atomically
    9. tidy old embeddings, write status file, release the lock

If ANY step fails, the live CSVs are left exactly as they were, so the
Streamlit app keeps serving the last good data.

A crawl is COMPLETE when every listing page was read and every discovered page
downloaded (HTTP 404/410 "gone" pages are not network errors). Pages are only
removed from the published data after a complete crawl, so a temporary network
problem can never delete pages.

Exit codes: 0 = success or no change, 1 = failed (old data kept),
            2 = another refresh is already running,
            3 = crawl incomplete (old data kept).
"""

from __future__ import annotations

import argparse
import contextlib
import io
import logging
import re
import shutil
import sys
import time
import traceback
from contextlib import contextmanager
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Dict, Iterator, List, Optional

import pandas as pd

import cache_manager
import config
import redis_cache

logger = logging.getLogger("refresh")

EXIT_OK, EXIT_FAILED, EXIT_LOCKED, EXIT_INCOMPLETE = 0, 1, 2, 3


class ValidationError(RuntimeError):
    """The new dataset is not safe to publish."""


class IncompleteCrawl(RuntimeError):
    """Some pages could not be downloaded, so the crawl cannot be trusted."""

    def __init__(self, message: str, crawl: Optional[dict] = None):
        super().__init__(message)
        self.crawl = crawl or {}


# ------------------------------------------------------------------
# Logging helpers
# ------------------------------------------------------------------
def setup_logging() -> None:
    """Log to search_logs/refresh.log (rotating) and to the console."""
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if any(getattr(h, "_livat", False) for h in root.handlers):
        return  # already configured (e.g. called twice in tests)

    formatter = logging.Formatter("%(asctime)s | %(levelname)-7s | %(name)s | %(message)s")
    file_handler = RotatingFileHandler(
        config.REFRESH_LOG, maxBytes=config.LOG_MAX_BYTES,
        backupCount=config.LOG_BACKUP_COUNT, encoding="utf-8",
    )
    console = logging.StreamHandler()
    for handler in (file_handler, console):
        handler.setFormatter(formatter)
        handler._livat = True  # marker so we do not add duplicates
        root.addHandler(handler)


class _LogWriter(io.TextIOBase):
    """Send ``print`` output of the existing scripts into the log file."""

    def __init__(self, log: logging.Logger):
        self._log = log
        self._buffer = ""

    def write(self, text: str) -> int:
        self._buffer += text
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            if line.strip():
                self._log.info(line.rstrip())
        return len(text)

    def flush(self) -> None:
        if self._buffer.strip():
            self._log.info(self._buffer.rstrip())
        self._buffer = ""


@contextmanager
def captured_output(name: str) -> Iterator[None]:
    """Capture stdout of an existing script into the log."""
    writer = _LogWriter(logging.getLogger(name))
    with contextlib.redirect_stdout(writer):
        try:
            yield
        finally:
            writer.flush()


@contextmanager
def patched(module, **attributes) -> Iterator[None]:
    """Temporarily change module-level settings (e.g. output file paths).

    This is how we REUSE the existing scripts without copying their code:
    we simply point their output files at the staging folder.
    """
    originals = {name: getattr(module, name) for name in attributes}
    for name, value in attributes.items():
        setattr(module, name, value)
    try:
        yield
    finally:
        for name, value in originals.items():
            setattr(module, name, value)


# ------------------------------------------------------------------
# Pipeline steps (each one reuses existing project code)
# ------------------------------------------------------------------
def staged(path: Path, staging: Path) -> Path:
    """The staging-folder twin of a live file."""
    return staging / path.name


@contextmanager
def browser_renderer() -> Iterator[Optional[object]]:
    """Yield a BrowserRenderer for JavaScript-rendered listings, or ``None``.

    Never raises: with Playwright switched off, not installed, or Chromium
    missing, the crawl simply uses the static HTML as before.
    """
    renderer = None
    if config.ENABLE_BROWSER_SCRAPING:
        try:
            import scrape_with_browser  # imports playwright; may not be installed

            renderer = scrape_with_browser.BrowserRenderer(
                max_seconds=config.BROWSER_TIME_BUDGET_SECONDS
            )
            renderer.__enter__()
        except Exception as error:
            logger.warning("Browser rendering unavailable; using static HTML only. (%s)", error)
            renderer = None
    try:
        yield renderer
    finally:
        if renderer is not None:
            renderer.__exit__(None, None, None)


def run_requests_scrape(staging: Path, renderer: Optional[object] = None) -> dict:
    """Step 2: existing Requests/BeautifulSoup scraper, writing to staging.

    Returns the crawl summary (discovered / downloaded / failed pages).
    """
    import scrape  # existing script

    # Retry temporary network problems before giving up on a page.
    scrape.install_retries()

    with patched(
        scrape,
        MAIN_OUTPUT=staged(config.MAIN_PAGES_FILE, staging),
        RESTAURANT_OUTPUT=staged(config.RESTAURANT_PAGES_FILE, staging),
        SHOP_OUTPUT=staged(config.SHOP_PAGES_FILE, staging),
    ), captured_output("scrape"):
        return scrape.main(renderer=renderer)


def read_urls(path: Path) -> set:
    """The set of page URLs in a CSV (empty if missing or unreadable)."""
    try:
        return set(pd.read_csv(path)["url"].astype(str).str.strip())
    except Exception:
        return set()


def crawl_problems(crawl: dict, live_urls: set) -> List[str]:
    """Reasons why the crawl cannot be trusted. Empty list = complete crawl."""
    import scrape

    problems: List[str] = []

    for url, reason in crawl.get("listing_failed", {}).items():
        problems.append(f"listing page could not be read: {url} ({reason})")

    failed = crawl.get("failed", {})
    if failed:
        url, reason = next(iter(failed.items()))
        problems.append(f"{len(failed)} page download(s) failed, e.g. {url} ({reason})")

    # A listing that suddenly shows nothing is suspicious: it may be rendered
    # by JavaScript, or the site may be partly down.
    for section, label, is_section in (
        ("restaurants", "restaurant", scrape.is_restaurant_url),
        ("shops", "shop", scrape.is_shop_url),
    ):
        before = sum(1 for url in live_urls if is_section(url))
        found = crawl.get("by_section", {}).get(section, 0)
        if found == 0 and before > 0:
            problems.append(
                f"no {label} pages were found, but {before} were published before "
                "(the listing may be JavaScript-rendered or the site partly down)"
            )

    return problems


def restaurants_to_scrape(staging: Path) -> Dict[str, str]:
    """Title -> URL of every restaurant page the crawl DISCOVERED."""
    path = staged(config.RESTAURANT_PAGES_FILE, staging)
    try:
        df = pd.read_csv(path).fillna("")
    except Exception:
        return {}
    restaurants: Dict[str, str] = {}
    for _, row in df.iterrows():
        url = str(row.get("url", "")).strip()
        if not url:
            continue
        title = str(row.get("title", "")).strip() or url.rstrip("/").split("/")[-1].replace("-", " ").title()
        restaurants[title] = url
    return restaurants


def run_browser_scrape(staging: Path, restaurants: Optional[Dict[str, str]] = None) -> Optional[Path]:
    """Step 3 (optional): Playwright restaurant scraper.

    ``restaurants`` (title -> URL) are the pages discovered by the crawl, so
    new restaurants are included automatically. Without it, the script's own
    default list is used.

    Never raises. Returns the staged CSV path, or ``None`` when the step is
    disabled, unavailable or failed. The pipeline then simply carries on
    with the Requests data.
    """
    if not config.ENABLE_BROWSER_SCRAPING:
        logger.info("Playwright step disabled (LIVAT_BROWSER_SCRAPING=0).")
        return None

    target = staged(config.BROWSER_RESTAURANT_FILE, staging)
    try:
        import scrape_with_browser  # imports playwright; may not be installed

        overrides = {"OUTPUT_FILE": target}
        if restaurants is not None:
            if not restaurants:
                logger.info("No restaurant pages were discovered; skipping the browser step.")
                return None
            overrides["RESTAURANTS"] = restaurants

        with patched(scrape_with_browser, **overrides), captured_output("browser"):
            scrape_with_browser.main()
    except Exception as error:  # ImportError, browser not installed, timeouts...
        logger.warning("Playwright step failed; continuing with Requests data. (%s)", error)
        return None

    if not target.exists() or target.stat().st_size == 0:
        logger.warning("Playwright produced no data; continuing with Requests data.")
        return None
    return target


def run_prepare(staging: Path) -> Path:
    """Step 4: existing script that combines the three Requests CSVs."""
    import prepare_search_data  # existing script

    output = staged(config.SEARCH_FILE, staging)
    with patched(
        prepare_search_data,
        MAIN_FILE=staged(config.MAIN_PAGES_FILE, staging),
        RESTAURANT_FILE=staged(config.RESTAURANT_PAGES_FILE, staging),
        SHOP_FILE=staged(config.SHOP_PAGES_FILE, staging),
        OUTPUT_FILE=output,
    ), captured_output("prepare"):
        prepare_search_data.main()
    return output


def carry_forward_missing(search_csv: Path, live_csv: Path) -> int:
    """Keep live pages that the new crawl did not return (``--allow-partial`` only).

    Nothing is deleted in a partial run, because we cannot tell a removed page
    from a failed download. Returns how many pages were carried forward.
    """
    if not live_csv.exists():
        return 0
    new_df = pd.read_csv(search_csv).fillna("")
    old_df = pd.read_csv(live_csv).fillna("")
    known = set(new_df["url"].astype(str).str.strip())
    missing = old_df[~old_df["url"].astype(str).str.strip().isin(known)]
    if missing.empty:
        return 0
    combined = pd.concat([new_df, missing.reindex(columns=new_df.columns, fill_value="")], ignore_index=True)
    combined.to_csv(search_csv, index=False, encoding="utf-8-sig")
    return len(missing)


def describe_changes(old_df: Optional[pd.DataFrame], new_df: pd.DataFrame) -> Dict[str, List[str]]:
    """Which URLs were added, removed or changed compared with the live data."""
    if old_df is None or old_df.empty:
        return {"added": sorted(new_df["url"].astype(str)), "removed": [], "changed": []}

    def as_map(df: pd.DataFrame) -> Dict[str, tuple]:
        return {
            str(url).strip(): (str(title), str(content))
            for url, title, content in zip(df["url"], df["title"], df["content"])
        }

    old, new = as_map(old_df), as_map(new_df)
    return {
        "added": sorted(set(new) - set(old)),
        "removed": sorted(set(old) - set(new)),
        "changed": sorted(url for url in set(old) & set(new) if old[url] != new[url]),
    }


def run_browser_merge(search_csv: Path, browser_csv: Optional[Path]) -> List[Dict[str, str]]:
    """Step 5: use Playwright text only where valid and better."""
    if browser_csv is None:
        return []
    import merge_browser_data

    try:
        report = merge_browser_data.merge_files(search_csv, browser_csv, search_csv)
    except Exception as error:
        logger.warning("Browser merge failed; using Requests data only. (%s)", error)
        return []

    for item in report:
        logger.info("Browser merge | %-9s | %s | %s", item["action"], item["title"], item["reason"])
    return report


def run_clean(search_csv: Path, staging: Path) -> Path:
    """Step 6: existing cleaning script."""
    import clean_browser_data

    output = staged(config.DATA_FILE, staging)
    with captured_output("clean"):
        clean_browser_data.run(search_csv, output)
    return output


# ------------------------------------------------------------------
# Validation
# ------------------------------------------------------------------
def validate_dataset(df: pd.DataFrame, previous_rows: int = 0) -> List[str]:
    """Return a list of problems. An empty list means the data is safe."""
    problems: List[str] = []

    missing = [c for c in config.REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        return [f"missing columns: {missing}"]

    rows = len(df)
    if rows < config.MIN_ROWS:
        problems.append(f"only {rows} rows (minimum {config.MIN_ROWS})")

    if previous_rows and rows < previous_rows * config.MIN_ROW_RATIO:
        problems.append(
            f"dataset shrank from {previous_rows} to {rows} rows "
            f"(minimum {config.MIN_ROW_RATIO:.0%} of previous)"
        )

    urls = df["url"].astype(str).str.strip()
    if urls.eq("").any():
        problems.append(f"{int(urls.eq('').sum())} rows have an empty URL")
    if urls.duplicated().any():
        problems.append(f"{int(urls.duplicated().sum())} duplicate URLs")

    bad_domain = ~urls.str.match(rf"^https?://{re.escape(config.ALLOWED_URL_DOMAIN)}(/|$)")
    if bad_domain.any():
        problems.append(f"{int(bad_domain.sum())} URLs are outside {config.ALLOWED_URL_DOMAIN}")

    if rows:
        blank_titles = df["title"].astype(str).str.strip().eq("").mean()
        if blank_titles > 0.10:
            problems.append(f"{blank_titles:.0%} of titles are blank")

        has_content = df["content"].astype(str).str.strip().str.len() >= config.MIN_CONTENT_CHARS
        if has_content.mean() < config.MIN_CONTENT_RATIO:
            problems.append(
                f"only {has_content.mean():.0%} of pages have real content "
                f"(minimum {config.MIN_CONTENT_RATIO:.0%})"
            )

    return problems


def count_rows(path: Path) -> int:
    """Row count of a CSV, 0 if missing or unreadable."""
    try:
        return len(pd.read_csv(path))
    except Exception:
        return 0


# ------------------------------------------------------------------
# Backup, promotion, rollback
# ------------------------------------------------------------------
def backup_live_files(stamp: str) -> Path:
    """Copy the current live files into backups/<timestamp>/."""
    folder = config.BACKUP_DIR / stamp
    folder.mkdir(parents=True, exist_ok=True)
    for path in config.PROMOTED_FILES:
        if path.exists():
            shutil.copy2(path, folder / path.name)
    return folder


def prune_backups(keep: int = config.BACKUPS_TO_KEEP) -> None:
    """Keep only the newest ``keep`` backup folders."""
    if not config.BACKUP_DIR.exists():
        return
    folders = sorted((p for p in config.BACKUP_DIR.iterdir() if p.is_dir()), reverse=True)
    for old in folders[keep:]:
        shutil.rmtree(old, ignore_errors=True)


def promote(staging: Path, backup_folder: Path) -> List[str]:
    """Atomically swap staged files in. Rolls back everything on error.

    The app watches DATA_FILE, which is promoted LAST, so the app never sees
    the new clean CSV before the supporting files are in place.

    Rollback puts every already-swapped file back from the backup. A file that
    did not exist before this release (first run, or a new file type) is
    removed again, so the live folder returns to exactly its previous state.
    """
    done: List[Path] = []
    try:
        for live in config.PROMOTED_FILES:
            source = staged(live, staging)
            if source.exists() and source.stat().st_size > 0:
                cache_manager.atomic_replace(source, live)
                done.append(live)
        return [p.name for p in done]
    except Exception:
        logger.error("Promotion failed; restoring files from %s", backup_folder.name)
        for live in reversed(done):
            saved = backup_folder / live.name
            try:
                if saved.exists():
                    cache_manager.atomic_replace(saved, live)
                else:
                    live.unlink(missing_ok=True)
            except Exception as rollback_error:  # keep restoring the others
                logger.critical(
                    "ROLLBACK PROBLEM for %s: %s. Restore it by hand from %s",
                    live.name, rollback_error, backup_folder,
                )
        raise


# ------------------------------------------------------------------
# Status file
# ------------------------------------------------------------------
def write_status(result: str, **details) -> None:
    """Record the latest run. Keeps the last successful run's details."""
    previous = cache_manager.read_json(config.STATUS_FILE)
    status = {
        "last_run_at": datetime.now().isoformat(timespec="seconds"),
        "last_result": result,
        "site_url": config.SITE_URL,
        "last_success_at": previous.get("last_success_at"),
        "rows": previous.get("rows"),
        "data_sha256": previous.get("data_sha256"),
    }
    status.update(details)
    if result in ("success", "unchanged", "partial"):
        status["last_success_at"] = status["last_run_at"]
    cache_manager.write_json_atomic(config.STATUS_FILE, status)


# ------------------------------------------------------------------
# Orchestration
# ------------------------------------------------------------------
def _log_changes(changes: Dict[str, List[str]]) -> None:
    for name in ("added", "removed", "changed"):
        urls = changes[name]
        logger.info("Pages %s: %d", name, len(urls))
        for url in urls[:10]:
            logger.info("    %s %s", name, url)
        if len(urls) > 10:
            logger.info("    ... and %d more", len(urls) - 10)


def _crawl_status(crawl: dict) -> dict:
    """The part of the crawl summary worth keeping in the status file."""
    return {
        "pages_discovered": crawl.get("discovered"),
        "pages_downloaded": crawl.get("downloaded_ok"),
        "pages_failed": len(crawl.get("failed", {})),
        "pages_gone": len(crawl.get("gone", {})),
        "failed_urls": dict(list(crawl.get("failed", {}).items())[:20]),
        "listing_failed": crawl.get("listing_failed", {}),
        "rendered_listings": crawl.get("rendered_listings", []),
    }


def _invalidate_redis() -> tuple:
    """Delete outdated cached CSV rows / records in Redis after publishing.

    Returns ``(keys_removed, redis_was_available, invalidation_detail)`` where
    ``invalidation_detail`` maps the invalidation pattern to the number of
    keys removed (for monitoring). Never raises: the app would ask for a new
    cache key anyway, because keys contain the CSV's modified-time and size;
    this only removes entries that are now useless. Embeddings are kept: they
    are keyed by a hash of the page text, so they can only ever be matched
    with identical text.
    """
    try:
        cache = redis_cache.get_cache()
        if not cache.available:
            logger.info("Redis is not available; nothing to invalidate (the app reads the new CSV directly).")
            return 0, False, {}
        detail = cache.invalidate_data_detail()
        removed = sum(detail.values())
        logger.info("Redis: removed %d outdated cache key(s): %s.", removed, detail or "none")
        return removed, True, detail
    except Exception as error:
        logger.warning("Redis invalidation failed (data is published): %s", error)
        return 0, False, {}


def _housekeeping() -> int:
    """Tidy old backups/embeddings. Must never turn a published run into a failure."""
    try:
        prune_backups()
        return cache_manager.prune_embedding_cache(config.CACHE_DIR)
    except Exception as error:
        logger.warning("Housekeeping failed (data is published): %s", error)
        return 0


def _refresh_locked(force: bool, dry_run: bool, allow_partial: bool = False) -> int:
    started = time.time()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    # Fresh staging folder (any leftover from a failed run is removed now).
    shutil.rmtree(config.STAGING_ROOT, ignore_errors=True)
    staging = config.STAGING_ROOT / stamp
    staging.mkdir(parents=True)

    crawl: dict = {}

    try:
        logger.info(
            "=== Refresh started (site=%s, dry_run=%s, force=%s, allow_partial=%s) ===",
            config.SITE_URL, dry_run, force, allow_partial,
        )

        live_urls = read_urls(config.DATA_FILE)

        # Step 2: crawl. The optional browser renderer reads JavaScript listings.
        with browser_renderer() as renderer:
            crawl = run_requests_scrape(staging, renderer)

        # Gate: only a COMPLETE crawl may publish (and so remove pages).
        problems = crawl_problems(crawl, live_urls)
        partial = False
        if problems:
            if not allow_partial:
                raise IncompleteCrawl("; ".join(problems), crawl)
            partial = True
            logger.warning(
                "Incomplete crawl accepted (--allow-partial): %s. "
                "Nothing will be deleted in this run.", problems,
            )

        restaurants = restaurants_to_scrape(staging)
        browser_csv = run_browser_scrape(staging, restaurants)
        search_csv = run_prepare(staging)
        carried = carry_forward_missing(search_csv, config.SEARCH_FILE) if partial else 0
        if carried:
            logger.warning("Kept %d existing page(s) that this partial crawl did not return.", carried)
        merge_report = run_browser_merge(search_csv, browser_csv)
        clean_csv = run_clean(search_csv, staging)

        new_df = pd.read_csv(clean_csv).fillna("")
        previous_rows = count_rows(config.DATA_FILE)
        problems = validate_dataset(new_df, previous_rows)
        if problems and not force:
            raise ValidationError("; ".join(problems))
        if problems:
            logger.warning("Validation problems ignored because of --force: %s", problems)

        new_hash = cache_manager.file_sha256(clean_csv)
        old_hash = cache_manager.file_sha256(config.DATA_FILE)
        browser_used = sum(
            1
            for r in merge_report
            if r["action"] == "replaced" or r.get("details_captured")
        )
        seconds = round(time.time() - started, 1)
        details = dict(browser_pages_used=browser_used, seconds=seconds, error=None, **_crawl_status(crawl))

        if dry_run:
            logger.info("Dry run OK: %d rows would be published. Nothing was changed.", len(new_df))
            shutil.rmtree(config.STAGING_ROOT, ignore_errors=True)
            return EXIT_OK

        if new_hash == old_hash:
            logger.info("No content changes (%d rows). Live files left untouched.", len(new_df))
            write_status("unchanged", rows=len(new_df), data_sha256=new_hash,
                         added=0, removed=0, changed=0, **details)
            cache_manager.prune_embedding_cache(config.CACHE_DIR)
            return EXIT_OK

        old_df = pd.read_csv(config.DATA_FILE).fillna("") if config.DATA_FILE.exists() else None
        changes = describe_changes(old_df, new_df)
        _log_changes(changes)

        backup_folder = backup_live_files(stamp)
        promoted = promote(staging, backup_folder)
        logger.info("Promoted %d file(s): %s", len(promoted), ", ".join(promoted))
        redis_removed, redis_up, redis_detail = _invalidate_redis()
        write_status(
            "partial" if partial else "success",
            rows=len(new_df), data_sha256=new_hash,
            added=len(changes["added"]), removed=len(changes["removed"]),
            changed=len(changes["changed"]),
            redis_available=redis_up, redis_keys_removed=redis_removed,
            redis_invalidation=redis_detail, **details,
        )
        removed_files = _housekeeping()

        logger.info(
            "Published %d rows (%d browser pages used). Files: %s. Old embeddings removed: %d.",
            len(new_df), browser_used, ", ".join(promoted), removed_files,
        )
        logger.info("Embeddings for the new content are rebuilt by the app on next load.")
        shutil.rmtree(config.STAGING_ROOT, ignore_errors=True)
        return EXIT_OK

    except IncompleteCrawl as error:
        logger.error(
            "Crawl INCOMPLETE; previous data kept and nothing deleted. Reason: %s", error
        )
        if not dry_run:
            write_status("incomplete", error=str(error)[:500],
                         seconds=round(time.time() - started, 1),
                         **_crawl_status(error.crawl or crawl))
        return EXIT_INCOMPLETE

    except Exception as error:
        logger.error("Refresh FAILED; previous data kept. Reason: %s", error)
        logger.debug("Traceback:\n%s", traceback.format_exc())
        if not dry_run:
            write_status("failed", error=str(error)[:500],
                         seconds=round(time.time() - started, 1),
                         **_crawl_status(crawl))
        return EXIT_FAILED


def run_refresh(force: bool = False, dry_run: bool = False, allow_partial: bool = False) -> int:
    """Run one refresh under the lock. Returns an exit code."""
    setup_logging()
    lock = cache_manager.RefreshLock(config.LOCK_FILE, config.LOCK_STALE_SECONDS)
    if not lock.acquire():
        logger.warning("Another refresh is already running. Exiting without doing anything.")
        return EXIT_LOCKED
    try:
        return _refresh_locked(force=force, dry_run=dry_run, allow_partial=allow_partial)
    finally:
        lock.release()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Refresh Livat search data.")
    parser.add_argument("--force", action="store_true",
                        help="publish even if the dataset shrank a lot")
    parser.add_argument("--dry-run", action="store_true",
                        help="run and validate everything but do not publish")
    parser.add_argument("--no-browser", action="store_true",
                        help="skip the optional Playwright step this run")
    parser.add_argument("--allow-partial", action="store_true",
                        help="if some downloads failed, still publish new and changed "
                             "pages (existing pages are kept; nothing is deleted)")
    args = parser.parse_args(argv)

    if args.no_browser:
        config.ENABLE_BROWSER_SCRAPING = False
    return run_refresh(force=args.force, dry_run=args.dry_run, allow_partial=args.allow_partial)


if __name__ == "__main__":
    sys.exit(main())
