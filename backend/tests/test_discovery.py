"""Item 2/3/9: configurable site URL and automatic discovery of new pages,
including links hidden in JSON and listings built by JavaScript."""

import os
import subprocess
import sys
import types
import unittest
from unittest import mock

import pandas as pd

from tests.local_site import SITE, LocalSiteCase
from tests.support import PROJECT, TempProject
import config
import refresh_pipeline as rp
import scrape


class LinkExtractionTests(unittest.TestCase):
    PAGE = scrape.BASE_URL + "/shops"

    def links(self, html):
        return scrape.extract_links(html, self.PAGE)

    def test_normal_anchors(self):
        html = '<a href="/hammersmith/en/shops/zara">Z</a><a href="shops/hm">H</a>'
        self.assertEqual(self.links(html), {scrape.BASE_URL + "/shops/zara", scrape.BASE_URL + "/shops/hm"})

    def test_paths_hidden_in_embedded_json(self):
        html = '<script>{"a":"/hammersmith/en/shops/nike","b":"/hammersmith/en/eat-and-drink/wagamama"}</script>'
        self.assertEqual(self.links(html), {scrape.BASE_URL + "/shops/nike",
                                            scrape.BASE_URL + "/eat-and-drink/wagamama"})

    def test_json_escaped_slashes(self):
        html = '<script>{"u":"\\/hammersmith\\/en\\/shops\\/lego"}</script>'
        self.assertIn(scrape.BASE_URL + "/shops/lego", self.links(html))

    def test_query_strings_other_sites_and_duplicates_are_handled(self):
        html = ('<a href="/hammersmith/en/shops/a?utm=1">q</a><a href="https://evil.example/shops/x">e</a>'
                '<a href="/hammersmith/en/shops/b/">b</a><a href="/hammersmith/en/shops/b">b</a>')
        found = self.links(html)
        self.assertIn(scrape.BASE_URL + "/shops/b", found)
        self.assertFalse(any("evil" in u for u in found))
        self.assertFalse(any("utm" in u for u in found))

    def test_section_names_come_from_config(self):
        with mock.patch.object(config, "SHOPS_SECTION", "boutiques"):
            found = scrape.extract_links('<script>"/hammersmith/en/boutiques/chic"</script>', self.PAGE)
            self.assertIn(scrape.BASE_URL + "/boutiques/chic", found)
            self.assertTrue(scrape.is_shop_url(scrape.BASE_URL + "/boutiques/chic"))


class NewPageDiscoveryTests(LocalSiteCase):
    def test_new_restaurant_and_new_shop_are_found_and_published(self):
        self.refresh()
        SITE.restaurants.append("wagamama")
        SITE.shops.append("newshop")
        self.assertEqual(self.refresh(), rp.EXIT_OK)
        urls = self.live().url.tolist()
        self.assertIn(self.url("eat-and-drink", "wagamama"), urls)
        self.assertIn(self.url("shops", "newshop"), urls)
        st = self.status()
        self.assertEqual((st["added"], st["removed"]), (2, 0))
        self.assertEqual(st["pages_discovered"], 4 + 2 + 13)

    def test_links_that_exist_only_in_embedded_json_are_discovered(self):
        SITE.listing_mode = "json"
        SITE.restaurants = ["costa-coffee", "wagamama"]
        self.assertEqual(self.refresh(), rp.EXIT_OK)
        urls = self.live().url.tolist()
        self.assertEqual(sum("/shops/" in u for u in urls), 12)
        self.assertIn(self.url("eat-and-drink", "wagamama"), urls)

    def test_restaurants_to_scrape_lists_every_discovered_restaurant(self):
        SITE.restaurants = ["costa-coffee", "wagamama", "pizza-hut"]
        self.refresh()
        staging = config.STAGING_ROOT / "x"
        staging.mkdir(parents=True)
        pd.DataFrame({"title": ["Wagamama", "Pizza Hut", ""],
                      "url": [self.url("eat-and-drink", "wagamama"),
                              self.url("eat-and-drink", "pizza-hut"),
                              self.url("eat-and-drink", "no-title")],
                      "content": ["x", "y", "z"]}).to_csv(staging / config.RESTAURANT_PAGES_FILE.name, index=False)
        found = rp.restaurants_to_scrape(staging)
        self.assertEqual(found["Wagamama"], self.url("eat-and-drink", "wagamama"))
        self.assertEqual(found["No Title"], self.url("eat-and-drink", "no-title"))   # title from the URL
        self.assertEqual(len(found), 3)

    def test_pipeline_gives_the_browser_step_the_discovered_restaurants_not_a_fixed_list(self):
        SITE.restaurants = ["costa-coffee", "wagamama"]
        seen = {}

        def fake_browser(staging, restaurants=None):
            seen["restaurants"] = restaurants
            return None

        with mock.patch.object(rp, "run_browser_scrape", fake_browser):
            self.assertEqual(self.refresh(), rp.EXIT_OK)
        self.assertEqual(sorted(seen["restaurants"].values()),
                         sorted([self.url("eat-and-drink", "costa-coffee"),
                                 self.url("eat-and-drink", "wagamama")]))


class FakeRenderer:
    """Stands in for the Playwright renderer: returns the HTML a browser would build."""

    def __init__(self, html_by_suffix, fail=False):
        self.html_by_suffix, self.fail, self.asked = html_by_suffix, fail, []

    def render(self, url):
        self.asked.append(url)
        if self.fail:
            raise RuntimeError("browser crashed (simulated)")
        for suffix, html in self.html_by_suffix.items():
            if url.endswith(suffix):
                return html
        return None


class JavaScriptListingTests(LocalSiteCase):
    def rendered(self):
        shops = "".join(f'<a href="/site/shops/{s}">s</a>' for s in SITE.shops)
        eats = "".join(f'<a href="/site/eat-and-drink/{s}">r</a>' for s in SITE.restaurants)
        return FakeRenderer({"/site/shops": shops, "/site/eat-and-drink": eats})

    def test_listing_built_by_javascript_is_read_with_the_browser_renderer(self):
        SITE.listing_mode = "js"
        renderer = self.rendered()
        with self.renderer(renderer):
            self.assertEqual(self.refresh(), rp.EXIT_OK)
        urls = self.live().url.tolist()
        self.assertEqual(sum("/shops/" in u for u in urls), 12)
        self.assertIn(self.url("eat-and-drink", "costa-coffee"), urls)
        self.assertEqual(len(self.status()["rendered_listings"]), 2)

    def test_new_pages_that_only_javascript_shows_are_added(self):
        SITE.listing_mode = "js"
        with self.renderer(self.rendered()):
            self.refresh()
            SITE.shops.append("jsshop")
            with self.renderer(self.rendered()):
                self.assertEqual(self.refresh(), rp.EXIT_OK)
        self.assertIn(self.url("shops", "jsshop"), self.live().url.tolist())

    def test_browser_failure_never_publishes_a_wrong_dataset(self):
        SITE.listing_mode = "anchors"
        self.refresh()
        good = self.live_bytes()
        SITE.listing_mode = "js"
        with self.renderer(FakeRenderer({}, fail=True)):
            self.assertEqual(self.refresh(), rp.EXIT_INCOMPLETE)   # listings look empty
        self.assertEqual(self.live_bytes(), good)

    def test_browser_failure_falls_back_to_static_html_when_that_is_enough(self):
        with self.renderer(FakeRenderer({}, fail=True)):
            self.assertEqual(self.refresh(), rp.EXIT_OK)
        self.assertEqual(len(self.live()), 17)

    def test_js_site_without_a_browser_does_not_publish_a_skeleton_dataset(self):
        SITE.listing_mode = "js"          # only the 5 non-listing pages are visible
        self.assertEqual(self.refresh(), rp.EXIT_FAILED)   # below the minimum row count
        self.assertFalse(config.DATA_FILE.exists())
        self.assertIn("minimum", self.status()["error"])


def fake_playwright_modules():
    sync_api = types.ModuleType("playwright.sync_api")
    sync_api.sync_playwright = mock.MagicMock()
    sync_api.TimeoutError = TimeoutError
    package = types.ModuleType("playwright")
    package.sync_api = sync_api
    return {"playwright": package, "playwright.sync_api": sync_api}


class FakePage:
    def __init__(self, height_steps=(100, 200, 200, 200), html="<html>rendered</html>", fail_goto=False):
        self.heights = list(height_steps)
        self.html, self.fail_goto = html, fail_goto
        self.visited, self.clicked, self.scrolls = [], 0, 0
        self.mouse = types.SimpleNamespace(wheel=self._wheel)

    def _wheel(self, x, y):
        self.scrolls += 1

    def goto(self, url, **kwargs):
        if self.fail_goto:
            raise TimeoutError("page too slow (simulated)")
        self.visited.append(url)

    def wait_for_timeout(self, ms):
        pass

    def evaluate(self, script):
        return self.heights.pop(0) if len(self.heights) > 1 else self.heights[0]

    def get_by_role(self, role, name=None):
        page = self
        button = types.SimpleNamespace(
            count=lambda: 1,
            first=types.SimpleNamespace(is_visible=lambda: True,
                                        click=lambda timeout=None: setattr(page, "clicked", page.clicked + 1)))
        return button

    def content(self):
        return self.html


class BrowserRendererTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(sys.modules, fake_playwright_modules())
        patcher.start()
        self.addCleanup(patcher.stop)
        sys.modules.pop("scrape_with_browser", None)
        import scrape_with_browser
        self.swb = scrape_with_browser
        self.addCleanup(lambda: sys.modules.pop("scrape_with_browser", None))

    def renderer(self, page, max_seconds=60):
        r = self.swb.BrowserRenderer(max_seconds=max_seconds)
        r._page, r._started = page, __import__("time").monotonic()
        return r

    def test_render_returns_the_html_the_browser_built(self):
        page = FakePage()
        self.assertEqual(self.renderer(page).render("http://x/shops"), "<html>rendered</html>")
        self.assertEqual(page.visited, ["http://x/shops"])

    def test_it_clicks_load_more_and_scrolls_until_the_page_stops_growing(self):
        page = FakePage(height_steps=(100, 300, 300))
        self.swb.expand_listing(page, rounds=4)
        self.assertGreaterEqual(page.clicked, 1)
        self.assertLessEqual(page.scrolls, 4)

    def test_render_never_raises_it_returns_none(self):
        self.assertIsNone(self.renderer(FakePage(fail_goto=True)).render("http://x/shops"))

    def test_render_stops_when_the_time_budget_is_used_up(self):
        page = FakePage()
        self.assertIsNone(self.renderer(page, max_seconds=-1).render("http://x/shops"))
        self.assertEqual(page.visited, [])

    def test_render_before_the_browser_started_returns_none(self):
        self.assertIsNone(self.swb.BrowserRenderer().render("http://x/shops"))

    def test_run_browser_scrape_uses_the_given_restaurants_and_skips_when_none(self):
        staging = TempProject()
        try:
            seen = {}
            self.swb.main = lambda: seen.update(restaurants=dict(self.swb.RESTAURANTS)) or None
            wanted = {"Wagamama": "http://x/eat-and-drink/wagamama"}
            rp.run_browser_scrape(staging.root, wanted)
            self.assertEqual(seen["restaurants"], wanted)
            seen.clear()
            self.assertIsNone(rp.run_browser_scrape(staging.root, {}))
            self.assertEqual(seen, {})                         # nothing discovered -> skipped
        finally:
            staging.cleanup()


class SiteUrlConfigTests(unittest.TestCase):
    def run_python(self, code, **env):
        full = {k: v for k, v in os.environ.items() if not k.startswith("LIVAT_")}
        full.update(env)
        return subprocess.run([sys.executable, "-c", code], cwd=PROJECT, env=full,
                              capture_output=True, text=True, timeout=60)

    SHOW = "import config, scrape; print(config.SITE_URL, config.ALLOWED_URL_DOMAIN, scrape.BASE_URL, scrape.BASE_DOMAIN)"

    def test_default_is_still_the_preprod_site(self):
        out = self.run_python(self.SHOW)
        self.assertEqual(out.stdout.split(),
                         ["https://preprod.livli.com/hammersmith/en", "preprod.livli.com",
                          "https://preprod.livli.com/hammersmith/en", "preprod.livli.com"])

    def test_environment_variable_switches_every_part_at_once(self):
        out = self.run_python(self.SHOW, LIVAT_SITE_URL="https://www.example.com/hammersmith/en/")
        self.assertEqual(out.stdout.split(), ["https://www.example.com/hammersmith/en", "www.example.com",
                                              "https://www.example.com/hammersmith/en", "www.example.com"])

    def test_invalid_value_stops_with_a_clear_error_instead_of_scraping_the_wrong_site(self):
        for bad in ("not a url", "ftp://x/y", "https://x/y?z=1", "https://"):
            out = self.run_python("import config", LIVAT_SITE_URL=bad)
            self.assertNotEqual(out.returncode, 0, bad)
            self.assertIn("LIVAT_SITE_URL", out.stderr)

    def test_api_uses_the_backend_data_directory_without_hardcoding_a_site(self):
        src = (PROJECT / "app" / "main.py").read_text(encoding="utf-8")
        self.assertIn('parents[1] / "livli_search_data_clean.csv"', src)
        self.assertNotIn("preprod.livli.com", src)

    def test_no_script_hard_codes_the_domain_except_the_one_default(self):
        offenders = [p.name for p in PROJECT.glob("*.py") if "preprod.livli.com" in p.read_text(encoding="utf-8")]
        self.assertEqual(sorted(offenders), ["config.py"])

    def test_domain_check_uses_the_configured_domain_and_escapes_dots(self):
        cols = {"title": ["A"], "content": ["x" * 80], "content_status": ["Available"]}
        good = pd.DataFrame({**cols, "url": [f"https://{config.ALLOWED_URL_DOMAIN}/p"]})
        lookalike = pd.DataFrame({**cols, "url": ["https://preprodXlivli.com/p"]})
        with mock.patch.object(config, "ALLOWED_URL_DOMAIN", "preprod.livli.com"):
            ok = good.assign(url="https://preprod.livli.com/p")
            self.assertNotIn("outside", " ".join(rp.validate_dataset(ok, 0)))
            # "preprodXlivli.com" must NOT pass just because "." matches any letter
            self.assertIn("outside preprod.livli.com", " ".join(rp.validate_dataset(lookalike, 0)))


if __name__ == "__main__":
    unittest.main()
