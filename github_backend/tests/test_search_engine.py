import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

import cache_manager
from app.search import ai_search, page_text, texts_key


class HybridSearchTests(unittest.TestCase):
    def setUp(self):
        cache_manager.reset_process_state()
        self.frame = pd.DataFrame(
            [
                {
                    "title": "Costa Coffee",
                    "url": "https://example.test/eat-and-drink/costa-coffee",
                    "content": "Coffee and tea.",
                },
                {
                    "title": "JD Sports",
                    "url": "https://example.test/shops/jd-sports",
                    "content": "Trainers and sportswear.",
                },
            ]
        )

    def tearDown(self):
        cache_manager.reset_process_state()

    def test_smart_search_uses_tfidf_and_fuzzy_when_model_is_unavailable(self):
        state = cache_manager.process_state()
        state.update(failed=True, ready=False, started=True)
        with patch("app.search.start_warmup"):
            results, note, pending = ai_search(self.frame, "cofee")

        self.assertFalse(pending)
        self.assertIn("TF-IDF", note)
        self.assertIn("fuzzy matching", note)
        self.assertEqual(results.iloc[0]["title"], "Costa Coffee")

    def test_smart_search_blends_semantic_scores_when_embeddings_are_ready(self):
        texts = tuple(page_text(row) for _, row in self.frame.iterrows())
        state = cache_manager.process_state()
        state.update(
            started=True,
            started_key=texts_key(texts),
            ready=True,
            failed=False,
            key=texts_key(texts),
            encode=lambda _: np.array([[1.0, 0.0]], dtype="float32"),
            doc_emb=np.array([[1.0, 0.0], [0.0, 1.0]], dtype="float32"),
        )

        results, note, pending = ai_search(self.frame, "coffee")

        self.assertFalse(pending)
        self.assertIn("semantic embeddings", note)
        self.assertIn("TF-IDF", note)
        self.assertEqual(results.iloc[0]["title"], "Costa Coffee")


if __name__ == "__main__":
    unittest.main()
