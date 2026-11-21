import threading
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import pandas as pd

import app


class SearchApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app.app)

    def test_search_returns_frontend_card_data(self):
        response = self.client.get("/api/search", params={"q": "coffee"})

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertGreater(payload["resultCount"], 0)
        self.assertTrue(
            {"title", "category", "url", "description", "imageUrl"}
            <= payload["results"][0].keys()
        )

    def test_search_rejects_oversized_query(self):
        response = self.client.get("/api/search", params={"q": "x" * 121})

        self.assertEqual(response.status_code, 422)

    def test_homepage_uses_scraped_content_without_admin_storage(self):
        response = self.client.get("/api/homepage")

        self.assertEqual(response.status_code, 200)
        homepage = response.json()
        self.assertEqual(
            [item["title"] for item in homepage["categories"]],
            ["Shops", "Food & Drink", "Services", "Offers & Events"],
        )
        self.assertTrue(homepage["banners"])
        self.assertTrue(homepage["featuredShops"])
        self.assertTrue(homepage["popularRestaurants"])
        self.assertTrue(
            all(item["category"] == "Shops" for item in homepage["featuredShops"])
        )

    def test_admin_api_routes_are_removed(self):
        response = self.client.get("/api/admin/content")

        self.assertEqual(response.status_code, 404)
        self.assertNotIn("/api/admin/content", app.app.openapi()["paths"])

    def test_autocomplete_narrows_from_title_prefix_to_category_matches(self):
        single_letter = self.client.get("/api/suggest", params={"q": "p"})
        two_letters = self.client.get("/api/suggest", params={"q": "pi"})
        partial_product = self.client.get("/api/suggest", params={"q": "piz"})
        full_product = self.client.get("/api/suggest", params={"q": "pizza"})

        self.assertEqual(single_letter.status_code, 200)
        self.assertEqual(
            [row["title"] for row in single_letter.json()["results"]],
            ["Primark"],
        )
        self.assertEqual(two_letters.status_code, 200)
        self.assertEqual(partial_product.status_code, 200)
        self.assertEqual(full_product.status_code, 200)
        for response in (two_letters, partial_product, full_product):
            results = response.json()["results"]
            self.assertTrue(results)
            self.assertTrue(
                all(row["category"] == "Food & Drink" for row in results)
            )

    def test_autocomplete_returns_all_single_letter_matches(self):
        frame = pd.DataFrame(
            [
                {
                    "title": f"Alpha Shop {index}",
                    "url": f"https://example.test/shops/alpha-{index}",
                    "content": "",
                    "category": "Shops",
                }
                for index in range(12)
            ]
        )

        results = app.engine.autocomplete_data(frame, "a")

        self.assertEqual(len(results), 12)

    def test_smart_search_uses_fuzzy_match_for_typo_and_keeps_relevant_category(self):
        with patch("app.engine.start_warmup"):
            response = self.client.get(
                "/api/smart-search",
                params={"q": "pizaa"},
            )

        self.assertEqual(response.status_code, 200)
        results = response.json()["results"]
        self.assertTrue(results)
        self.assertTrue(
            all(item["category"] == "Food & Drink" for item in results)
        )

    def test_smart_search_limits_results_to_the_query_intent(self):
        source_by_url = {
            app.engine.get_page_url(row): row
            for _, row in app.directory.iterrows()
        }
        cases = {
            "pizza": lambda row: app.engine.main_category(row) == "Food & Drink",
            "coffee": lambda row: "coffee" in app.engine.page_labels(row).split(),
            "trainers": lambda row: bool(
                {"footwear", "sport", "sports"}
                & set(app.engine.page_labels(row).split())
            ),
            "bank": lambda row: "bank" in app.engine.page_labels(row).split(),
            "furniture": lambda row: bool(
                {"home", "decor"} & set(app.engine.page_labels(row).split())
            ),
        }

        with patch("app.engine.start_warmup"):
            for query, is_relevant in cases.items():
                with self.subTest(query=query):
                    response = self.client.get(
                        "/api/smart-search", params={"q": query}
                    )

                    self.assertEqual(response.status_code, 200)
                    results = response.json()["results"]
                    self.assertTrue(results, f"No results returned for {query}")
                    self.assertTrue(
                        all(is_relevant(source_by_url[row["url"]]) for row in results),
                        f"Smart search returned unrelated results for {query}: "
                        f"{[row['title'] for row in results]}",
                    )
                    expected_count = sum(
                        is_relevant(row) for row in source_by_url.values()
                    )
                    self.assertEqual(len(results), expected_count)

    def test_suggestion_redirect_only_allows_livat_https_urls(self):
        external = self.client.get(
            "/api/click",
            params={"url": "https://example.com/"},
            follow_redirects=False,
        )
        nonstandard_port = self.client.get(
            "/api/click",
            params={"url": "https://preprod.livli.com:444/"},
            follow_redirects=False,
        )
        with patch("app.engine.log_event") as log_event:
            allowed = self.client.get(
                "/api/click",
                params={"url": "https://preprod.livli.com/hammersmith/en"},
                follow_redirects=False,
            )

        self.assertEqual(external.status_code, 400)
        self.assertEqual(nonstandard_port.status_code, 400)
        self.assertEqual(allowed.status_code, 303)
        self.assertEqual(
            allowed.headers["location"],
            "https://preprod.livli.com/hammersmith/en",
        )
        log_event.assert_called_once()


class DynamicEmbeddingCacheTests(unittest.TestCase):
    def test_content_changes_schedule_new_embeddings_once_per_corpus(self):
        original_state = app.engine._AI_STATE
        app.engine._AI_STATE = {
            "lock": threading.Lock(),
            "started": False,
            "ready": False,
            "failed": False,
            "warming_key": None,
            "failed_key": None,
            "encode": None,
            "model_name": "",
            "doc_emb": None,
            "key": None,
        }
        try:
            with patch("search_engine.threading.Thread") as thread:
                app.engine.start_warmup(("Old listing. Shops.",))
                app.engine.start_warmup(("New listing. Shops.",))
                app.engine.start_warmup(("New listing. Shops.",))
            self.assertEqual(thread.call_count, 2)
            self.assertEqual(
                app.engine.ai_state()["warming_key"],
                app.engine.texts_key(("New listing. Shops.",)),
            )
        finally:
            app.engine._AI_STATE = original_state


if __name__ == "__main__":
    unittest.main()
