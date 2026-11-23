"""Item 4/9: crawl tracking, partial network failures, deleted and changed pages.

All of these run the REAL scrape.py and the REAL pipeline against the fake
website in tests/local_site.py (no internet).
"""

import unittest

import pandas as pd

from tests.local_site import SITE, LocalSiteCase
from tests.support import TempProject
import cache_manager
import config
import refresh_pipeline as rp
import scrape

STAT = lambda: cache_manager.file_signature(config.DATA_FILE)


class CrawlReportTests(LocalSiteCase):
    def test_report_counts_discovered_downloaded_and_failed_pages(self):
        SITE.fail["/shop3"] = "500"
        SITE.fail["/shop5"] = "drop"
        summary = scrape.main()
        self.assertEqual(summary["discovered"], 4 + 1 + 12)
        self.assertEqual(summary["downloaded_ok"], 4 + 1 + 10)
        self.assertEqual(sorted(u.rsplit("/", 1)[-1] for u in summary["failed"]), ["shop3", "shop5"])
        self.assertFalse(summary["is_complete"])
        self.assertEqual(summary["by_section"], {"main": 4, "restaurants": 1, "shops": 12})

    def test_complete_crawl_is_reported_complete(self):
        summary = scrape.main()
        self.assertTrue(summary["is_complete"])
        self.assertEqual(summary["failed"], {})
        self.assertEqual(summary["listing_failed"], {})

    def test_404_is_gone_not_a_network_failure(self):
        SITE.fail["/shop3"] = "404"
        summary = scrape.main()
        self.assertEqual(len(summary["gone"]), 1)
        self.assertEqual(summary["failed"], {})
        self.assertTrue(summary["is_complete"])

    def test_listing_page_failure_makes_the_crawl_incomplete(self):
        SITE.fail["/site/shops"] = "500"
        summary = scrape.main()
        self.assertFalse(summary["is_complete"])
        self.assertIn(self.url("shops", "").rstrip("/"), summary["listing_failed"])


class FirstRunTests(LocalSiteCase):
    def test_complete_crawl_publishes_everything(self):
        self.assertEqual(self.refresh(), rp.EXIT_OK)
        self.assertEqual(len(self.live()), 4 + 1 + 12)
        st = self.status()
        self.assertEqual(st["last_result"], "success")
        self.assertEqual((st["pages_discovered"], st["pages_downloaded"], st["pages_failed"]), (17, 17, 0))
        self.assertEqual(st["added"], 17)

    def test_incomplete_first_crawl_publishes_nothing(self):
        SITE.fail["/shop3"] = "500"
        self.assertEqual(self.refresh(), rp.EXIT_INCOMPLETE)
        self.assertFalse(config.DATA_FILE.exists())
        self.assertFalse(config.SEARCH_FILE.exists())


class ChangedContentTests(LocalSiteCase):
    def test_changed_page_text_is_published_and_cache_key_changes(self):
        self.refresh()
        before = STAT()
        SITE.text["shop2"] = "Shop 2 now sells brand new rainbow umbrellas and parasols."
        self.assertEqual(self.refresh(), rp.EXIT_OK)
        self.assertNotEqual(STAT(), before)                    # the app's cache key changes
        self.assertIn("rainbow umbrellas", self.content_of("shops", "shop2"))
        st = self.status()
        self.assertEqual((st["changed"], st["added"], st["removed"]), (1, 0, 0))
        self.assertTrue(any(config.BACKUP_DIR.iterdir()))      # previous version backed up

    def test_nothing_changed_leaves_files_untouched(self):
        self.refresh()
        before, data = STAT(), self.live_bytes()
        self.assertEqual(self.refresh(), rp.EXIT_OK)
        self.assertEqual(STAT(), before)
        self.assertEqual(self.live_bytes(), data)
        self.assertEqual(self.status()["last_result"], "unchanged")


class DeletedPageTests(LocalSiteCase):
    def test_page_removed_from_the_site_is_removed_after_a_COMPLETE_crawl(self):
        self.refresh()
        SITE.shops.remove("shop4")
        self.assertEqual(self.refresh(), rp.EXIT_OK)
        self.assertNotIn(self.url("shops", "shop4"), self.live().url.tolist())
        self.assertEqual(len(self.live()), 4 + 1 + 11)
        st = self.status()
        self.assertEqual(st["removed"], 1)
        old = pd.read_csv(sorted(config.BACKUP_DIR.iterdir())[-1] / config.DATA_FILE.name)
        self.assertIn(self.url("shops", "shop4"), old.url.tolist())     # still in the backup

    def test_restaurant_removed_from_the_site_is_removed(self):
        SITE.restaurants = ["costa-coffee", "wagamama"]
        self.refresh()
        self.assertIn(self.url("eat-and-drink", "wagamama"), self.live().url.tolist())
        SITE.restaurants = ["costa-coffee"]
        self.assertEqual(self.refresh(), rp.EXIT_OK)
        self.assertNotIn(self.url("eat-and-drink", "wagamama"), self.live().url.tolist())

    def test_page_that_answers_404_is_dropped_after_a_complete_crawl(self):
        self.refresh()
        SITE.fail["/shop4"] = "404"        # still linked, but the server says it is gone
        self.assertEqual(self.refresh(), rp.EXIT_OK)
        self.assertNotIn(self.url("shops", "shop4"), self.live().url.tolist())
        self.assertEqual(self.status()["pages_gone"], 1)


class PartialNetworkFailureTests(LocalSiteCase):
    """A temporary network problem must NEVER delete or replace pages."""

    def setUp(self):
        super().setUp()
        self.assertEqual(self.refresh(), rp.EXIT_OK)
        self.good = self.live_bytes()
        self.good_sig = STAT()

    def assert_nothing_published(self, expected_code=rp.EXIT_INCOMPLETE):
        self.assertEqual(self.live_bytes(), self.good)
        self.assertEqual(STAT(), self.good_sig)
        self.assertEqual(self.status()["last_result"], "incomplete")
        self.assertFalse(config.LOCK_FILE.exists())

    def test_one_shop_returns_a_server_error(self):
        SITE.fail["/shop3"] = "500"
        SITE.text["shop7"] = "Shop 7 changed its text while shop 3 was failing today."
        self.assertEqual(self.refresh(), rp.EXIT_INCOMPLETE)
        self.assert_nothing_published()
        self.assertIn(self.url("shops", "shop3"), self.live().url.tolist())    # not deleted
        self.assertNotIn("changed its text", self.content_of("shops", "shop7"))  # no half update
        self.assertIn("shop3", " ".join(self.status()["failed_urls"]))

    def test_connection_dropped_for_one_page(self):
        SITE.fail["/shop5"] = "drop"
        self.assertEqual(self.refresh(), rp.EXIT_INCOMPLETE)
        self.assert_nothing_published()

    def test_several_pages_fail_at_once(self):
        for slug in ("shop1", "shop2", "about"):
            SITE.fail["/" + slug] = "500"
        self.assertEqual(self.refresh(), rp.EXIT_INCOMPLETE)
        self.assert_nothing_published()
        self.assertEqual(self.status()["pages_failed"], 3)

    def test_listing_page_fails_so_missing_shops_are_not_treated_as_deleted(self):
        SITE.fail["/site/shops"] = "500"
        self.assertEqual(self.refresh(), rp.EXIT_INCOMPLETE)
        self.assert_nothing_published()
        self.assertEqual(len(self.live()), 17)

    def test_home_page_fails(self):
        SITE.fail["/site"] = "500"
        self.assertEqual(self.refresh(), rp.EXIT_INCOMPLETE)
        self.assert_nothing_published()

    def test_total_outage(self):
        SITE.fail["/site"] = "drop"
        for slug in ["shops", "eat-and-drink", "about"] + SITE.shops + SITE.restaurants:
            SITE.fail["/" + slug] = "drop"
        self.assertEqual(self.refresh(), rp.EXIT_INCOMPLETE)
        self.assert_nothing_published()

    def test_restaurant_listing_suddenly_empty_is_suspicious_not_a_mass_deletion(self):
        SITE.listing_mode = "js"           # listings render no links without a browser
        self.assertEqual(self.refresh(), rp.EXIT_INCOMPLETE)
        self.assert_nothing_published()
        self.assertIn("no shop pages were found", self.status()["error"])

    def test_recovery_on_the_next_run_publishes_the_changes_and_deletions(self):
        SITE.fail["/shop3"] = "500"
        SITE.shops.remove("shop9")                         # a real deletion at the same time
        SITE.text["shop7"] = "Shop 7 changed its text while shop 3 was failing today."
        self.assertEqual(self.refresh(), rp.EXIT_INCOMPLETE)
        self.assertIn(self.url("shops", "shop9"), self.live().url.tolist())    # kept for now
        SITE.fail.clear()                                   # network is back
        self.assertEqual(self.refresh(), rp.EXIT_OK)
        self.assertNotIn(self.url("shops", "shop9"), self.live().url.tolist())  # now it is removed
        self.assertIn("changed its text", self.content_of("shops", "shop7"))
        self.assertEqual(self.status()["last_result"], "success")

    def test_dry_run_with_failures_changes_nothing_and_writes_no_status(self):
        SITE.fail["/shop3"] = "500"
        before = self.status()
        self.assertEqual(self.refresh(dry_run=True), rp.EXIT_INCOMPLETE)
        self.assertEqual(self.live_bytes(), self.good)
        self.assertEqual(self.status(), before)


class AllowPartialTests(LocalSiteCase):
    """--allow-partial: publish what we have, but never delete anything."""

    def setUp(self):
        super().setUp()
        self.refresh()

    def test_changed_page_is_published_failed_page_is_kept_nothing_is_deleted(self):
        SITE.fail["/shop3"] = "500"
        SITE.shops.remove("shop9")                         # looks deleted, but cannot be trusted
        SITE.text["shop7"] = "Shop 7 changed its text during a partial crawl today."
        self.assertEqual(self.refresh(allow_partial=True), rp.EXIT_OK)
        urls = self.live().url.tolist()
        self.assertIn(self.url("shops", "shop3"), urls)    # failed download -> old copy kept
        self.assertIn(self.url("shops", "shop9"), urls)    # not deleted in a partial run
        self.assertIn("changed its text", self.content_of("shops", "shop7"))   # but updated
        self.assertEqual(self.status()["last_result"], "partial")
        self.assertEqual(len(self.live()), 17)

    def test_without_the_flag_the_same_situation_publishes_nothing(self):
        SITE.fail["/shop3"] = "500"
        self.assertEqual(self.refresh(), rp.EXIT_INCOMPLETE)


class HelperTests(unittest.TestCase):
    def test_describe_changes(self):
        old = pd.DataFrame({"url": ["a", "b", "c"], "title": ["A", "B", "C"], "content": ["1", "2", "3"]})
        new = pd.DataFrame({"url": ["b", "c", "d"], "title": ["B", "C", "D"], "content": ["2", "CHANGED", "4"]})
        self.assertEqual(rp.describe_changes(old, new),
                         {"added": ["d"], "removed": ["a"], "changed": ["c"]})

    def test_describe_changes_without_a_previous_dataset(self):
        new = pd.DataFrame({"url": ["x", "y"], "title": ["X", "Y"], "content": ["1", "2"]})
        self.assertEqual(rp.describe_changes(None, new)["added"], ["x", "y"])

    def test_crawl_problems_is_empty_for_a_clean_crawl(self):
        crawl = {"listing_failed": {}, "failed": {}, "by_section": {"restaurants": 2, "shops": 5}}
        self.assertEqual(rp.crawl_problems(crawl, set()), [])

    def test_crawl_problems_names_each_reason(self):
        crawl = {"listing_failed": {"https://x/shops": "HTTP 500"},
                 "failed": {"https://x/shops/a": "timeout"},
                 "by_section": {"restaurants": 0, "shops": 0}}
        live = {f"{scrape.BASE_URL}/eat-and-drink/costa", f"{scrape.BASE_URL}/shops/zara"}
        text = " | ".join(rp.crawl_problems(crawl, live))
        for expected in ("listing page could not be read", "1 page download(s) failed",
                         "no restaurant pages were found", "no shop pages were found"):
            self.assertIn(expected, text)

    def test_carry_forward_adds_only_missing_urls(self):
        p = TempProject()
        try:
            cols = ["title", "url", "content", "content_status"]
            pd.DataFrame([["N", "u1", "new text for page one", "Available"]], columns=cols).to_csv(p.root / "new.csv", index=False)
            pd.DataFrame([["O", "u1", "old text", "Available"], ["P", "u2", "page two", "Available"]], columns=cols).to_csv(p.root / "old.csv", index=False)
            self.assertEqual(rp.carry_forward_missing(p.root / "new.csv", p.root / "old.csv"), 1)
            merged = pd.read_csv(p.root / "new.csv")
            self.assertEqual(sorted(merged.url), ["u1", "u2"])
            self.assertEqual(merged[merged.url == "u1"].content.iloc[0], "new text for page one")
        finally:
            p.cleanup()


if __name__ == "__main__":
    unittest.main()
