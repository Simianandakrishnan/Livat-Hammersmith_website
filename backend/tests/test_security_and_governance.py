"""Unit, security (OWASP), governance, regression, and performance tests."""

import ast
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import governance  # noqa: E402


class GovernanceGuardrailTests(unittest.TestCase):
    def test_retry_budget_stops_at_max_attempts(self):
        attempts = {"count": 0}

        def always_fail():
            attempts["count"] += 1
            raise OSError("transient")

        budget = governance.RetryBudget(max_attempts=3, base_delay=0.0, max_elapsed_s=1.0)
        with self.assertRaises(OSError):
            budget.run(always_fail, on_error=lambda *_: None)
        self.assertEqual(attempts["count"], 3)

    def test_execution_guard_prevents_infinite_loop(self):
        guard = governance.ExecutionGuard(max_steps=5, timeout_s=5.0, name="loop-test")
        with self.assertRaises(governance.ExecutionLimitError):
            for _ in range(20):
                guard.checkpoint()


class OwaspSecurityTests(unittest.TestCase):
    def test_sanitize_query_strips_controls_and_caps_length(self):
        hostile = "  coffee\x00\u202e\n\t   shop  " + ("x" * 400)
        cleaned = governance.sanitize_query_param(hostile, max_len=200)
        self.assertEqual(len(cleaned), 200)
        self.assertNotIn("\x00", cleaned)
        self.assertNotIn("\u202e", cleaned)
        self.assertTrue(cleaned.startswith("coffee shop"))

    def test_sanitize_slug_rejects_traversal_and_xss(self):
        self.assertEqual(governance.sanitize_slug_param("Shops"), "shops")
        self.assertEqual(governance.sanitize_slug_param("floor-plan"), "floor-plan")
        self.assertEqual(governance.sanitize_slug_param("../../etc/passwd"), "")
        self.assertEqual(governance.sanitize_slug_param("<script>alert(1)</script>"), "")

    def test_validate_redirect_url_blocks_open_redirects_and_xss(self):
        host = "preprod.livli.com"
        self.assertEqual(
            governance.validate_redirect_url("https://preprod.livli.com/hammersmith/en/shops/hm", host),
            "https://preprod.livli.com/hammersmith/en/shops/hm",
        )
        for bad in (
            "https://evil.example.com/phish",
            "//evil.example.com/phish",
            "javascript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "https://preprod.livli.com@evil.example.com/",
            "https://preprod.livli.com\\evil",
        ):
            with self.subTest(bad=bad):
                self.assertIsNone(governance.validate_redirect_url(bad, host))


class PerformanceAndCacheComplianceTests(unittest.TestCase):
    def test_app_passes_ast_and_forbids_streamlit_cache_decorators(self):
        app_src = (ROOT / "app.py").read_text(encoding="utf-8")
        ast.parse(app_src)
        self.assertNotIn("st.cache_data", app_src)
        self.assertNotIn("st.cache_resource", app_src)
        self.assertIn("governance.sanitize_query_param", app_src)
        self.assertIn("usedforsecurity=False", app_src)

    def test_search_latency_under_100ms(self):
        import app  # noqa: E402

        for q in ("coffee", "shoes", "food", "fashion"):
            t0 = time.perf_counter()
            res = app.search_with_suggestions(app.directory, q)
            elapsed_ms = (time.perf_counter() - t0) * 1000
            self.assertGreater(res["resultCount"], 0, f"Expected matches for {q!r}")
            self.assertLess(elapsed_ms, 100.0, f"Search {q!r} took {elapsed_ms:.1f}ms")
