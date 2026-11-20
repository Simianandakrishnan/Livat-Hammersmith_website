"""Regression and static checks for app.py and the reused scripts.

Streamlit is not required: app.py is parsed (not run), and the embedding
warm-up functions are extracted and executed against a fake ``st`` module.
"""

import ast
import threading
import time
import unittest
from pathlib import Path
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


if __name__ == "__main__":
    unittest.main()
