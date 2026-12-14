"""Integration tests: the whole refresh flow with fake scrapers (no network).

The real prepare_search_data.py, merge_browser_data.py, clean_browser_data.py,
validation, backup, promotion and locking code all run for real. Only the two
steps that touch the internet are replaced.
"""

import json
import unittest
from unittest import mock

import pandas as pd

from tests.support import BASE, TempProject, crawl_summary, make_rows, synthetic_site, write_site
import cache_manager
import config
import refresh_pipeline as rp

COSTA = f"{BASE}/eat-and-drink/costa-coffee"
BROWSER_COSTA = "Costa Coffee Hammersmith serves coffee, tea, pastries and sandwiches all day long."


class PipelineBase(unittest.TestCase):
    def setUp(self):
        self.p = TempProject()
        self.site = synthetic_site()
        self.browser_rows = None  # None -> Playwright "fails"
        self.failed_pages = {}    # url -> reason, reported like a real crawl would

        def fake_requests(staging, renderer=None):
            if isinstance(self.site, Exception):
                raise self.site
            write_site(self.site, staging)
            return crawl_summary(self.site, self.failed_pages)

        def fake_browser(staging, restaurants=None):
            if self.browser_rows is None:
                return None
            target = staging / config.BROWSER_RESTAURANT_FILE.name
            self.browser_rows.to_csv(target, index=False)
            return target

        self.patches = [
            mock.patch.object(rp, "run_requests_scrape", fake_requests),
            mock.patch.object(rp, "run_browser_scrape", fake_browser),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        self.p.cleanup()

    def live(self):
        return pd.read_csv(config.DATA_FILE).fillna("")

    def status(self):
        return json.loads(config.STATUS_FILE.read_text(encoding="utf-8"))


class SuccessAndChange(PipelineBase):
    def test_first_run_publishes_all_files_and_status(self):
        self.assertEqual(rp.run_refresh(), rp.EXIT_OK)
        self.assertTrue(config.DATA_FILE.exists())
        self.assertTrue(config.SEARCH_FILE.exists())
        self.assertEqual(len(self.live()), 4 + 2 + 12)
        status = self.status()
        self.assertEqual(status["last_result"], "success")
        self.assertEqual(status["rows"], 18)
        self.assertFalse(config.LOCK_FILE.exists())
        self.assertEqual(list(self.p.root.glob("*.tmp")), [])

    def test_unchanged_site_leaves_live_file_untouched(self):
        rp.run_refresh()
        before = cache_manager.file_signature(config.DATA_FILE)
        self.assertEqual(rp.run_refresh(), rp.EXIT_OK)
        self.assertEqual(before, cache_manager.file_signature(config.DATA_FILE))
        self.assertEqual(self.status()["last_result"], "unchanged")

    def test_changed_content_updates_csv_and_signature_and_makes_backup(self):
        rp.run_refresh()
        old_signature = cache_manager.file_signature(config.DATA_FILE)
        self.site["shops"].loc[0, "content"] = "A completely new description for this shop today."
        self.assertEqual(rp.run_refresh(), rp.EXIT_OK)
        self.assertNotEqual(old_signature, cache_manager.file_signature(config.DATA_FILE))
        self.assertIn("completely new", self.live().loc[self.live().title == "Shop 0", "content"].iloc[0])
        self.assertTrue(any(config.BACKUP_DIR.iterdir()))

    def test_dry_run_changes_nothing(self):
        self.assertEqual(rp.run_refresh(dry_run=True), rp.EXIT_OK)
        self.assertFalse(config.DATA_FILE.exists())
        self.assertFalse(config.STATUS_FILE.exists())
        self.assertFalse(config.STAGING_ROOT.exists())  # nothing left behind


class InvalidationMonitoringTests(PipelineBase):
    def test_invalidation_detail_is_returned_by_the_pipeline_step(self):
        self.assertEqual(rp.run_refresh(), rp.EXIT_OK)
        self.p.redis.set_json("data:sig:9:9", 1)
        self.p.redis.set_json("records:x", 1)
        removed, available, detail = rp._invalidate_redis()
        self.assertTrue(available)
        self.assertEqual(removed, 2)
        self.assertEqual(detail, {"data:sig:*": 1, "records:*": 1})

    def test_status_file_includes_the_redis_invalidation_detail(self):
        self.assertEqual(rp.run_refresh(), rp.EXIT_OK)
        status = self.status()
        self.assertIsInstance(status.get("redis_invalidation"), dict)
        self.assertIn("redis_available", status)
        self.assertIn("redis_keys_removed", status)


class FailureHandling(PipelineBase):
    def publish_good_data(self):
        rp.run_refresh()
        self.good_bytes = config.DATA_FILE.read_bytes()

    def assert_old_data_kept(self):
        self.assertEqual(config.DATA_FILE.read_bytes(), self.good_bytes)
        self.assertEqual(self.status()["last_result"], "failed")
        self.assertEqual(self.status()["rows"], 18)  # last good run remembered
        self.assertFalse(config.LOCK_FILE.exists())

    def test_scraper_crash_keeps_previous_csv(self):
        self.publish_good_data()
        self.site = ConnectionError("network down")
        self.assertEqual(rp.run_refresh(), rp.EXIT_FAILED)
        self.assert_old_data_kept()

    def test_empty_scrape_never_replaces_good_csv(self):
        self.publish_good_data()
        empty = make_rows(0)
        self.site = {"main": empty, "restaurants": empty, "shops": empty}
        # Listings that suddenly show nothing are treated as an incomplete crawl.
        self.assertEqual(rp.run_refresh(), rp.EXIT_INCOMPLETE)
        self.assertEqual(config.DATA_FILE.read_bytes(), self.good_bytes)
        self.assertEqual(self.status()["last_result"], "incomplete")
        self.assertEqual(self.status()["rows"], 18)

    def test_big_shrink_is_rejected_then_allowed_with_force(self):
        self.publish_good_data()
        self.site["shops"] = make_rows(1)   # 18 rows -> 7 rows
        self.assertEqual(rp.run_refresh(), rp.EXIT_FAILED)
        self.assert_old_data_kept()
        self.assertEqual(rp.run_refresh(force=True), rp.EXIT_OK)
        self.assertEqual(len(self.live()), 7)

    def test_failure_on_very_first_run_leaves_no_live_file(self):
        self.site = TimeoutError("boom")
        self.assertEqual(rp.run_refresh(), rp.EXIT_FAILED)
        self.assertFalse(config.DATA_FILE.exists())

    def test_promotion_error_rolls_back_every_file(self):
        self.publish_good_data()
        old_search = config.SEARCH_FILE.read_bytes()
        self.site["shops"].loc[0, "content"] = "Changed text so a new version must be published."
        real = cache_manager.atomic_replace

        def flaky(source, target):
            if target == config.DATA_FILE and source.parent == config.STAGING_ROOT / source.parent.name:
                raise OSError("disk full")
            return real(source, target)

        with mock.patch.object(cache_manager, "atomic_replace", flaky):
            self.assertEqual(rp.run_refresh(), rp.EXIT_FAILED)
        self.assertEqual(config.DATA_FILE.read_bytes(), self.good_bytes)
        self.assertEqual(config.SEARCH_FILE.read_bytes(), old_search)

    def test_second_run_while_locked_exits_without_touching_data(self):
        self.publish_good_data()
        lock = cache_manager.RefreshLock(config.LOCK_FILE, 3600)
        self.assertTrue(lock.acquire())
        try:
            self.assertEqual(rp.run_refresh(), rp.EXIT_LOCKED)
        finally:
            lock.release()
        self.assertEqual(config.DATA_FILE.read_bytes(), self.good_bytes)


class BrowserStep(PipelineBase):
    def costa(self):
        df = self.live()
        return df[df.url == COSTA].iloc[0]

    def browser_df(self, content, status=200):
        return pd.DataFrame({"title": ["Costa Coffee"], "url": [COSTA], "page_title": ["x"],
                             "status_code": [status], "content": [content]})

    def test_browser_failure_falls_back_to_requests_data(self):
        self.browser_rows = None
        self.assertEqual(rp.run_refresh(), rp.EXIT_OK)
        self.assertIn("costa.co.uk", self.costa()["content"])
        self.assertEqual(self.costa()["content_status"], "Needs content verification")
        self.assertFalse(config.BROWSER_RESTAURANT_FILE.exists())

    def test_valid_better_browser_content_is_used_and_unflagged(self):
        self.browser_rows = self.browser_df(BROWSER_COSTA)
        self.assertEqual(rp.run_refresh(), rp.EXIT_OK)
        self.assertEqual(self.costa()["content"], BROWSER_COSTA)
        self.assertEqual(self.costa()["content_status"], "Available")
        self.assertEqual(self.status()["browser_pages_used"], 1)

    def test_browser_details_publish_without_replacing_longer_search_content(self):
        requests_text = BROWSER_COSTA + " " + (
            "Request-side business description. " * 8
        )
        browser_text = (
            "Costa Coffee Monday - Saturday: 06:30 AM - 09:30 PM "
            "Sunday: 08:00 AM - 06:00 PM Floor 0 020 1234 5678 "
            "www.costa.co.uk"
        )
        self.site["restaurants"].loc[0, "content"] = requests_text
        self.browser_rows = self.browser_df(browser_text)

        self.assertEqual(rp.run_refresh(), rp.EXIT_OK)

        row = self.costa()
        self.assertEqual(row["content"], requests_text)
        self.assertEqual(row["business_detail_content"], browser_text)
        self.assertEqual(self.status()["browser_pages_used"], 1)

    def test_invalid_browser_content_is_ignored(self):
        self.browser_rows = self.browser_df("The page you're looking for is gone. Please go back home.")
        self.assertEqual(rp.run_refresh(), rp.EXIT_OK)
        self.assertIn("costa.co.uk", self.costa()["content"])
        self.assertEqual(self.status()["browser_pages_used"], 0)

    def test_browser_http_error_is_ignored(self):
        self.browser_rows = self.browser_df(BROWSER_COSTA, status=500)
        self.assertEqual(rp.run_refresh(), rp.EXIT_OK)
        self.assertIn("costa.co.uk", self.costa()["content"])


class BrowserStepFailsSafely(unittest.TestCase):
    """run_browser_scrape itself (not the fake) must never raise."""

    def setUp(self):
        self.p = TempProject()

    def tearDown(self):
        self.p.cleanup()

    def test_disabled_by_config(self):
        config.ENABLE_BROWSER_SCRAPING = False
        self.assertIsNone(rp.run_browser_scrape(self.p.root))

    def test_missing_playwright_or_crash_returns_none(self):
        config.ENABLE_BROWSER_SCRAPING = True
        with mock.patch.dict("sys.modules", {"scrape_with_browser": None}):  # forces ImportError
            self.assertIsNone(rp.run_browser_scrape(self.p.root))

    def test_crash_inside_browser_main_returns_none(self):
        config.ENABLE_BROWSER_SCRAPING = True
        fake = mock.MagicMock()
        fake.OUTPUT_FILE = None
        fake.main.side_effect = RuntimeError("chromium missing")
        with mock.patch.dict("sys.modules", {"scrape_with_browser": fake}):
            self.assertIsNone(rp.run_browser_scrape(self.p.root))


if __name__ == "__main__":
    unittest.main()
