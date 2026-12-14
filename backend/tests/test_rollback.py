"""Item 9: a failed refresh must restore the previous complete set of CSV files."""

import unittest
from unittest import mock

import pandas as pd

from tests.support import make_rows
from tests.test_pipeline import PipelineBase
import cache_manager
import config
import refresh_pipeline as rp

REAL_REPLACE = cache_manager.atomic_replace


def snapshot():
    return {p.name: p.read_bytes() for p in config.PROMOTED_FILES if p.exists()}


def failing_for(names, only_staged=True):
    """An atomic_replace that always fails for the given live files (a locked file)."""
    def replace(source, target):
        if target.name in names and (not only_staged or "staging" in str(source)):
            raise PermissionError(f"{target.name} is locked (simulated)")
        return REAL_REPLACE(source, target)
    return replace


class RollbackTests(PipelineBase):
    def publish_v1_then_prepare_v2(self):
        self.browser_rows = pd.DataFrame({
            "title": ["R1"], "url": [self.site["restaurants"].url.iloc[0]], "page_title": ["R1"],
            "status_code": [200], "content": ["Full restaurant text from the browser, long and detailed enough to win. " * 3]})
        self.assertEqual(rp.run_refresh(), rp.EXIT_OK)
        self.v1 = snapshot()
        self.site["shops"] = pd.concat([self.site["shops"], make_rows(1, "NewShop")], ignore_index=True)
        self.browser_rows = self.browser_rows.assign(content="Changed browser text for the restaurant page, still long and detailed. " * 3)

    def test_failure_in_the_middle_restores_every_file(self):
        self.publish_v1_then_prepare_v2()
        victim = config.SHOP_PAGES_FILE.name           # 3rd of 6 promoted files
        with mock.patch.object(cache_manager, "atomic_replace", failing_for({victim})), \
                mock.patch.object(cache_manager.time, "sleep"):
            self.assertEqual(rp.run_refresh(), rp.EXIT_FAILED)
        self.assertEqual(snapshot(), self.v1)            # byte-for-byte the previous release
        self.assertEqual(self.status()["last_result"], "failed")
        self.assertFalse(config.LOCK_FILE.exists())

    def test_failure_on_the_very_last_file_the_one_the_app_reads(self):
        self.publish_v1_then_prepare_v2()
        with mock.patch.object(cache_manager, "atomic_replace", failing_for({config.DATA_FILE.name})), \
                mock.patch.object(cache_manager.time, "sleep"):
            self.assertEqual(rp.run_refresh(), rp.EXIT_FAILED)
        self.assertEqual(snapshot(), self.v1)

    def test_failure_on_the_first_file(self):
        self.publish_v1_then_prepare_v2()
        with mock.patch.object(cache_manager, "atomic_replace", failing_for({config.MAIN_PAGES_FILE.name})), \
                mock.patch.object(cache_manager.time, "sleep"):
            self.assertEqual(rp.run_refresh(), rp.EXIT_FAILED)
        self.assertEqual(snapshot(), self.v1)

    def test_first_ever_release_that_fails_leaves_no_half_published_files(self):
        self.browser_rows = None
        with mock.patch.object(cache_manager, "atomic_replace", failing_for({config.DATA_FILE.name})), \
                mock.patch.object(cache_manager.time, "sleep"):
            self.assertEqual(rp.run_refresh(), rp.EXIT_FAILED)
        self.assertEqual(snapshot(), {})                 # files that did not exist are removed again
        self.assertFalse(config.DATA_FILE.exists())

    def test_rollback_keeps_going_when_one_restore_also_fails(self):
        self.publish_v1_then_prepare_v2()
        stuck = config.MAIN_PAGES_FILE.name

        def replace(source, target):
            if target.name == config.DATA_FILE.name and "staging" in str(source):
                raise PermissionError("locked")
            if target.name == stuck and "backup" in str(source):
                raise PermissionError("cannot restore this one")
            return REAL_REPLACE(source, target)

        with mock.patch.object(cache_manager, "atomic_replace", replace), \
                mock.patch.object(cache_manager.time, "sleep"), \
                self.assertLogs("refresh", level="CRITICAL") as logs:
            self.assertEqual(rp.run_refresh(), rp.EXIT_FAILED)
        after = snapshot()
        for name, data in self.v1.items():
            if name != stuck:
                self.assertEqual(after[name], data, name)       # every other file restored
        self.assertIn(stuck, " ".join(logs.output))             # and the problem is reported by name

    def test_failed_promotion_does_not_touch_redis(self):
        self.publish_v1_then_prepare_v2()
        self.p.redis.set_json("data:sig:1:1", {"rows": []})
        with mock.patch.object(cache_manager, "atomic_replace", failing_for({config.DATA_FILE.name})), \
                mock.patch.object(cache_manager.time, "sleep"):
            rp.run_refresh()
        self.assertIsNotNone(self.p.redis.get_json("data:sig:1:1"))

    def test_a_busy_file_that_frees_up_in_time_does_not_fail_the_refresh(self):
        """Windows: the app has the CSV open for a moment; the swap is retried."""
        self.publish_v1_then_prepare_v2()
        calls = {"n": 0}
        real = cache_manager.os.replace

        def busy_once(a, b):
            if str(b).endswith(config.DATA_FILE.name) and str(a).endswith(".tmp"):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise PermissionError("in use (simulated)")
            return real(a, b)

        with mock.patch.object(cache_manager.os, "replace", busy_once), \
                mock.patch.object(cache_manager.time, "sleep"):
            self.assertEqual(rp.run_refresh(), rp.EXIT_OK)
        self.assertEqual(calls["n"], 2)
        self.assertIn("Newshop", " ".join(self.live().title))

    def test_cleanup_failure_after_publishing_is_not_reported_as_a_failed_refresh(self):
        self.publish_v1_then_prepare_v2()
        with mock.patch.object(rp, "prune_backups", side_effect=OSError("disk problem")):
            self.assertEqual(rp.run_refresh(), rp.EXIT_OK)
        self.assertEqual(self.status()["last_result"], "success")
        self.assertIn("Newshop", " ".join(self.live().title))

    def test_scraper_crash_validation_failure_and_clean_crash_all_keep_live_data(self):
        self.publish_v1_then_prepare_v2()
        scenarios = {
            "scraper crash": lambda: setattr(self, "site", RuntimeError("boom")),
            "too few rows": lambda: setattr(self, "site", {
                "main": make_rows(2, "M"), "restaurants": self.site["restaurants"], "shops": self.site["shops"].head(0)}),
        }
        for name, arrange in scenarios.items():
            with self.subTest(name):
                good_site = self.site
                arrange()
                self.assertIn(rp.run_refresh(), (rp.EXIT_FAILED, rp.EXIT_INCOMPLETE))
                self.assertEqual(snapshot(), self.v1)
                self.site = good_site
        with mock.patch.object(rp, "run_clean", side_effect=RuntimeError("clean crashed")):
            self.assertEqual(rp.run_refresh(), rp.EXIT_FAILED)
        self.assertEqual(snapshot(), self.v1)


if __name__ == "__main__":
    unittest.main()
