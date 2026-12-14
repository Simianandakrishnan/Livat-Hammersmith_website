"""A configurable fake website on localhost, used with the REAL scrape.py.

No internet is used. Tests change ``SITE`` between refreshes to simulate new
pages, deleted pages, changed text, server errors and dropped connections.
"""

import hashlib
import http.server
import socket
import threading
import unittest
from contextlib import contextmanager
from unittest import mock

import pandas as pd

from tests.support import TempProject
import cache_manager
import config
import refresh_pipeline as rp
import scrape

PAGE = ("<html><head><title>{t} | Livat</title></head><body><nav>menu</nav><main>"
        "<h1>{t}</h1><p>{text}</p>{links}{extra}</main></body></html>")
DEFAULT_TEXT = "{t} is a lovely place at the centre with plenty to see and do for everybody."


class SiteState:
    """What the fake website currently looks like."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.shops = [f"shop{i}" for i in range(12)]
        self.restaurants = ["costa-coffee"]
        self.text = {}          # slug -> page text
        self.fail = {}          # path suffix -> "500" | "drop" | "404"
        self.listing_mode = "anchors"   # "anchors" | "json" | "js" (no links at all)


SITE = SiteState()


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def listing(self, section, slugs):
        mode = SITE.listing_mode
        if mode == "anchors":
            return "".join(f'<li><a href="/site/{section}/{s}">{s}</a></li>' for s in slugs), ""
        if mode == "json":
            blob = ",".join(f'{{"link":"/site/{section}/{s}"}}' for s in slugs)
            return "", f'<script id="__DATA__" type="application/json">[{blob}]</script>'
        return "", ""           # "js": the real list is built by JavaScript in a browser

    def routes(self):
        shop_links, shop_json = self.listing("shops", SITE.shops)
        eat_links, eat_json = self.listing("eat-and-drink", SITE.restaurants)
        pages = {
            "/site": ("Home", '<a href="/site/shops">Shops</a><a href="/site/eat-and-drink">Eat</a><a href="/site/about">About</a>', ""),
            "/site/about": ("About", "", ""),
            "/site/shops": ("Shops", shop_links, shop_json),
            "/site/eat-and-drink": ("Eat and Drink", eat_links, eat_json),
        }
        for s in SITE.restaurants:
            pages[f"/site/eat-and-drink/{s}"] = (s.replace("-", " ").title(), "", "")
        for s in SITE.shops:
            pages[f"/site/shops/{s}"] = (s.replace("shop", "Shop "), "", "")
        return pages

    def do_GET(self):
        path = self.path.rstrip("/")
        for suffix, mode in SITE.fail.items():
            if path.endswith(suffix):
                if mode == "drop":
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                self.send_response(int(mode)); self.end_headers(); return
        page = self.routes().get(path)
        if not page:
            self.send_response(404); self.end_headers(); return
        title, links, extra = page
        slug = path.rsplit("/", 1)[-1]
        text = SITE.text.get(slug, DEFAULT_TEXT).format(t=title)
        body = PAGE.format(t=title, text=text, links=links, extra=extra).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _fingerprint(paths):
    return {p.name: hashlib.md5(p.read_bytes()).hexdigest() for p in paths if p.exists()}


class LocalSiteCase(unittest.TestCase):
    """Base class: real scrape.py + real pipeline against the fake website."""

    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        SITE.reset()
        self.p = TempProject()
        config.ENABLE_BROWSER_SCRAPING = False
        self.saved = (config.ALLOWED_URL_DOMAIN, config.HTTP_RETRIES, config.HTTP_BACKOFF_SECONDS)
        config.ALLOWED_URL_DOMAIN = f"127.0.0.1:{self.port}"
        config.HTTP_RETRIES, config.HTTP_BACKOFF_SECONDS = 1, 0
        self.base = f"http://127.0.0.1:{self.port}/site"
        # scrape.main() writes to scrape.*_OUTPUT. Point those at the temporary
        # project, so a test can never overwrite the real CSV files.
        self.real_files = [scrape.MAIN_OUTPUT, scrape.RESTAURANT_OUTPUT, scrape.SHOP_OUTPUT]
        self.real_before = _fingerprint(self.real_files)
        self.patches = [
            mock.patch.object(scrape, "BASE_URL", self.base),
            mock.patch.object(scrape, "BASE_DOMAIN", f"127.0.0.1:{self.port}"),
            mock.patch.object(scrape, "MAIN_OUTPUT", self.p.root / "raw_main.csv"),
            mock.patch.object(scrape, "RESTAURANT_OUTPUT", self.p.root / "raw_restaurants.csv"),
            mock.patch.object(scrape, "SHOP_OUTPUT", self.p.root / "raw_shops.csv"),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        # Guard: the real project CSV files must never be touched by a test.
        self.assertEqual(_fingerprint(self.real_files), self.real_before,
                         "a test overwrote the real scraper output files!")
        config.ALLOWED_URL_DOMAIN, config.HTTP_RETRIES, config.HTTP_BACKOFF_SECONDS = self.saved
        SITE.reset()
        self.p.cleanup()

    # ----- helpers -----
    def refresh(self, **kwargs):
        return rp.run_refresh(**kwargs)

    def live(self):
        return pd.read_csv(config.DATA_FILE).fillna("")

    def live_bytes(self):
        return config.DATA_FILE.read_bytes()

    def status(self):
        return cache_manager.read_json(config.STATUS_FILE)

    def url(self, section, slug):
        return f"{self.base}/{section}/{slug}"

    def content_of(self, section, slug):
        df = self.live()
        return df[df.url == self.url(section, slug)]["content"].iloc[0]

    @contextmanager
    def renderer(self, renderer):
        """Make the pipeline use a (fake) browser renderer for listing pages."""
        @contextmanager
        def fake():
            yield renderer
        with mock.patch.object(rp, "browser_renderer", fake):
            yield
