"""End-to-end refresh using the REAL scrape.py against a fake site on localhost.

No internet is used. The local server can be switched into failure modes to
prove that HTTP errors never damage the live dataset.
"""

import http.server
import threading
import unittest
from unittest import mock

import pandas as pd

from tests.support import TempProject
import cache_manager
import config
import refresh_pipeline as rp
import scrape

PAGE = ("<html><head><title>{t} | Livat</title></head><body><nav>menu</nav><main>"
        "<h1>{t}</h1><p>{t} is a lovely place at the centre with plenty to see and do for everybody.</p>"
        "{links}</main></body></html>")


class FakeSite(http.server.BaseHTTPRequestHandler):
    mode = "ok"          # ok | outage | one_bad_shop
    shops = 12

    def log_message(self, *args):
        pass

    def routes(self):
        shop_links = "".join(f'<li><a href="/site/shops/shop{i}">Shop {i}</a></li>' for i in range(self.shops))
        return {
            "/site": ("Home", '<a href="/site/shops">Shops</a><a href="/site/eat-and-drink">Eat</a><a href="/site/about">About</a>'),
            "/site/about": ("About", ""),
            "/site/shops": ("Shops", shop_links),
            "/site/eat-and-drink": ("Eat and Drink", '<a href="/site/eat-and-drink/costa-coffee">Costa</a>'),
            "/site/eat-and-drink/costa-coffee": ("Costa Coffee", ""),
            **{f"/site/shops/shop{i}": (f"Shop {i}", "") for i in range(self.shops)},
        }

    def do_GET(self):
        path = self.path.rstrip("/")
        mode = FakeSite.mode
        if mode == "outage" or (mode == "one_bad_shop" and path.endswith("/shop3")):
            self.send_response(500); self.end_headers(); return
        page = self.routes().get(path)
        if not page:
            self.send_response(404); self.end_headers(); return
        body = PAGE.format(t=page[0], links=page[1]).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class LocalSiteRefresh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeSite)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        FakeSite.mode = "ok"
        self.p = TempProject()
        config.ENABLE_BROWSER_SCRAPING = False       # Playwright is covered elsewhere
        self.saved = (config.ALLOWED_URL_DOMAIN, config.HTTP_RETRIES, config.HTTP_BACKOFF_SECONDS)
        config.ALLOWED_URL_DOMAIN = f"127.0.0.1:{self.port}"
        config.HTTP_RETRIES, config.HTTP_BACKOFF_SECONDS = 1, 0
        base = f"http://127.0.0.1:{self.port}/site"
        self.patches = [
            mock.patch.object(scrape, "BASE_URL", base),
            mock.patch.object(scrape, "BASE_DOMAIN", f"127.0.0.1:{self.port}"),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        config.ALLOWED_URL_DOMAIN, config.HTTP_RETRIES, config.HTTP_BACKOFF_SECONDS = self.saved
        self.p.cleanup()

    def live(self):
        return pd.read_csv(config.DATA_FILE).fillna("")

    def test_real_scraper_pipeline_publishes_expected_pages(self):
        self.assertEqual(rp.run_refresh(), rp.EXIT_OK)
        df = self.live()
        self.assertEqual(len(df), 4 + 1 + 12)  # 4 main pages + 1 restaurant + 12 shops
        self.assertEqual(df.url.duplicated().sum(), 0)
        self.assertIn("Costa Coffee", df.title.tolist())

    def test_one_failing_page_is_never_published_as_a_deletion(self):
        """A server error on one shop must not remove that shop (it used to)."""
        FakeSite.mode = "one_bad_shop"
        self.assertEqual(rp.run_refresh(), rp.EXIT_INCOMPLETE)
        self.assertFalse(config.DATA_FILE.exists())     # nothing published at all

    def test_full_outage_keeps_previous_dataset(self):
        rp.run_refresh()
        good = config.DATA_FILE.read_bytes()
        FakeSite.mode = "outage"
        self.assertEqual(rp.run_refresh(), rp.EXIT_INCOMPLETE)
        self.assertEqual(config.DATA_FILE.read_bytes(), good)
        self.assertEqual(cache_manager.read_json(config.STATUS_FILE)["last_result"], "incomplete")

    def test_recovery_after_outage(self):
        rp.run_refresh()
        FakeSite.mode = "outage"
        rp.run_refresh()
        FakeSite.mode = "ok"
        FakeSite.shops = 14
        try:
            self.assertEqual(rp.run_refresh(), rp.EXIT_OK)
            self.assertEqual(len(self.live()), 4 + 1 + 14)
        finally:
            FakeSite.shops = 12


if __name__ == "__main__":
    unittest.main()
