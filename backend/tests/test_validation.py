import unittest
from pathlib import Path

import pandas as pd

from tests.support import BASE, PROJECT, make_rows
import refresh_pipeline as rp


class ValidationTests(unittest.TestCase):
    def test_good_data_passes(self):
        self.assertEqual(rp.validate_dataset(make_rows(20), previous_rows=20), [])

    def test_empty_dataset_fails(self):
        problems = rp.validate_dataset(make_rows(0), previous_rows=20)
        self.assertTrue(problems)

    def test_missing_columns_fail(self):
        problems = rp.validate_dataset(pd.DataFrame({"title": ["x"]}))
        self.assertIn("missing columns", problems[0])

    def test_shrunk_dataset_fails(self):
        problems = rp.validate_dataset(make_rows(12), previous_rows=40)
        self.assertTrue(any("shrank" in p for p in problems))

    def test_duplicate_urls_fail(self):
        df = make_rows(12)
        df.loc[1, "url"] = df.loc[0, "url"]
        self.assertTrue(any("duplicate" in p for p in rp.validate_dataset(df)))

    def test_foreign_domain_fails(self):
        df = make_rows(12)
        df.loc[0, "url"] = "https://evil.example.com/x"
        self.assertTrue(any("outside" in p for p in rp.validate_dataset(df)))

    def test_mostly_empty_content_fails(self):
        df = make_rows(12)
        df["content"] = ""
        self.assertTrue(any("real content" in p for p in rp.validate_dataset(df)))

    def test_missing_titles_fail(self):
        df = make_rows(12)
        df["title"] = ""
        self.assertTrue(any("titles" in p for p in rp.validate_dataset(df)))

    def test_shipped_project_dataset_is_valid(self):
        """Regression: the project's current clean CSV passes the new checks."""
        df = pd.read_csv(PROJECT / "livli_search_data_clean.csv").fillna("")
        self.assertEqual(rp.validate_dataset(df, previous_rows=len(df)), [])


if __name__ == "__main__":
    unittest.main()
