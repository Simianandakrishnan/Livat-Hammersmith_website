import unittest

import pandas as pd

from tests.support import BASE, make_rows
import merge_browser_data as mb

COSTA = f"{BASE}/eat-and-drink/costa-coffee"
LONG_BROWSER = "Costa Coffee Hammersmith serves coffee, tea, pastries and sandwiches all day long."


def search_df(costa_content="www.costa.co.uk Opening Hours hammersmith@livat.com"):
    base = make_rows(3)
    costa = pd.DataFrame({"title": ["Costa Coffee"], "url": [COSTA], "content": [costa_content]})
    return pd.concat([base, costa], ignore_index=True)


def browser_df(content, status=200, url=COSTA, title="Costa Coffee"):
    return pd.DataFrame({"title": [title], "url": [url], "page_title": ["x"],
                         "status_code": [status], "content": [content]})


class MergeRules(unittest.TestCase):
    def merged_costa(self, df, bdf):
        out, report = mb.merge_browser_content(df, bdf)
        return out.loc[out.url == COSTA, "content"].iloc[0], report

    def test_valid_and_better_browser_content_replaces(self):
        text, report = self.merged_costa(search_df(), browser_df(LONG_BROWSER))
        self.assertEqual(text, LONG_BROWSER)
        self.assertEqual(report[0]["action"], "replaced")

    def test_replaced_row_clears_needs_verification_flag(self):
        df = search_df()
        df["content_status"] = "Needs content verification"
        out, _ = mb.merge_browser_content(df, browser_df(LONG_BROWSER))
        self.assertEqual(out.loc[out.url == COSTA, "content_status"].iloc[0], "Available")
        # untouched rows keep their flag
        self.assertEqual(out.loc[out.url != COSTA, "content_status"].unique().tolist(),
                         ["Needs content verification"])

    def test_rejected_browser_content_keeps_flag(self):
        df = search_df()
        df["content_status"] = "Needs content verification"
        out, _ = mb.merge_browser_content(df, browser_df("page not found, sorry about that, go back home please"))
        self.assertEqual(out.loc[out.url == COSTA, "content_status"].iloc[0], "Needs content verification")

    def test_error_page_is_rejected(self):
        original = search_df().loc[3, "content"]
        text, report = self.merged_costa(
            search_df(), browser_df("Sorry, the page you're looking for is gone. Try the homepage again."))
        self.assertEqual(text, original)
        self.assertIn("error page", report[0]["reason"])

    def test_http_error_status_is_rejected(self):
        text, report = self.merged_costa(search_df(), browser_df(LONG_BROWSER, status=404))
        self.assertEqual(report[0]["action"], "kept")
        self.assertIn("HTTP status", report[0]["reason"])

    def test_too_short_browser_content_is_rejected(self):
        _, report = self.merged_costa(search_df(), browser_df("Costa Coffee"))
        self.assertIn("too short", report[0]["reason"])

    def test_costa_without_name_is_rejected(self):
        _, report = self.merged_costa(
            search_df(), browser_df("Generic centre text about opening hours and parking for all visitors here."))
        self.assertIn("expected name", report[0]["reason"])

    def test_not_better_keeps_requests_content(self):
        good = "Costa Coffee Hammersmith serves coffee, tea, pastries and sandwiches all day long."
        text, report = self.merged_costa(search_df(costa_content=good), browser_df(good + " ok"))
        self.assertEqual(text, good)
        self.assertEqual(report[0]["action"], "kept")

    def test_clearly_longer_browser_content_wins_even_if_requests_is_fine(self):
        good = "Costa Coffee Hammersmith serves coffee, tea, pastries and sandwiches all day long."
        longer = good + " Free WiFi, outdoor seating, vegan options and a kids menu are also available."
        text, _ = self.merged_costa(search_df(costa_content=good), browser_df(longer))
        self.assertEqual(text, longer)

    def test_unknown_url_never_adds_rows(self):
        df = search_df()
        out, report = mb.merge_browser_content(
            df, browser_df(LONG_BROWSER, url=f"{BASE}/eat-and-drink/new-place", title="New Place"))
        self.assertEqual(len(out), len(df))
        self.assertEqual(report[0]["action"], "kept")

    def test_empty_or_bad_browser_data_changes_nothing(self):
        df = search_df()
        for bad in (None, pd.DataFrame(), pd.DataFrame({"foo": [1]})):
            out, _ = mb.merge_browser_content(df, bad)
            self.assertTrue(out.equals(df))


if __name__ == "__main__":
    unittest.main()
