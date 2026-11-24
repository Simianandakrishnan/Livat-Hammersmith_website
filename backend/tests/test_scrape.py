"""Unit tests for scrape.py additions: retry setup and unchanged-output detection.

All tests are offline and use temporary files; nothing touches the real site
or the live project CSVs.
"""

import time
import unittest
from unittest import mock

import pandas as pd

from tests.support import TempProject
import config
import scrape


class InstallRetriesTests(unittest.TestCase):
    def test_install_retries_mounts_a_retry_adapter_on_the_session(self):
        session = scrape.requests.Session()
        try:
            scrape.install_retries(session)
            adapter = session.get_adapter("https://preprod.livli.com")
            retry = adapter.max_retries
            self.assertEqual(retry.total, config.HTTP_RETRIES)
            self.assertEqual(
                tuple(retry.status_forcelist or ()),
                (429, 500, 502, 503, 504),
            )
        finally:
            session.close()

    def test_scrape_main_installs_retries(self):
        p = TempProject()
        try:
            with mock.patch.object(scrape, "install_retries") as install:
                with mock.patch.object(
                    scrape, "BASE_URL", "http://127.0.0.1:9/site"
                ), mock.patch.object(
                    scrape, "MAIN_OUTPUT", p.root / "m.csv"
                ), mock.patch.object(
                    scrape, "RESTAURANT_OUTPUT", p.root / "r.csv"
                ), mock.patch.object(
                    scrape, "SHOP_OUTPUT", p.root / "s.csv"
                ):
                    scrape.main()
            install.assert_called_once()
        finally:
            p.cleanup()


class FileMatchesDfTests(unittest.TestCase):
    """``scrape._file_matches_df``: skip-write detection for scrape_pages."""

    def setUp(self):
        self.p = TempProject()

    def tearDown(self):
        self.p.cleanup()

    def _df(self):
        return pd.DataFrame(
            {
                "title": ["A", "B"],
                "url": [
                    "https://preprod.livli.com/hammersmith/en/a",
                    "https://preprod.livli.com/hammersmith/en/b",
                ],
                "content": ["alpha text", "beta text"],
            }
        )

    def test_missing_file_is_not_a_match(self):
        self.assertFalse(scrape._file_matches_df(self._df(), self.p.root / "x.csv"))

    def test_matching_file_is_a_match(self):
        path = self.p.root / "x.csv"
        df = self._df()
        df.to_csv(path, index=False)
        self.assertTrue(scrape._file_matches_df(df, path))

    def test_different_content_is_not_a_match(self):
        path = self.p.root / "x.csv"
        df = self._df()
        df.to_csv(path, index=False)
        changed = df.copy()
        changed.loc[0, "content"] = "different text"
        self.assertFalse(scrape._file_matches_df(changed, path))

    def test_damaged_file_is_not_a_match(self):
        path = self.p.root / "x.csv"
        path.write_text("title,url,content\njust,one,line\nnot,csv,really")
        self.assertFalse(scrape._file_matches_df(self._df(), path))


class ScrapePagesRewriteTests(unittest.TestCase):
    def setUp(self):
        self.p = TempProject()

    def tearDown(self):
        self.p.cleanup()

    def _spy_on_to_csv(self, calls):
        """Patch DataFrame.to_csv with a spy (a plain function, so it keeps
        the method's descriptor binding on instances)."""
        real_to_csv = pd.DataFrame.to_csv

        def spy_to_csv(df_self, *args, **kwargs):
            calls.append((args, kwargs))
            return real_to_csv(df_self, *args, **kwargs)

        return mock.patch.object(pd.DataFrame, "to_csv", spy_to_csv)

    def test_scrape_pages_does_not_rewrite_identical_output(self):
        record = {
            "title": "A",
            "url": "https://preprod.livli.com/hammersmith/en/a",
            "content": "alpha text for the page",
        }
        out = self.p.root / "out.csv"
        calls = []
        with mock.patch.object(scrape, "scrape_page", return_value=record):
            with self._spy_on_to_csv(calls):
                scrape.scrape_pages([record["url"]], out, "S")
                self.assertEqual(len(calls), 1)
                first_bytes = out.read_bytes()
                time.sleep(0.05)
                scrape.scrape_pages([record["url"]], out, "S")
                self.assertEqual(len(calls), 1)            # second run skipped the write
                self.assertEqual(out.read_bytes(), first_bytes)

    def test_scrape_pages_rewrites_when_content_changed(self):
        record = {
            "title": "A",
            "url": "https://preprod.livli.com/hammersmith/en/a",
            "content": "alpha text for the page",
        }
        out = self.p.root / "out.csv"
        with mock.patch.object(scrape, "scrape_page", return_value=record):
            scrape.scrape_pages([record["url"]], out, "S")
            record["content"] = "changed text for the page"
            calls = []
            with self._spy_on_to_csv(calls):
                scrape.scrape_pages([record["url"]], out, "S")
                self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
