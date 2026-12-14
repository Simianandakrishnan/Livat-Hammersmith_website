"""Tests for the app UX additions: recent-searches history and the
sidebar system-status panel. These run the real top part of app.py
(everything above its page layout) like tests/test_app_redis.py does."""

import unittest

from tests.test_app_redis import AppRedisBase


class RecentQueriesTests(AppRedisBase):
    def setUp(self):
        super().setUp()
        self.st = self.ns["st"]
        # Streamlit's bare-mode session state is shared by every test in
        # this process; reset the one key the helpers touch.
        self.st.session_state["_recent_queries"] = []

    def test_queries_are_remembered_most_recent_first_and_deduped(self):
        ns = self.ns
        ns["_remember_query"]("trainers")
        ns["_remember_query"]("coffee")
        ns["_remember_query"]("trainers")   # repeat moves to the front
        ns["_remember_query"]("")           # empty ignored
        ns["_remember_query"]("   ")        # whitespace-only ignored
        self.assertEqual(
            self.st.session_state["_recent_queries"], ["trainers", "coffee"]
        )

    def test_history_is_capped_at_ten_entries(self):
        ns = self.ns
        for i in range(12):
            ns["_remember_query"](f"query {i}")
        history = self.st.session_state["_recent_queries"]
        self.assertEqual(len(history), 10)
        self.assertEqual(history[0], "query 11")


class SystemStatusTests(AppRedisBase):
    def test_display_system_status_runs_without_error(self):
        ns = self.ns
        ns["data"] = ns["load_data"]()   # the app's module-level `data`
        self.assertIsNone(ns["_display_system_status"]())


if __name__ == "__main__":
    unittest.main()
