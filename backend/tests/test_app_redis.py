"""App-level tests: changed CSV content reaches search through Redis, and
Smart Search builds embeddings for the NEW content.

These run the REAL code of app.py (everything above its page layout) with the
real Streamlit library, a fake Redis, and a tiny fake AI model.
"""

import ast
import json
import re
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from tests.support import BASE, PROJECT, TempProject
from tests.test_pipeline import PipelineBase
import cache_manager
import config
import refresh_pipeline as rp

APP = PROJECT / "app.py"
SHOP = f"{BASE}/shops/"

CONCEPTS = [
    {"sneakers", "trainers", "footwear", "shoes", "running"},
    {"coffee", "espresso", "latte", "cakes"},
    {"dress", "fashion", "clothes", "jacket"},
]


def fake_encoder(counter):
    """A deterministic 'AI model': texts about the same idea get similar vectors."""
    def encode(texts):
        counter["batches"] += 1
        vectors = []
        for text in texts:
            words = set(re.findall(r"[a-z]+", str(text).lower()))
            vec = [1.0 if words & concept else 0.0 for concept in CONCEPTS] + [0.05]
            vectors.append(vec)
        arr = np.array(vectors, dtype="float32")
        return arr / np.linalg.norm(arr, axis=1, keepdims=True)

    def query_aware(texts):
        return encode(texts)
    return query_aware


def row(slug, title, content):
    return {"title": title, "url": SHOP + slug, "content": content, "content_status": "Available"}


ZARA = row("zara", "Zara", "Fashion store with dresses, jackets and clothes for everyone.")
COSTA = row("costa", "Costa", "Coffee, espresso and cakes served all day long here.")
NIKE = row("nike", "Sneaker Hub", "Running trainers and sneakers for every athlete and runner.")


def write_csv(rows):
    pd.DataFrame(rows).to_csv(config.DATA_FILE, index=False)


def load_app():
    """Execute app.py up to (not including) its page layout; return its namespace."""
    src = APP.read_text(encoding="utf-8").replace("\r\n", "\n")
    marker = "\n# ------------------------------------------------------------\n# SESSION STATE"
    ns = {"__name__": "app_under_test", "__file__": str(APP.resolve())}
    exec(compile(src[: src.index(marker)], str(APP.resolve()), "exec"), ns)
    tree = ast.parse(src)
    wanted = {"_build_search_records", "build_search_records"}
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in wanted]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "records", "exec"), ns)
    return ns


def directory_of(ns):
    data = ns["load_data"]()
    return data[data.apply(ns["is_directory_page"], axis=1)].reset_index(drop=True)


class CountingReads:
    """Count how many times the CSV is really read from disk."""

    def __init__(self, test):
        self.n = 0
        real = pd.read_csv

        def counting(*args, **kwargs):
            self.n += 1
            return real(*args, **kwargs)

        patcher = mock.patch.object(pd, "read_csv", counting)
        patcher.start()
        test.addCleanup(patcher.stop)


class AppRedisBase(unittest.TestCase):
    def setUp(self):
        self.p = TempProject()
        self.addCleanup(self.p.cleanup)
        write_csv([ZARA, COSTA])
        self.ns = load_app()


class CsvCacheTests(AppRedisBase):
    def test_second_load_comes_from_redis_not_from_the_csv(self):
        reads = CountingReads(self)
        first, second = self.ns["load_data"](), self.ns["load_data"]()
        self.assertEqual(reads.n, 1)
        self.assertEqual(len(first), 2)
        pd.testing.assert_frame_equal(first, second)
        keys = [k.decode() for k in self.p.redis.client.scan_iter("livat:data:sig:*")]
        self.assertEqual(len(keys), 1)

    def test_redis_result_is_identical_to_a_direct_csv_read(self):
        direct = self.ns["_read_search_csv"]()
        self.ns["load_data"]()                      # fills Redis
        pd.testing.assert_frame_equal(self.ns["load_data"](), direct)

    def test_changed_csv_is_picked_up_without_restart(self):
        self.assertEqual(len(self.ns["load_data"]()), 2)
        write_csv([ZARA, COSTA, NIKE])              # the pipeline swapped in a new file
        data = self.ns["load_data"]()               # same running app, no restart
        self.assertEqual(len(data), 3)
        self.assertIn("Sneaker Hub", data["title"].tolist())

    def test_deleted_page_disappears_after_the_csv_changes(self):
        self.ns["load_data"]()
        write_csv([COSTA])
        self.assertEqual(self.ns["load_data"]()["title"].tolist(), ["Costa"])

    def test_pipeline_style_invalidation_removes_old_entries_but_keeps_fallback(self):
        self.ns["load_data"]()
        self.p.redis.invalidate_data()
        left = sorted(k.decode() for k in self.p.redis.client.scan_iter("livat:*"))
        self.assertEqual(left, ["livat:data:last_good"])
        self.assertEqual(len(self.ns["load_data"]()), 2)       # simply re-read and re-cached

    def test_cached_csv_expires_after_its_ttl(self):
        with mock.patch.object(config, "CSV_CACHE_TTL_SECONDS", 1):
            self.ns["load_data"]()
        key = next(self.p.redis.client.scan_iter("livat:data:sig:*"))
        self.assertIn(self.p.redis.client.ttl(key), (0, 1))
        time.sleep(1.2)
        reads = CountingReads(self)
        self.ns["load_data"]()
        self.assertEqual(reads.n, 1)                           # expired -> read again

    def test_default_ttl_matches_config(self):
        self.ns["load_data"]()
        key = next(self.p.redis.client.scan_iter("livat:data:sig:*"))
        ttl = self.p.redis.client.ttl(key)
        self.assertTrue(0 < ttl <= config.CSV_CACHE_TTL_SECONDS)

    def test_unreadable_csv_falls_back_to_last_good_copy(self):
        self.ns["load_data"]()
        write_csv([ZARA, COSTA, NIKE])              # new signature, so not cached yet

        def broken():
            raise ValueError("cannot read (simulated)")

        self.ns["_read_search_csv"] = broken
        data = self.ns["load_data"]()
        self.assertEqual(len(data), 2)              # last good copy, app keeps working

    def test_missing_csv_gives_an_empty_table_then_loads_when_it_appears(self):
        config.DATA_FILE.unlink()
        self.assertTrue(self.ns["load_data"]().empty)
        write_csv([ZARA])
        self.assertEqual(len(self.ns["load_data"]()), 1)
        self.assertEqual(self.ns["load_data"]().columns.tolist(), self.ns["DATA_COLUMNS"])

    def test_empty_result_never_overwrites_the_last_good_copy(self):
        self.ns["load_data"]()
        config.DATA_FILE.unlink()
        self.ns["load_data"]()
        self.assertIsNotNone(self.p.redis.get_json("data:last_good"))
        self.assertEqual(len(self.p.redis.get_json("data:last_good")["rows"]), 2)


class RedisOutageTests(AppRedisBase):
    def test_app_data_functions_work_with_redis_switched_off(self):
        self.p.redis_down()
        reads = CountingReads(self)
        data = self.ns["load_data"]()
        self.ns["load_data"]()
        self.assertEqual(len(data), 2)
        self.assertEqual(reads.n, 2)                # no cache: simply read each time
        directory = data[data.apply(self.ns["is_directory_page"], axis=1)].reset_index(drop=True)
        self.assertEqual(len(self.ns["build_search_records"](directory)), 2)
        self.assertEqual(self.ns["click_counts"](), {})

    def test_app_recovers_when_redis_comes_back(self):
        down = self.p.redis_down(retry_seconds=0)
        self.ns["load_data"]()
        self.assertEqual(self.p.redis.key_count(), 0)
        # Redis "starts": same cache object now succeeds
        import fakeredis
        down._client_factory = lambda: fakeredis.FakeRedis(server=self.p._fake_server)
        self.ns["load_data"]()
        self.assertEqual(self.p.redis.key_count(), 2)       # data + last_good


class SearchRecordTests(AppRedisBase):
    def test_records_are_cached_and_identical_to_a_fresh_build(self):
        directory = directory_of(self.ns)
        first = self.ns["build_search_records"](directory)
        self.assertEqual(self.p.redis.key_count() >= 1, True)
        keys_before = sorted(k.decode() for k in self.p.redis.client.scan_iter("livat:records:*"))
        second = self.ns["build_search_records"](directory)
        self.assertEqual(first, second)
        self.assertEqual(second, self.ns["_build_search_records"](directory))
        self.assertEqual(len(keys_before), 1)

    def test_changed_content_gets_new_records_and_deleted_pages_vanish(self):
        old = self.ns["build_search_records"](directory_of(self.ns))
        write_csv([COSTA, NIKE])                    # Zara deleted, Sneaker Hub added
        new = self.ns["build_search_records"](directory_of(self.ns))
        self.assertNotEqual(old, new)
        titles = {record["t"] for record in new}
        self.assertEqual(titles, {"Costa", "Sneaker Hub"})
        self.assertEqual(len(list(self.p.redis.client.scan_iter("livat:records:*"))), 2)

    def test_records_expire(self):
        self.ns["build_search_records"](directory_of(self.ns))
        key = next(self.p.redis.client.scan_iter("livat:records:*"))
        self.assertTrue(0 < self.p.redis.client.ttl(key) <= config.CSV_CACHE_TTL_SECONDS)

    def test_records_payload_is_valid_json_for_the_browser_widget(self):
        records = self.ns["build_search_records"](directory_of(self.ns))
        decoded = json.loads(json.dumps(records, ensure_ascii=False))
        self.assertEqual(set(decoded[0]), {"t", "k", "u", "x", "l", "a"})


class ClickCountTests(AppRedisBase):
    def write_clicks(self, urls):
        config.EVENTS_LOG.write_text(
            "\n".join(json.dumps({"event": "suggestion_click", "url": u}) for u in urls) + "\n",
            encoding="utf-8")

    def test_counts_are_cached_for_a_minute_then_refreshed_on_invalidation(self):
        self.write_clicks(["a", "a", "b"])
        self.assertEqual(self.ns["click_counts"](), {"a": 2, "b": 1})
        self.write_clicks(["a", "a", "a", "b"])
        self.assertEqual(self.ns["click_counts"](), {"a": 2, "b": 1})     # still cached
        self.assertEqual(self.p.redis.client.ttl("livat:clicks") <= 60, True)
        self.p.redis.invalidate_data()
        self.assertEqual(self.ns["click_counts"](), {"a": 3, "b": 1})


class SmartSearchEmbeddingTests(AppRedisBase):
    """Changed CSV content -> Smart Search builds embeddings for the new content."""

    def setUp(self):
        super().setUp()
        self.counter = {"batches": 0, "model_loads": 0}
        encode = fake_encoder(self.counter)

        def build_encoder():
            self.counter["model_loads"] += 1
            return encode, "fake-model"

        self.ns["_build_encoder"] = build_encoder
        write_csv([ZARA, COSTA, NIKE])

    def wait_until_current(self, directory, timeout=5):
        state = self.ns["ai_state"]()
        texts = tuple(self.ns["page_text"](r) for _, r in directory.iterrows())
        key = self.ns["texts_key"](texts)
        end = time.time() + timeout
        while time.time() < end and not (state["ready"] and state["key"] == key):
            time.sleep(0.01)
        self.assertTrue(state["ready"] and state["key"] == key, "embeddings were not built in time")
        return state, key

    def start(self, directory):
        texts = tuple(self.ns["page_text"](r) for _, r in directory.iterrows())
        self.ns["start_warmup"](texts)

    def top_titles(self, directory, query):
        results, note, pending = self.ns["ai_search"](directory, query)
        return results["title"].tolist(), note, pending

    def test_meaning_search_finds_a_brand_new_page_after_a_refresh(self):
        # Before: the site only has Zara and Costa.
        write_csv([ZARA, COSTA])
        before = directory_of(self.ns)
        self.start(before)
        self.wait_until_current(before)
        titles, note, _ = self.top_titles(before, "footwear")
        self.assertNotIn("Sneaker Hub", titles)

        # The refresh publishes a CSV with a new shop (and deletes Zara).
        write_csv([COSTA, NIKE])
        after = directory_of(self.ns)
        self.start(after)
        state, key = self.wait_until_current(after)

        self.assertEqual(state["doc_emb"].shape[0], len(after))
        self.assertTrue(self.p.redis.client.exists(f"livat:emb:fake-model:{key}"))
        titles, note, pending = self.top_titles(after, "footwear")
        self.assertIn("semantic embeddings", note)
        self.assertFalse(pending)
        self.assertEqual(titles[0], "Sneaker Hub")      # found by MEANING ("footwear" is not in its text)
        self.assertNotIn("Zara", titles)                # deleted page is gone
        self.assertEqual(self.counter["model_loads"], 1)   # the model was not reloaded

    def test_old_embeddings_are_never_used_for_new_content(self):
        write_csv([ZARA, COSTA])
        before = directory_of(self.ns)
        self.start(before)
        self.wait_until_current(before)

        gate = threading.Event()
        real = self.ns["_build_encoder"]()[0]

        def slow_encode(texts):
            gate.wait(5)
            return real(texts)

        self.ns["ai_state"]()["encode"] = slow_encode
        write_csv([ZARA, COSTA, NIKE])
        after = directory_of(self.ns)
        self.start(after)                                # rebuild is now blocked on `gate`
        titles, note, pending = self.top_titles(after, "footwear")
        self.assertTrue(pending)                         # "still preparing"
        self.assertNotIn("semantic embeddings", note)    # stale vectors were NOT used
        self.assertIn("Sneaker Hub", titles)             # TF-IDF + fuzzy still show the new page
        gate.set()
        self.wait_until_current(after)
        _, note, pending = self.top_titles(after, "footwear")
        self.assertIn("semantic embeddings", note)
        self.assertFalse(pending)

    def test_unchanged_content_reuses_redis_embeddings_even_after_a_restart(self):
        directory = directory_of(self.ns)
        self.start(directory)
        self.wait_until_current(directory)
        batches = self.counter["batches"]

        cache_manager.reset_process_state()              # "restart the server"
        self.start(directory)
        self.wait_until_current(directory)
        self.assertEqual(self.counter["batches"], batches)   # no new AI work

    def test_going_back_to_old_content_reuses_the_old_embeddings(self):
        write_csv([ZARA, COSTA])
        small = directory_of(self.ns)
        self.start(small); self.wait_until_current(small)
        write_csv([ZARA, COSTA, NIKE])
        big = directory_of(self.ns)
        self.start(big); self.wait_until_current(big)
        batches = self.counter["batches"]
        write_csv([ZARA, COSTA])
        self.start(directory_of(self.ns)); self.wait_until_current(directory_of(self.ns))
        self.assertEqual(self.counter["batches"], batches)

    def test_search_still_works_when_redis_is_down(self):
        self.p.redis_down()
        directory = directory_of(self.ns)
        self.start(directory)
        state, _ = self.wait_until_current(directory)
        titles, note, _ = self.top_titles(directory, "footwear")
        self.assertEqual(titles[0], "Sneaker Hub")
        self.assertIn("semantic embeddings", note)


class TFIDFCacheTests(AppRedisBase):
    """The TF-IDF index is cached in the process state while the page text is unchanged."""

    def texts(self):
        ns = self.ns
        return tuple(ns["page_text"](r) for _, r in directory_of(ns).iterrows())

    def test_tfidf_index_is_cached_while_texts_are_unchanged(self):
        ns = self.ns
        texts = self.texts()
        first = ns["build_tfidf_index"](texts)
        state = ns["ai_state"]()
        self.assertIsNotNone(state["tfidf_index"])
        second = ns["build_tfidf_index"](texts)
        self.assertIs(first, second)
        self.assertIs(state["tfidf_index"], first)

    def test_tfidf_index_is_rebuilt_when_texts_change(self):
        ns = self.ns
        first = ns["build_tfidf_index"](self.texts())
        write_csv([ZARA, COSTA, NIKE])
        second = ns["build_tfidf_index"](self.texts())
        self.assertIsNot(first, second)


class PipelineToAppTests(PipelineBase):
    """Whole path: pipeline publishes -> Redis invalidated -> running app sees new data."""

    def setUp(self):
        super().setUp()
        self.ns = load_app()

    def test_running_app_sees_new_pages_after_a_refresh_and_old_cache_is_cleared(self):
        self.assertEqual(rp.run_refresh(), rp.EXIT_OK)
        self.assertEqual(len(self.ns["load_data"]()), 18)
        self.ns["build_search_records"](directory_of(self.ns))
        self.p.redis.set_json("emb:m:keepme", 1)

        self.site["shops"] = pd.concat(
            [self.site["shops"], pd.DataFrame({
                "title": ["Brand New Shop"], "url": [SHOP + "brand-new"],
                "content": ["A brand new shop that opened last week at the centre."]})],
            ignore_index=True)
        self.assertEqual(rp.run_refresh(), rp.EXIT_OK)

        status = self.status()
        self.assertTrue(status["redis_available"])
        self.assertGreaterEqual(status["redis_keys_removed"], 2)       # data + records
        self.assertEqual(status["added"], 1)
        keys = [k.decode() for k in self.p.redis.client.scan_iter("livat:*")]
        self.assertIn("livat:emb:m:keepme", keys)                     # embeddings are kept
        self.assertEqual([k for k in keys if k.startswith("livat:data:sig:")], [])
        self.assertEqual(len(self.ns["load_data"]()), 19)             # app, no restart
        self.assertIn("Brand New Shop", self.ns["load_data"]()["title"].tolist())

    def test_unchanged_refresh_keeps_the_cache(self):
        rp.run_refresh()
        self.ns["load_data"]()
        before = sorted(k.decode() for k in self.p.redis.client.scan_iter("livat:data:sig:*"))
        self.assertEqual(rp.run_refresh(), rp.EXIT_OK)
        self.assertEqual(self.status()["last_result"], "unchanged")
        after = sorted(k.decode() for k in self.p.redis.client.scan_iter("livat:data:sig:*"))
        self.assertEqual(before, after)

    def test_failed_refresh_leaves_cache_and_data_alone(self):
        rp.run_refresh()
        self.ns["load_data"]()
        before = sorted(k.decode() for k in self.p.redis.client.scan_iter("livat:*"))
        self.site = ConnectionError("network down")
        self.assertEqual(rp.run_refresh(), rp.EXIT_FAILED)
        self.assertEqual(sorted(k.decode() for k in self.p.redis.client.scan_iter("livat:*")), before)

    def test_refresh_succeeds_when_redis_is_down(self):
        self.p.redis_down()
        self.assertEqual(rp.run_refresh(), rp.EXIT_OK)
        self.assertFalse(self.status()["redis_available"])
        self.assertEqual(len(self.ns["load_data"]()), 18)             # app reads the CSV directly


if __name__ == "__main__":
    unittest.main()
