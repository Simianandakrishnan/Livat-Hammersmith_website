"""Regression and static checks for app.py and the reused scripts.

Streamlit is not required: app.py is parsed (not run), and the embedding
warm-up functions are extracted and executed against a fake ``st`` module.
"""

import ast
import html
import re
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import urlparse
from unittest import mock

import numpy as np
import pandas as pd

from tests.support import PROJECT, TempProject
import cache_manager
import clean_browser_data
import config

APP = PROJECT / "app.py"

# Every top-level function the ORIGINAL app.py defined (must all still exist).
ORIGINAL_FUNCTIONS = ['_build_encoder', '_candidate_rows', '_display_recent_searches', '_display_system_status', '_distance_km', '_env_flag', '_env_number', '_expand', '_fuzzy_score', '_has_any', '_img', '_make_item', '_query_terms', '_register_brands', '_remember_query', '_row_coordinates', '_similarity', '_spelling_sim', '_tier_category', '_tier_nearby', '_tier_partial', '_tier_spelling', '_truthy', '_unit', '_user_coordinates', '_warmup_worker', '_word_start', 'ai_search', 'ai_state', 'brand_match', 'build_search_records', 'build_suggestions', 'build_tfidf_index', 'click_counts', 'description_of', 'event_subcategory', 'food_subcategory', 'get_page_url', 'image_for', 'intent_match', 'is_active', 'is_directory_page', 'load_data', 'log_event', 'main_category', 'norm', 'page_labels', 'page_text', 'render_primary_cards', 'render_suggestion_cards', 'search_data', 'search_with_suggestions', 'service_subcategory', 'shop_categories', 'soundex', 'start_warmup', 'suggestions_payload', 'texts_key', 'title_of', 'wait_for_ai_model']


def parse_app():
    return ast.parse(APP.read_text(encoding="utf-8"))


def load_search_detail_functions():
    tree = parse_app()
    wanted = {
        "_clean_result_text",
        "_is_food_results_query",
        "_safe_external_url",
        "_search_result_details",
        "norm",
        "title_of",
    }
    nodes = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in wanted
    ]
    ns = {
        "html": html,
        "pd": pd,
        "re": re,
        "SITE_URL": "https://preprod.livli.com/hammersmith/en",
        "urlparse": urlparse,
        "brand_match": lambda query: (
            ("coffee shops and cafes", [])
            if "costa" in str(query).lower()
            else None
        ),
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "app_search_details", "exec"), ns)
    return ns


class StaticChecks(unittest.TestCase):
    def test_app_compiles(self):
        compile(APP.read_text(encoding="utf-8"), "app.py", "exec")

    def test_no_original_function_was_removed(self):
        names = {n.name for n in parse_app().body if isinstance(n, ast.FunctionDef)}
        self.assertEqual(sorted(set(ORIGINAL_FUNCTIONS) - names), [])

    def test_redis_is_the_only_cache_no_streamlit_caches_remain(self):
        src = APP.read_text(encoding="utf-8")
        self.assertNotIn("st.cache_data", src)
        self.assertNotIn("st.cache_resource", src)
        self.assertNotIn("lru_cache", src)
        self.assertIn("redis_cache.get_cache()", src)
        self.assertIn("config.CSV_CACHE_TTL_SECONDS", src)      # Redis expiry
        self.assertIn("file_signature(DATA_FILE)", src)         # key changes with the file

    def test_app_has_no_relative_data_paths_left(self):
        src = APP.read_text(encoding="utf-8")
        self.assertNotIn('"livli_search_data_clean.csv"', src)
        self.assertNotIn('CACHE_DIR = ".ai_cache"', src)


class SearchResultDetails(unittest.TestCase):
    def setUp(self):
        self.functions = load_search_detail_functions()
        self.details = self.functions["_search_result_details"]

    def test_ikea_hours_remain_separate_and_missing_floor_is_hidden(self):
        row = pd.Series(
            {
                "title": "IKEA Restaurant",
                "url": "https://preprod.livli.com/hammersmith/en/eat-and-drink/swedish-deli",
                "content": (
                    "www.ikea.com/gb/en/stores/hammersmith Opening Hours "
                    "Swedish Deli opening hours: Monday - Saturday: 8am - 730pm "
                    "Sunday: 9am - 4pm Hot Dog Bar opening hours: "
                    "Monday - Saturday: 12pm - 730pm Sunday: 12pm - 430pm "
                    "Livat Hammersmith hammersmith@livat.com"
                ),
            }
        )

        result = self.details(row)

        self.assertEqual(
            result["hours"].splitlines(),
            [
                "Swedish Deli: Monday - Saturday: 8am - 730pm; Sunday: 9am - 4pm",
                "Hot Dog Bar: Monday - Saturday: 12pm - 730pm; Sunday: 12pm - 430pm",
            ],
        )
        self.assertEqual(result["offerings"], ["Swedish Deli", "Hot Dog Bar"])
        self.assertEqual(result["location"], "")

    def test_description_strips_html_scripts_and_url_markup(self):
        row = pd.Series(
            {
                "title": "Chamber 9",
                "url": "https://preprod.livli.com/hammersmith/en/eat-and-drink/chamber9",
                "content": (
                    '<div>Chamber 9 | Home <script>alert("bad")</script>'
                    "<p>Freshly brewed milk tea and cold-pressed fruit drinks "
                    "served daily at this cafe.</p>"
                    '<a href="javascript:alert(1)">View Details</a></div>'
                ),
            }
        )

        description = self.details(row)["description"]

        self.assertIn("Freshly brewed milk tea", description)
        self.assertNotIn("<", description)
        self.assertNotIn("href=", description)
        self.assertNotIn("javascript:", description)
        self.assertNotIn("alert", description)

    def test_external_website_rejects_non_http_schemes(self):
        safe_url = self.functions["_safe_external_url"]

        self.assertEqual(safe_url("www.costa.co.uk"), "https://www.costa.co.uk")
        self.assertEqual(
            safe_url("https://www.wasabi.uk.com"),
            "https://www.wasabi.uk.com",
        )
        self.assertEqual(safe_url("javascript:alert(1)"), "")

    def test_coffee_queries_use_compact_results_unless_food_is_explicit(self):
        classify = self.functions["_is_food_results_query"]
        empty_results = pd.DataFrame()

        self.assertFalse(classify("coffee", empty_results))
        self.assertFalse(classify("Costa", empty_results))
        self.assertTrue(classify("food", empty_results))
        self.assertTrue(classify("coffee and food", empty_results))

    def test_browser_detail_content_supplies_metadata_without_replacing_description(self):
        row = pd.Series(
            {
                "title": "Wasabi",
                "url": "https://preprod.livli.com/hammersmith/en/eat-and-drink/wasabi",
                "content": (
                    "Inspired by popular Japanese cuisine, Wasabi serves a "
                    "Spicy Chicken Soumen or Chicken Katsu Curry."
                ),
                "business_detail_content": (
                    "Wasabi Lunch 020 8741 0355 www.wasabi.uk.com "
                    "Monday - Saturday: 06:30 AM - 09:30 PM "
                    "Sunday: 08:00 AM - 06:00 PM Floor0, 1"
                ),
            }
        )

        result = self.details(row)

        self.assertIn("Chicken Katsu Curry", result["description"])
        self.assertEqual(result["phone"], "020 8741 0355")
        self.assertEqual(result["website"], "https://www.wasabi.uk.com")
        self.assertIn("06:30 AM - 09:30 PM", result["hours"])
        self.assertEqual(result["location"], "Floor 0, 1")

    def test_structured_business_fields_are_sanitized_and_returned(self):
        row = pd.Series(
            {
                "title": "Sainsburys",
                "url": "https://preprod.livli.com/hammersmith/en/shops/sainsburys",
                "content": "Fresh food and everyday groceries.",
                "business_short_description": "Fresh food for everyday shopping.",
                "business_full_description": (
                    "Fresh food for everyday shopping. Quality products for customers."
                ),
                "business_products": "Bramley apples; Fruit & Veg; Hot food",
                "business_services": "Online shopping and collection",
                "business_opening_hours": (
                    "Monday - Saturday: 08:00 AM - 09:00 PM"
                ),
                "business_floor": "Floor 0",
                "business_phone": "020 1234 5678",
                "business_website": "www.example.com",
                "business_map_url": "javascript:alert(1)",
            }
        )

        result = self.details(row)

        self.assertEqual(
            result["products"],
            "Bramley apples; Fruit & Veg; Hot food",
        )
        self.assertEqual(result["services"], "Online shopping and collection")
        self.assertEqual(result["location"], "Floor 0")
        self.assertEqual(result["map_url"], "")
        self.assertEqual(
            result["short_description"],
            "Fresh food for everyday shopping",
        )
        self.assertIn("Quality products", result["full_description"])


def load_warmup_functions(cache_dir):
    """Exec the app's embedding functions with a fake streamlit."""
    tree = parse_app()
    wanted = {"ai_state", "texts_key", "start_warmup", "_warmup_worker"}
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in wanted]
    fake_st = mock.MagicMock()
    import functools

    def cache_resource(*args, **kwargs):
        """Like Streamlit: works bare (@st.cache_resource) or with arguments."""
        memoise = functools.lru_cache(maxsize=None)
        if args and callable(args[0]):
            return memoise(args[0])
        return memoise

    fake_st.cache_resource = cache_resource
    ns = {
        "st": fake_st, "threading": threading, "hashlib": __import__("hashlib"),
        "np": np, "cache_manager": cache_manager, "CACHE_DIR": str(cache_dir),
    }
    # ai_state is decorated with @st.cache_resource -> make it a memoised function.
    code = ast.Module(body=nodes, type_ignores=[])
    exec(compile(code, "app_warmup", "exec"), ns)
    return ns


class WarmupBehaviour(unittest.TestCase):
    def setUp(self):
        self.p = TempProject()          # also gives a fresh fake Redis + AI state
        self.ns = load_warmup_functions(self.p.root / ".ai_cache")
        self.encoder_loads = 0
        self.encoded_batches = []

        def build_encoder():
            self.encoder_loads += 1

            def encode(texts):
                self.encoded_batches.append(list(texts))
                return np.ones((len(texts), 3), dtype="float32")
            return encode, "fake-model"

        self.ns["_build_encoder"] = build_encoder

    def tearDown(self):
        self.p.cleanup()

    def wait_ready(self, timeout=5):
        state = self.ns["ai_state"]()
        end = time.time() + timeout
        while not (state["ready"] or state["failed"]) and time.time() < end:
            time.sleep(0.01)
        return state

    def test_new_data_rebuilds_embeddings_and_reuses_loaded_model(self):
        start = self.ns["start_warmup"]
        start(("a", "b"))
        state = self.wait_ready()
        self.assertTrue(state["ready"])
        self.assertEqual(state["doc_emb"].shape[0], 2)
        key1 = state["key"]

        start(("a", "b"))                      # same data: nothing happens
        self.assertEqual(len(self.encoded_batches), 1)

        start(("a", "b", "c"))                 # CSV changed
        self.assertFalse(state["ready"])       # old vectors are not used with new rows
        state = self.wait_ready()
        self.assertTrue(state["ready"])
        self.assertEqual(state["doc_emb"].shape[0], 3)
        self.assertNotEqual(state["key"], key1)
        self.assertEqual(state["key"], self.ns["texts_key"](("a", "b", "c")))
        self.assertEqual(self.encoder_loads, 1)  # model loaded ONCE

    def test_unchanged_content_after_restart_uses_disk_cache(self):
        self.ns["start_warmup"](("x", "y"))
        self.wait_ready()
        first_count = len(self.encoded_batches)
        # "Restart": brand-new process state, same Redis data.
        cache_manager.reset_process_state()
        ns2 = load_warmup_functions(self.p.root / ".ai_cache")
        ns2["_build_encoder"] = self.ns["_build_encoder"]
        ns2["start_warmup"](("x", "y"))
        state = ns2["ai_state"]()
        end = time.time() + 5
        while not state["ready"] and time.time() < end:
            time.sleep(0.01)
        self.assertTrue(state["ready"])
        self.assertEqual(len(self.encoded_batches), first_count)  # no new AI work

    def test_failed_encoder_sets_failed_and_next_change_retries(self):
        self.ns["_build_encoder"] = lambda: (None, "")
        self.ns["start_warmup"](("a",))
        state = self.wait_ready()
        self.assertTrue(state["failed"])
        self.ns["_build_encoder"] = lambda: ((lambda t: np.ones((len(t), 3), dtype="float32")), "m")
        self.ns["start_warmup"](("a", "b"))
        state = self.wait_ready()
        self.assertTrue(state["ready"])


class ExistingScriptRegression(unittest.TestCase):
    def test_clean_script_still_produces_the_shipped_clean_csv(self):
        out = Path(__import__("tempfile").mkdtemp()) / "out.csv"
        clean_browser_data.run(PROJECT / "livli_search_data.csv", out)
        new = pd.read_csv(out).fillna("")
        old = pd.read_csv(PROJECT / "livli_search_data_clean.csv").fillna("")
        self.assertTrue(new.equals(old))

    def test_shipped_embedding_cache_still_matches_row_count_format(self):
        # (the shipped .ai_cache file is kept; it is imported into Redis on first use)
        files = list((PROJECT / ".ai_cache").glob("emb_all-MiniLM-L6-v2_*.npy"))
        self.assertTrue(files)
        self.assertEqual(np.load(files[0]).shape[1], 384)


class SearchResultRenderingRegression(unittest.TestCase):
    def test_shops_listing_includes_food_and_drink_cards(self):
        from streamlit.testing.v1 import AppTest

        app = AppTest.from_file(str(APP))
        app.query_params["cat"] = "shops"
        app.run(timeout=90)

        self.assertFalse(app.exception)
        cards = [
            element.value
            for element in app.markdown
            if isinstance(element.value, str)
            and element.value.startswith('<div class="result-card result-card--')
        ]
        food_cards = [
            card
            for card in cards
            if any(
                name in card
                for name in ("Chamber 9", "Costa Coffee", "IKEA Restaurant", "Wasabi")
            )
        ]
        self.assertTrue(food_cards)
        self.assertTrue(
            all('class="result-description">' in card for card in food_cards)
        )

    def test_shop_search_results_are_detail_cards_with_contiguous_html(self):
        from streamlit.testing.v1 import AppTest

        app = AppTest.from_file(str(APP))
        app.query_params["q"] = "shoes"
        app.run(timeout=90)

        self.assertFalse(app.exception)
        cards = [
            element.value
            for element in app.markdown
            if isinstance(element.value, str)
            and element.value.startswith('<article class="shop-detail-card">')
        ]
        self.assertTrue(cards)
        self.assertTrue(all("\n" not in card for card in cards))
        self.assertTrue(
            any(
                "Foot Locker" in card
                and "<li>Footwear</li>" in card
                and "<li>Menswear</li>" in card
                and "View on map" in card
                for card in cards
            )
        )
        # The old small cards are no longer used for search results.
        self.assertFalse(
            any(
                isinstance(element.value, str)
                and element.value.startswith('<div class="result-card result-card--')
                for element in app.markdown
            )
        )

    def test_food_results_have_contiguous_rows_without_none_output(self):
        from streamlit.testing.v1 import AppTest

        app = AppTest.from_file(str(APP))
        app.query_params["q"] = "food"
        app.run(timeout=90)

        self.assertFalse(app.exception)
        markdown_values = [element.value for element in app.markdown]
        self.assertNotIn("`None`", markdown_values)
        rows = [
            value
            for value in markdown_values
            if isinstance(value, str)
            and value.startswith('<article class="shop-detail-card">')
        ]
        self.assertTrue(rows)
        self.assertTrue(all("\n" not in row for row in rows))
        self.assertTrue(all("View Details" in row for row in rows))

    def test_separate_business_search_keeps_its_own_rows_and_shops_search_uses_detail_cards(self):
        from streamlit.testing.v1 import AppTest

        app = AppTest.from_file(str(APP))
        app.query_params["business"] = "Wasabi"
        app.run(timeout=90)

        self.assertFalse(app.exception)
        business_rows = [
            element.value
            for element in app.markdown
            if isinstance(element.value, str)
            and element.value.startswith(
                '<article class="search-detail-row business-detail-row">'
            )
        ]
        self.assertTrue(business_rows)
        wasabi_row = next(row for row in business_rows if "Wasabi" in row)
        self.assertIn("020 8741 0355", wasabi_row)
        self.assertIn("wasabi.uk.com", wasabi_row)
        self.assertIn("Floor 0, 1", wasabi_row)
        self.assertIn("View Details", wasabi_row)

        app.query_params.clear()
        app.query_params["business"] = "Grocery"
        app.run(timeout=90)

        self.assertFalse(app.exception)
        grocery_rows = [
            element.value
            for element in app.markdown
            if isinstance(element.value, str)
            and element.value.startswith(
                '<article class="search-detail-row business-detail-row">'
            )
        ]
        grocery_names = {
            re.search(r"<h2>(.*?)</h2>", row).group(1)
            for row in grocery_rows
        }
        self.assertIn("Sainsburys", grocery_names)
        self.assertIn("Lidl", grocery_names)
        self.assertNotIn("Wasabi", grocery_names)
        self.assertNotIn("Lidl-1", grocery_names)

        app.query_params.clear()
        app.query_params["q"] = "Nike"
        app.run(timeout=90)

        self.assertFalse(app.exception)
        self.assertFalse(
            any(
                isinstance(element.value, str)
                and element.value.startswith(
                    '<article class="search-detail-row business-detail-row">'
                )
                for element in app.markdown
            )
        )
        self.assertTrue(
            any(
                isinstance(element.value, str)
                and element.value.startswith('<article class="shop-detail-card">')
                for element in app.markdown
            )
        )


if __name__ == "__main__":
    unittest.main()
