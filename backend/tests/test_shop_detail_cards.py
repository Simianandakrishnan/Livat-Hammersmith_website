"""Offline tests for the search-result detail card (``_shop_detail_card_html``).

Streamlit and the AI libraries are not needed: the real functions are pulled
out of app.py with ``ast`` (like tests/test_app_and_regression.py does) and run
against synthetic rows plus the shipped CSV data.
"""

import ast
import html
import re
import unittest
from pathlib import Path
from urllib.parse import quote, urlparse

import pandas as pd

PROJECT = Path(__file__).resolve().parents[1]
APP = PROJECT / "app.py"

FUNCTIONS = [
    "_clean_result_text", "_safe_result_href", "_safe_external_url",
    "_search_result_details", "_business_result_category",
    "_food_result_category", "_food_result_description", "_shop_detail_tags", "_normalize_floor", "_website_label", "_SOCIAL_ICON_PATHS",
    "_shop_detail_card_html", "render_shop_detail_cards",
    "render_suggestion_detail_cards",
]
CONSTANTS = [
    "_SHOP_DETAIL_PIN_SVG", "_SHOP_DETAIL_SHARE_SVG",
    "_SHOP_DETAIL_PLACE_CATEGORIES", "_SHOP_DETAIL_BREADCRUMBS",
]


def _main_category(row):
    url = str(row.get("url", ""))
    if "/eat-and-drink/" in url:
        return "Food & Drink"
    if "/shops/" in url:
        return "Shops"
    return "Other"


def _load_namespace():
    tree = ast.parse(APP.read_text(encoding="utf-8"))
    wanted = set(FUNCTIONS) | set(CONSTANTS)
    nodes = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in wanted:
            nodes.append(node)
        elif isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id in wanted for t in node.targets
        ):
            nodes.append(node)

    class Cfg:
        RESTAURANTS_SECTION = "eat-and-drink"
        SHOPS_SECTION = "shops"

    markdown_calls = []

    class FakeStreamlit:
        @staticmethod
        def markdown(value, unsafe_allow_html=False):
            markdown_calls.append(value)

    ns = {
        "html": html, "re": re, "pd": pd, "quote": quote, "urlparse": urlparse,
        "config": Cfg, "st": FakeStreamlit, "MARKDOWN": markdown_calls,
        "SITE_URL": "https://preprod.livli.com/hammersmith/en",
        "title_of": lambda row: str(row.get("title", "")),
        "main_category": _main_category,
        "get_page_url": lambda row: str(row.get("url", "")),
        "norm": lambda text: re.sub(r"[^a-z0-9 ]", " ", str(text).lower()).strip(),
        "_has_any": lambda text, words, exact=None: any(w in text for w in words),
        "shop_categories": lambda title: ["Footwear", "Menswear"]
        if title == "Foot Locker" else [],
        "image_tag": lambda title, cat, href=None: (
            f'<a class="card-image-link" href="{html.escape(href or "", quote=True)}">'
            f'<div class="card-media"><img class="shop-photo" src="p.jpg" '
            f'alt="{html.escape(title, quote=True)}"></div></a>'
        ),
        "shop_logo_html": lambda title: '<span class="shop-logo-badge"></span>',
    }
    exec(compile(ast.Module(nodes, []), str(APP), "exec"), ns)
    return ns


NS = _load_namespace()
BASE = "https://preprod.livli.com/hammersmith/en"


def row(title="Test Shop", section="shops", **extra):
    data = {
        "title": title,
        "url": f"{BASE}/{section}/{title.lower().replace(' ', '-')}",
        "content": "",
    }
    data.update(extra)
    return pd.Series(data)


def card(r, href=None):
    return NS["_shop_detail_card_html"](r, href=href)


class CardStructureTests(unittest.TestCase):
    def setUp(self):
        self.full = row(
            "Wasabi", "eat-and-drink",
            business_phone="020 8741 0355",
            business_website="www.wasabi.uk.com",
            business_floor="Floor 1",
            business_opening_hours="Monday - Saturday: 06:30 AM - 09:30 PM",
            business_tags="Lunch",
            content="Inspired by popular Japanese cuisine. " * 3,
        )
        self.html = card(self.full)

    def test_all_screenshot_sections_are_present(self):
        for fragment in (
            'class="shop-detail-card"', 'class="shop-detail-crumbs"',
            'class="shop-detail-photo"', 'class="shop-detail-tags"',
            "<li>Lunch</li>", 'href="tel:02087410355"', "020 8741 0355",
            'href="https://www.wasabi.uk.com"',
            "Monday - Saturday: 06:30 AM - 09:30 PM", "Floor 1",
            "View on map", "View Details", "shop-detail-share",
            'class="shop-detail-panel"',
        ):
            self.assertIn(fragment, self.html)

    def test_breadcrumb_uses_site_wording(self):
        self.assertIn("Eat &amp; Drink", self.html)
        shops = card(row("Clarks"))
        self.assertIn("<span>Shops</span>", shops)

    def test_markup_is_one_contiguous_block(self):
        self.assertNotIn("\n", self.html)
        self.assertNotIn("\r", self.html)

    def test_full_description_is_shown_without_truncation(self):
        long_row = row("Wasabi", "eat-and-drink", content="word " * 120)
        out = card(long_row)
        self.assertNotIn("Read more", out)
        self.assertNotIn("…", out)
        self.assertEqual(out.count("word"), 120)

    def test_each_opening_hours_line_is_on_its_own_line(self):
        out = card(row(
            "Wasabi", "eat-and-drink",
            business_opening_hours="Monday - Saturday: 06:30 AM - 09:30 PM · Sunday: 08:00 AM - 06:00 PM",
        ))
        self.assertIn(
            "Monday - Saturday: 06:30 AM - 09:30 PM<br>Sunday: 08:00 AM - 06:00 PM", out
        )

    def test_share_link_is_encoded_mailto(self):
        shared = card(row("Tom & Jerry's"))
        self.assertIn('href="mailto:?subject=Tom%20%26%20Jerry%27s&amp;body=', shared)
        self.assertIn("https%3A%2F%2Fpreprod.livli.com", shared)

    def test_suggestion_uses_tracked_href_for_links(self):
        tracked = "?go=x&sq=shoes&r=SIMILAR_CATEGORY&t=2"
        out = card(row("Clarks"), href=tracked)
        self.assertIn('class="shop-detail-link" href="?go=x&amp;sq=shoes', out)


class MissingDataTests(unittest.TestCase):
    def test_missing_details_are_left_out_not_marked_not_listed(self):
        out = card(row("Clarks"))
        self.assertNotIn("not listed", out.lower())
        self.assertNotIn("shop-detail-floor", out)
        self.assertIn("View on map", out)

    def test_floor_zero_is_shown_as_floor_0(self):
        for raw in ("0", "Floor 0", "Ground", "Ground Floor", 0.0):
            out = card(row("EE", business_floor=raw))
            self.assertIn(">Floor 0<", out, raw)
            self.assertNotIn("Ground", out, raw)

    def test_other_categories_skip_place_block(self):
        out = card(row("Events", "events"))
        self.assertNotIn("View on map", out)
        self.assertNotIn("not listed", out)
        self.assertIn("View Details", out)

    def test_map_button_prefers_real_map_url(self):
        out = card(row("Clarks", business_map_url="https://maps.example.com/clarks"))
        self.assertIn('class="shop-detail-map-btn" href="https://maps.example.com/clarks"', out)


class OriginalSiteStyleTests(unittest.TestCase):
    def test_website_shows_full_path_like_original(self):
        out = card(row("H&M", business_website="https://www2.hm.com/en_gb/index.html"))
        self.assertIn(">www2.hm.com/en_gb/index.html</a>", out)

    def test_social_icons_only_for_links_that_exist(self):
        out = card(row(
            "H&M", business_website="https://www2.hm.com/en_gb/index.html",
            content="Follow us https://www.facebook.com/hm and https://www.instagram.com/hm",
        ))
        self.assertIn("shop-detail-socials", out)
        self.assertIn("Facebook for H&amp;M", out)
        self.assertIn("Instagram for H&amp;M", out)
        self.assertNotIn("Pinterest for", out)
        self.assertIn(">www2.hm.com", out)

    def test_social_link_is_never_mistaken_for_the_website(self):
        out = card(row("Foo", content="https://www.facebook.com/foo"))
        self.assertNotIn(">www.facebook.com/foo</a>", out)

    def test_no_icon_row_when_nothing_to_link(self):
        self.assertNotIn("shop-detail-socials", card(row("Clarks")))


class HostileInputTests(unittest.TestCase):
    def test_title_and_description_are_escaped(self):
        evil = row(
            '<script>alert(1)</script>"', "shops",
            content='<img src=x onerror=alert(1)> Tom <b>bold</b>',
        )
        out = card(evil)
        self.assertNotIn("<script", out.lower())
        self.assertNotIn("<img src=x", out)
        self.assertNotIn("<b>", out)
        self.assertIn("&lt;script&gt;", out)

    def test_dangerous_url_schemes_are_dropped(self):
        evil = row(
            "Clarks",
            business_website="javascript:alert(1)",
            business_map_url="javascript:alert(2)",
            business_image_url="data:text/html;base64,AAAA",
            business_logo_url="javascript:alert(3)",
        )
        out = card(evil)
        self.assertNotIn("javascript:", out.lower())
        self.assertNotIn("data:text/html", out.lower())
        self.assertNotIn("not listed", out)

    def test_attribute_breakout_in_urls_is_escaped(self):
        evil = row("Clarks", business_website='https://x.example.com/"onmouseover="alert(1)')
        out = card(evil)
        self.assertNotIn('"onmouseover="', out)

    def test_phone_is_reduced_to_digits_in_tel_link(self):
        out = card(row("Clarks", business_phone='020 1234 5678"><script>'))
        self.assertNotIn("<script", out.lower())
        self.assertRegex(out, r'href="tel:[0-9+]+"')

    def test_external_links_have_noopener(self):
        out = card(row("Clarks", business_website="www.clarks.co.uk"))
        for anchor in re.findall(r"<a [^>]*target=\"_blank\"[^>]*>", out):
            self.assertIn("noopener noreferrer", anchor)

    def test_oversized_content_does_not_explode(self):
        out = card(row("Clarks", content="x " * 500000))
        self.assertLess(len(out), 20000 + 1000000)
        self.assertNotIn("\n", out)


class RenderTests(unittest.TestCase):
    def setUp(self):
        NS["MARKDOWN"].clear()

    def test_render_emits_one_card_per_row_and_caps_at_limit(self):
        frame = pd.DataFrame([dict(row(f"Shop {i}")) for i in range(40)])
        NS["render_shop_detail_cards"](frame)
        self.assertEqual(len(NS["MARKDOWN"]), 32)
        self.assertTrue(all(c.startswith('<article class="shop-detail-card">') for c in NS["MARKDOWN"]))

    def test_suggestions_render_cards_even_when_row_missing_from_directory(self):
        items = [{
            "title": "Ghost Shop", "url": f"{BASE}/shops/ghost", "category": "Shops",
            "description": "Not in directory", "reason": "SIMILAR_CATEGORY", "tier": 2,
        }]
        directory = pd.DataFrame([dict(row("Clarks"))])
        NS["render_suggestion_detail_cards"](items, "shoes", directory)
        self.assertEqual(len(NS["MARKDOWN"]), 1)
        self.assertIn("Ghost Shop", NS["MARKDOWN"][0])
        self.assertIn("?go=", NS["MARKDOWN"][0])


class ShippedDataTests(unittest.TestCase):
    """Cards built from the real CSVs (browser details merged like app.py)."""

    @classmethod
    def setUpClass(cls):
        import sys
        sys.path.insert(0, str(PROJECT))
        import merge_browser_data  # pandas + local modules only

        data = pd.read_csv(PROJECT / "livli_search_data_clean.csv").fillna("")
        browser = pd.read_csv(PROJECT / "livli_restaurant_pages_browser.csv").fillna("")
        cls.data = merge_browser_data.attach_browser_details(data, browser)

    def test_wasabi_card_carries_scraped_phone_hours_floor(self):
        wasabi = self.data[self.data["title"] == "Wasabi"].iloc[0]
        out = card(wasabi)
        self.assertIn("020 8741 0355", out)
        self.assertIn("wasabi.uk.com", out)
        self.assertIn("06:30 AM - 09:30 PM", out)
        self.assertIn("Floor 0, 1", out)

    def test_every_shop_and_restaurant_builds_a_safe_contiguous_card(self):
        pages = self.data[self.data["url"].str.contains("/shops/|/eat-and-drink/")]
        self.assertGreaterEqual(len(pages), 20)
        for _, page in pages.iterrows():
            out = card(page)
            self.assertNotIn("\n", out, page["title"])
            self.assertNotIn("<script", out.lower(), page["title"])
            self.assertTrue(out.endswith("</article>"))


if __name__ == "__main__":
    unittest.main()