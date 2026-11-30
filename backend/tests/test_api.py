import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from fastapi.testclient import TestClient

import cache_manager
from app import main


class SearchApiTests(unittest.TestCase):
    def setUp(self):
        cache_manager.reset_process_state()
        self.addCleanup(cache_manager.reset_process_state)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_path = Path(self.temp_dir.name) / "search.csv"
        pd.DataFrame(
            [
                {
                    "title": "Costa Coffee",
                    "url": "https://preprod.livli.com/hammersmith/en/eat-and-drink/costa-coffee",
                    "content": "Coffee, tea, and snacks at Livat Hammersmith.",
                    "content_status": "Available",
                },
                {
                    "title": "JD Sports",
                    "url": "https://preprod.livli.com/hammersmith/en/shops/jd-sports",
                    "content": "Sportswear and trainers.",
                    "content_status": "Available",
                },
            ]
        ).to_csv(self.data_path, index=False)
        self.data_file_patch = patch.object(main, "DATA_FILE", self.data_path)
        self.data_file_patch.start()
        self.addCleanup(self.data_file_patch.stop)
        self.addCleanup(self.temp_dir.cleanup)
        self.client = TestClient(main.app)

    def test_health_reports_available_data_and_model_status(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["resultCount"], 2)
        self.assertTrue(response.json()["dataLoaded"])

    def test_get_search_matches_react_listing_shape(self):
        response = self.client.get("/search", params={"q": "costa"})
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["query"], "costa")
        self.assertEqual(payload["resultCount"], 1)
        self.assertEqual(payload["results"][0]["title"], "Costa Coffee")
        self.assertEqual(payload["results"][0]["category"], "Food & Drink")
        self.assertTrue(
            {
                "title", "category", "url", "description", "content",
                "imageUrl", "logoUrl", "labels", "active",
            }.issubset(payload["results"][0])
        )
        self.assertIn("suggestions", payload)

    def test_search_includes_a_safe_shop_image_mapping(self):
        url = "https://preprod.livli.com/hammersmith/en/eat-and-drink/costa-coffee"
        key = main.shop_logos.page_key(url)
        with patch.object(main.shop_logos, "read_logo_file", return_value={}):
            with patch.object(
                main.shop_logos,
                "read_photo_file",
                return_value={key: "https://images.example.com/costa.jpg"},
            ):
                response = self.client.get("/search", params={"q": "costa"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["results"][0]["imageUrl"], "https://images.example.com/costa.jpg")

    def test_search_separates_shop_photo_and_logo_and_uses_base_lidl_description(self):
        lidl_url = "https://preprod.livli.com/hammersmith/en/shops/lidl"
        duplicate_url = "https://preprod.livli.com/hammersmith/en/shops/lidl-1"
        pd.DataFrame(
            [
                {
                    "title": "Lidl",
                    "url": lidl_url,
                    "content": "Lidl offers quality products at low prices.",
                    "content_status": "Available",
                },
                {
                    "title": "Lidl-1",
                    "url": duplicate_url,
                    "content": "Opening Hours Test",
                    "content_status": "Available",
                },
            ]
        ).to_csv(self.data_path, index=False)
        key = main.shop_logos.page_key(duplicate_url)
        logo_url = "https://images.example.com/lidl-logo.jpg"
        photo_url = "https://images.example.com/lidl-store.jpg"
        with patch.object(main.shop_logos, "read_logo_file", return_value={key: logo_url}):
            with patch.object(main.shop_logos, "read_photo_file", return_value={key: photo_url}):
                response = self.client.get("/search", params={"q": "Lidl-1"})

        self.assertEqual(response.status_code, 200)
        result = next(item for item in response.json()["results"] if item["title"] == "Lidl-1")
        self.assertEqual(result["imageUrl"], photo_url)
        self.assertEqual(result["logoUrl"], logo_url)
        self.assertIn("quality products at low prices", result["description"])
        self.assertNotIn("Opening Hours Test", result["description"])

    def test_shop_logo_is_not_used_as_photo_when_photo_is_missing(self):
        url = "https://preprod.livli.com/hammersmith/en/eat-and-drink/costa-coffee"
        key = main.shop_logos.page_key(url)
        logo_url = "https://images.example.com/costa-logo.jpg"
        with patch.object(main.shop_logos, "read_logo_file", return_value={key: logo_url}):
            with patch.object(main.shop_logos, "read_photo_file", return_value={}):
                response = self.client.get("/search", params={"q": "costa"})

        self.assertEqual(response.status_code, 200)
        result = response.json()["results"][0]
        self.assertEqual(result["imageUrl"], "")
        self.assertEqual(result["logoUrl"], logo_url)

    def test_shop_descriptions_remove_scrape_metadata_and_empty_placeholders(self):
        pd.DataFrame(
            [
                {
                    "title": "O2",
                    "url": "https://preprod.livli.com/hammersmith/en/shops/o2",
                    "content": (
                        "www.o2.co.uk Opening Hours We offer mobile plans. "
                        "Livat Hammersmith info@livat.com O2 | Home"
                    ),
                    "content_status": "Available",
                },
                {
                    "title": "Primark",
                    "url": "https://preprod.livli.com/hammersmith/en/shops/primark",
                    "content": (
                        "www.primark.com Opening Hours Livat Hammersmith "
                        "info@livat.com Primark | Home"
                    ),
                    "content_status": "Available",
                },
            ]
        ).to_csv(self.data_path, index=False)
        with patch.object(main.shop_logos, "read_logo_file", return_value={}):
            with patch.object(main.shop_logos, "read_photo_file", return_value={}):
                o2 = self.client.get("/search", params={"q": "O2"}).json()["results"][0]
                primark = self.client.get("/search", params={"q": "Primark"}).json()["results"][0]

        self.assertEqual(o2["description"], "We offer mobile plans.")
        self.assertEqual(primark["description"], "")

    def test_get_search_accepts_query_alias(self):
        response = self.client.get("/search", params={"query": "JD"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["results"][0]["title"], "JD Sports")

    def test_post_smart_search_returns_hybrid_status_and_next_shape(self):
        with patch(
            "app.search.start_warmup"
        ):
            response = self.client.post(
                "/search",
                json={"query": "coffee", "mode": "smart", "limit": 5},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["mode"], "smart")
        self.assertTrue(payload["pending"])
        self.assertEqual(payload["results"][0]["title"], "Costa Coffee")
        self.assertIn("TF-IDF", payload["note"])
        self.assertIn("fuzzy matching", payload["note"])

    def test_cors_preflight_allows_local_next_frontend(self):
        response = self.client.options(
            "/search",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.headers["access-control-allow-origin"], "http://localhost:3000"
        )

    def test_cors_preflight_allows_local_react_frontend(self):
        response = self.client.options(
            "/search",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.headers["access-control-allow-origin"], "http://localhost:5173"
        )

    def test_search_rejects_blank_query_and_unknown_mode(self):
        blank = self.client.get("/search", params={"q": "   "})
        unknown = self.client.get("/search", params={"q": "coffee", "mode": "other"})
        self.assertEqual(blank.status_code, 422)
        self.assertEqual(unknown.status_code, 422)


if __name__ == "__main__":
    unittest.main()
