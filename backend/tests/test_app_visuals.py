"""Tests for the visual changes: header band, shop logos / no duplicate
pictures, colours and sizes. Synthetic data only; no network."""

import ast
import html as html_lib
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from tests.support import BASE, PROJECT
from tests.test_app_redis import AppRedisBase, write_csv, row
import config
import shop_logos

APP_SOURCE = (PROJECT / "app.py").read_text(encoding="utf-8")


def module_string(name):
    """The value of a top-level string constant of app.py, without running it."""
    for node in ast.parse(APP_SOURCE).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == name:
            return ast.literal_eval(node.value)
    raise AssertionError(f"{name} not found")


def shop_row(slug, title, content="A shop in the centre with plenty to see."):
    return {"title": title, "url": f"{BASE}/shops/{slug}", "content": content, "content_status": "Available"}


class HeaderBandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.widget = module_string("SEARCH_WIDGET")

    def test_circled_decorations_are_gone(self):
        for removed in ("sale-tag", "header-photo", "sparkle", "herobg::before",
                        "photo-1506794778202",      # the man on the left
                        "photo-1503342217505"):     # the small picture on the right
            self.assertNotIn(removed, self.widget, removed)

    def test_greeting_and_right_hand_collage_exist(self):
        self.assertIn('id="greeting"', self.widget)
        self.assertIn('id="g-day"', self.widget)
        self.assertIn('id="collage"', self.widget)
        self.assertGreaterEqual(self.widget.count('class="pic'), 2)       # pictures
        self.assertIn("setInterval(paintGreeting", self.widget)          # rolls over at midnight

    def test_greeting_does_not_block_the_search_box(self):
        self.assertIn("#greeting {", self.widget)
        for block in ("#greeting {", "#collage {"):
            css = self.widget[self.widget.index(block):][:700]
            self.assertIn("pointer-events: none", css)

    def test_no_space_left_means_greeting_moves_above_search_and_collage_hides(self):
        self.assertIn("@media (max-width: 1279px)", self.widget)
        narrow = self.widget[self.widget.index("@media (max-width: 1279px)"):][:600]
        self.assertIn("#collage { display: none; }", narrow)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_greeting_text_for_every_weekday(self):
        start = self.widget.index("const DAYS = {")
        end = self.widget.index("setInterval(paintGreeting")
        script = self.widget[start:end]
        driver = r"""
const els = {};
global.document = { getElementById: id => (els[id] = els[id] || {textContent: ''}) };
const RealDate = Date;
const names = ['Sunday','Monday','Tuesday','Wednesday','Thursday','Friday','Saturday'];
const out = {};
for (let d = 0; d < 7; d++) {
  global.Date = class extends RealDate {
    constructor() { super(2026, 10, 22 + d, 12); }   // 22 Nov 2026 is a Sunday
  };
  %s
  out[names[d]] = [els['g-day'].textContent, els['g-emoji'].textContent, els['g-note'].textContent];
}
console.log(JSON.stringify(out));
""" % script
        done = subprocess.run(["node", "-e", driver], capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        result = json.loads(done.stdout)
        self.assertEqual(set(result), {"Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"})
        for day, (shown, emoji, note) in result.items():
            self.assertEqual(shown, day)          # Friday shows "Friday", Monday shows "Monday"...
            self.assertTrue(emoji)
            self.assertTrue(note)
        self.assertEqual(len({v[1] for v in result.values()}), 7)   # a different emoji each day


class ColourAndSizeTests(unittest.TestCase):
    def test_old_lavender_background_is_gone_everywhere(self):
        self.assertNotIn("#e9e6f5", APP_SOURCE)
        self.assertNotIn("#e9e6f5", module_string("SEARCH_WIDGET"))

    def test_background_comes_from_one_constant_and_reaches_both_places(self):
        self.assertRegex(APP_SOURCE, r'PAGE_BG = "#[0-9a-fA-F]{6}"')
        self.assertIn('.replace("__PAGE_BG__", PAGE_BG)', APP_SOURCE)
        self.assertGreaterEqual(APP_SOURCE.count('.replace("__PAGE_BG__", PAGE_BG)'), 2)  # page css + widget

    def test_hello_pill_removed_because_header_greets_by_day(self):
        self.assertNotIn("day-panel", APP_SOURCE)
        self.assertNotIn("today_name", APP_SOURCE)

    def test_hero_and_cards_are_bigger_than_before(self):
        self.assertIn("max-width: 1840px", APP_SOURCE)
        self.assertIn("height: clamp(340px, 34vw, 520px)", APP_SOURCE)   # slideshow (was 300-430)
        self.assertIn("--card-img-h: clamp(200px, 15.5vw, 260px)", APP_SOURCE)  # cards (was 170)


class HeroFashionSlideTests(unittest.TestCase):
    def test_fashion_uses_one_high_resolution_group_photo(self):
        fashion = APP_SOURCE.split('"id": "fashion",', 1)[1].split('"id": "electronics",', 1)[0]
        self.assertIn('"layout": "single-hero"', fashion)
        self.assertEqual(fashion.count('"src":'), 1)
        self.assertIn("photo-1760337741510-1a4661e036fa", fashion)
        self.assertIn("w=3840&h=2700&q=90", fashion)
        self.assertIn("Four fashion models posing together in contemporary outfits", fashion)

    def test_electronics_uses_one_high_resolution_photo_of_devices_in_use(self):
        electronics = APP_SOURCE.split('"id": "electronics",', 1)[1].split('"id": "sports",', 1)[0]
        self.assertEqual(electronics.count('"src":'), 1)
        self.assertIn("photo-1588058365815-c96ac30ee30f", electronics)
        self.assertIn("w=3840&q=90", electronics)
        self.assertIn("A woman working at a desk with a laptop and smartphone", electronics)


class LogoRenderingTests(AppRedisBase):
    def setUp(self):
        super().setUp()
        write_csv([
            shop_row("o2", "O2"), shop_row("ee", "EE"), shop_row("three", "Three333"),
            shop_row("sainsburys", "Sainsburys"), shop_row("lidl", "Lidl"), shop_row("lidl-1", "Lidl-1"),
        ])
        self.ns = None
        from tests.test_app_redis import load_app
        self.ns = load_app()

    def put_logos(self, mapping):
        shop_logos.save_logo_map({shop_logos.page_key(f"{BASE}/shops/{k}"): v for k, v in mapping.items()})

    def test_shops_without_a_logo_get_unique_tiles_not_the_same_stock_photo(self):
        tag = self.ns["image_tag"]
        tags = {
            t: tag(t, "Shops", f"{BASE}/shops/{s}")
            for t, s in [("O2", "o2"), ("EE", "ee"), ("Three333", "three"), ("Sainsburys", "sainsburys")]
        }
        for t, rendered in tags.items():
            self.assertIn('class="logo-tile"', rendered, t)
            self.assertNotIn("unsplash", rendered, t)             # no stock photo
        self.assertEqual(len(set(tags.values())), 4)               # all different
        hues = {re.search(r"--h:(\d+)", v).group(1) for v in tags.values()}
        self.assertEqual(len(hues), 4)

    def test_logo_is_shown_when_the_shop_has_one(self):
        self.put_logos({"sainsburys": "https://img.example.com/sainsburys.png"})
        rendered = self.ns["image_tag"]("Sainsburys", "Shops", f"{BASE}/shops/sainsburys")
        self.assertIn('src="https://img.example.com/sainsburys.png"', rendered)
        self.assertIn("has-logo", rendered)
        self.assertIn('referrerpolicy="no-referrer"', rendered)

    def test_lidl_1_uses_the_lidl_logo_via_the_builder(self):
        pages = {
            f"{BASE}/shops/lidl": '<meta property="og:image" content="https://img.example.com/lidl.png">',
            f"{BASE}/shops/lidl-1": "<html>test page</html>",
        }
        mapping = shop_logos.build_logo_map(list(pages), fetch=pages.get)
        shop_logos.save_logo_map(mapping)
        rendered = self.ns["image_tag"]("Lidl-1", "Shops", f"{BASE}/shops/lidl-1")
        self.assertIn("https://img.example.com/lidl.png", rendered)

    def test_lidl_and_lidl_1_tiles_match_when_neither_has_a_logo(self):
        self.assertEqual(self.ns["tile_hue"]("Lidl"), self.ns["tile_hue"]("Lidl-1"))
        self.assertEqual(self.ns["tile_initials"]("Lidl-1"), "LI")

    def test_every_shop_in_the_data_has_its_own_tile_colour(self):
        hue = self.ns["tile_hue"]
        titles = ["O2", "EE", "Three333", "Sainsburys", "Lidl"]
        hues = [hue(title) for title in titles]
        self.assertEqual(len(set(hues)), len(titles))
        self.assertEqual(hue("Lidl-1"), hue("Lidl"))                 # same base shop
        spacing = sorted(hues)
        gaps = [b - a for a, b in zip(spacing, spacing[1:])]
        self.assertGreaterEqual(min(gaps), 360 // 5 - 2)             # evenly spread, not clustered

    def test_initials(self):
        initials = self.ns["tile_initials"]
        self.assertEqual(initials("H&M"), "HM")
        self.assertEqual(initials("The Fragrance Shop"), "TF")
        self.assertEqual(initials("Sainsburys"), "SA")
        self.assertEqual(initials("   "), "?")
        self.assertEqual(initials("***"), "?")

    def test_title_and_logo_url_are_html_escaped(self):
        evil_title = '"><script>alert(1)</script>'
        rendered = self.ns["logo_tile"](evil_title, 'https://img.example.com/a.png" onerror="alert(1)')
        self.assertNotIn("<script>", rendered)
        self.assertNotIn('" onerror="alert', rendered)           # the quote cannot be closed early
        self.assertIn("&quot; onerror=&quot;alert(1)", rendered)  # it stays inert text inside the URL
        self.assertIn("&lt;script&gt;", rendered)

    def test_hostile_logo_file_entries_never_reach_the_page(self):
        config.LOGO_FILE.write_text(json.dumps({"logos": {
            shop_logos.page_key(f"{BASE}/shops/o2"): 'javascript:alert(1)',
        }}), encoding="utf-8")
        rendered = self.ns["image_tag"]("O2", "Shops", f"{BASE}/shops/o2")
        self.assertNotIn("javascript:", rendered)
        self.assertNotIn("<img", rendered)

    def test_missing_logo_file_still_renders(self):
        self.assertFalse(config.LOGO_FILE.exists())
        self.assertIn("logo-tile", self.ns["image_tag"]("O2", "Shops", f"{BASE}/shops/o2"))
        self.assertIn("logo-tile", self.ns["image_tag"]("O2", "Shops"))     # no url given at all

    def test_logo_map_is_served_from_redis_and_follows_file_changes(self):
        self.put_logos({"o2": "https://img.example.com/one.png"})
        self.assertIn("one.png", self.ns["image_tag"]("O2", "Shops", f"{BASE}/shops/o2"))
        self.put_logos({"o2": "https://img.example.com/two-two.png"})        # size changes -> new key
        self.assertIn("two-two.png", self.ns["image_tag"]("O2", "Shops", f"{BASE}/shops/o2"))

    def test_restaurants_also_get_tiles_but_other_pages_keep_their_pictures(self):
        food = self.ns["image_tag"]("Wasabi", "Food & Drink", f"{BASE}/eat-and-drink/wasabi")
        self.assertIn("logo-tile", food)
        service = self.ns["image_tag"]("Some Service", "Services", f"{BASE}/services/x")
        self.assertIn("unsplash", service)
        self.assertNotIn("logo-tile", service)

    def test_search_cards_pass_the_page_url_so_logos_can_be_found(self):
        self.assertIn("image_tag(title, category, get_page_url(row))", APP_SOURCE)
        self.assertIn("image_tag(item['title'], item['category'], item['url'])", APP_SOURCE)
        self.assertIn("image_tag(title, category, target)", APP_SOURCE)


if __name__ == "__main__":
    unittest.main()
