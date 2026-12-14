import os
import time
import unittest
from pathlib import Path

import numpy as np

from tests.support import TempProject
import cache_manager as cm
import config


class AtomicAndSignatureTests(unittest.TestCase):
    def setUp(self):
        self.p = TempProject()

    def tearDown(self):
        self.p.cleanup()

    def test_atomic_write_replaces_and_leaves_no_temp_file(self):
        target = self.p.root / "a.txt"
        cm.atomic_write_bytes(target, b"one")
        cm.atomic_write_bytes(target, b"two")
        self.assertEqual(target.read_bytes(), b"two")
        self.assertEqual([f.name for f in self.p.root.glob("*.tmp")], [])

    def test_signature_changes_when_file_changes_and_missing_is_zero(self):
        target = self.p.root / "d.csv"
        self.assertEqual(cm.file_signature(target), (0, 0))
        target.write_text("a")
        first = cm.file_signature(target)
        time.sleep(0.01)
        target.write_text("abc")
        self.assertNotEqual(first, cm.file_signature(target))

    def test_sha256_same_content_same_hash(self):
        a, b = self.p.root / "a", self.p.root / "b"
        a.write_bytes(b"hello"); b.write_bytes(b"hello")
        self.assertEqual(cm.file_sha256(a), cm.file_sha256(b))
        b.write_bytes(b"hello!")
        self.assertNotEqual(cm.file_sha256(a), cm.file_sha256(b))
        self.assertEqual(cm.file_sha256(self.p.root / "missing"), "")

    def test_read_json_tolerates_damage(self):
        bad = self.p.root / "bad.json"
        bad.write_text("{not json")
        self.assertEqual(cm.read_json(bad), {})
        self.assertEqual(cm.read_json(self.p.root / "none.json"), {})


class EmbeddingCacheTests(unittest.TestCase):
    """Embeddings live in Redis. An existing .ai_cache .npy is only imported."""

    def setUp(self):
        self.p = TempProject()
        self.calls = 0

    def tearDown(self):
        self.p.cleanup()

    def encode(self, texts):
        self.calls += 1
        return np.ones((len(texts), 4), dtype="float32")

    def load(self, texts, key, encode=None):
        return cm.load_or_build_embeddings(
            texts, key, "m", encode or self.encode, config_cache(self.p))

    def stored_keys(self):
        return sorted(k.decode() for k in self.p.redis.client.scan_iter("livat:emb:m:*"))

    def test_same_key_reuses_redis_without_encoding(self):
        texts = ["a", "b", "c"]
        self.load(texts, "k1")
        self.load(texts, "k1")
        self.assertEqual(self.calls, 1)
        self.assertEqual(self.stored_keys(), ["livat:emb:m:k1"])

    def test_reuse_survives_a_server_restart(self):
        """New process state + new connection, same Redis data -> no AI work."""
        self.load(["a", "b"], "k1")
        cm.reset_process_state()
        self.p.redis._client = None            # a fresh connection
        self.load(["a", "b"], "k1")
        self.assertEqual(self.calls, 1)

    def test_changed_content_new_key_rebuilds(self):
        self.load(["a", "b"], "k1")
        self.load(["a", "b2"], "k2")
        self.assertEqual(self.calls, 2)
        self.assertIn("livat:emb:m:k2", self.stored_keys())

    def test_nothing_new_is_written_to_ai_cache_folder(self):
        self.load(["a"], "k1")
        self.assertFalse(config_cache(self.p).exists())

    def test_wrong_size_value_in_redis_is_rebuilt(self):
        self.load(["a", "b"], "k1")                       # 2 rows stored
        result = self.load(["a", "b", "c"], "k1")         # same key, now 3 texts
        self.assertEqual(len(result), 3)
        self.assertEqual(self.calls, 2)

    def test_corrupt_value_in_redis_is_rebuilt(self):
        self.p.redis.set_bytes("emb:m:k1", b"garbage")
        result = self.load(["a"], "k1")
        self.assertEqual(len(result), 1)
        self.assertEqual(self.calls, 1)

    def test_encoder_failure_raises_and_stores_nothing(self):
        def boom(_texts):
            raise RuntimeError("model failed")
        with self.assertRaises(RuntimeError):
            self.load(["a"], "k9", boom)
        self.assertEqual(self.stored_keys(), [])

    def test_existing_ai_cache_file_is_imported_not_recomputed_or_changed(self):
        cache = config_cache(self.p); cache.mkdir(parents=True)
        legacy = cache / "emb_m_k1.npy"
        np.save(legacy, np.full((2, 4), 7, dtype="float32"))
        before = legacy.read_bytes()
        result = self.load(["a", "b"], "k1")
        self.assertEqual(self.calls, 0)                   # the shipped file was used
        self.assertEqual(float(result[0][0]), 7.0)
        self.assertEqual(self.stored_keys(), ["livat:emb:m:k1"])   # now in Redis
        self.assertEqual(legacy.read_bytes(), before)     # file untouched
        self.load(["a", "b"], "k1")                       # second time: from Redis
        self.assertEqual(self.calls, 0)

    def test_existing_file_with_wrong_size_or_garbage_is_rebuilt(self):
        cache = config_cache(self.p); cache.mkdir(parents=True)
        np.save(cache / "emb_m_k1.npy", np.zeros((2, 4), dtype="float32"))
        (cache / "emb_m_k2.npy").write_bytes(b"garbage")
        self.assertEqual(len(self.load(["a", "b", "c"], "k1")), 3)
        self.assertEqual(len(self.load(["a"], "k2")), 1)
        self.assertEqual(self.calls, 2)

    def test_redis_down_still_computes_and_never_raises(self):
        self.p.redis_down()
        self.load(["a"], "k1")
        self.load(["a"], "k1")
        self.assertEqual(self.calls, 2)                   # no cache, but it works

    def test_only_the_newest_sets_per_model_are_kept_in_redis(self):
        for i in range(5):
            self.load([f"t{i}"], f"k{i}")
        self.assertEqual(len(self.stored_keys()), config.EMBEDDING_FILES_TO_KEEP)
        self.assertEqual(self.stored_keys()[-1], "livat:emb:m:k4")   # newest survives

    def test_embeddings_expire(self):
        self.load(["a"], "k1")
        ttl = self.p.redis.client.ttl("livat:emb:m:k1")
        self.assertGreater(ttl, 0)
        self.assertLessEqual(ttl, config.EMBEDDING_TTL_SECONDS)

    def test_existing_original_cache_file_name_format_is_compatible(self):
        path = cm.embedding_cache_path(Path("x"), "all-MiniLM-L6-v2", "d18348924a3a")
        self.assertEqual(path.name, "emb_all-MiniLM-L6-v2_d18348924a3a.npy")

    def test_prune_of_old_npy_files_still_works(self):
        cache = config_cache(self.p); cache.mkdir(parents=True)
        for i in range(5):
            f = cache / f"emb_m_k{i}.npy"
            np.save(f, np.zeros((1, 1)))
            os.utime(f, (1000 + i, 1000 + i))
        np.save(cache / "emb_other_z.npy", np.zeros((1, 1)))
        removed = cm.prune_embedding_cache(cache, keep=2)
        left = sorted(f.name for f in cache.glob("*.npy"))
        self.assertEqual(removed, 3)
        self.assertEqual(left, ["emb_m_k3.npy", "emb_m_k4.npy", "emb_other_z.npy"])


class AtomicReplaceRetryTests(unittest.TestCase):
    """Windows reports 'file in use' while the app reads a CSV: wait and retry."""

    def setUp(self):
        self.p = TempProject()

    def tearDown(self):
        self.p.cleanup()

    def test_busy_file_is_retried_then_replaced(self):
        from unittest import mock
        src, dst = self.p.root / "src.csv", self.p.root / "dst.csv"
        src.write_text("new"); dst.write_text("old")
        real, attempts = os.replace, {"n": 0}

        def busy_twice(a, b):
            attempts["n"] += 1
            if attempts["n"] <= 2:
                raise PermissionError("in use (simulated)")
            return real(a, b)

        with mock.patch.object(cm.os, "replace", busy_twice), mock.patch.object(cm.time, "sleep"):
            cm.atomic_replace(src, dst)
        self.assertEqual(dst.read_text(), "new")
        self.assertEqual(attempts["n"], 3)
        self.assertEqual(list(self.p.root.glob("*.tmp")), [])

    def test_permanently_busy_file_gives_up_and_leaves_no_temp_file(self):
        from unittest import mock
        src, dst = self.p.root / "src.csv", self.p.root / "dst.csv"
        src.write_text("new"); dst.write_text("old")
        with mock.patch.object(cm.os, "replace", side_effect=PermissionError("in use")), \
                mock.patch.object(cm.time, "sleep"):
            with self.assertRaises(PermissionError):
                cm.atomic_replace(src, dst)
        self.assertEqual(dst.read_text(), "old")
        self.assertEqual(list(self.p.root.glob("*.tmp")), [])


def config_cache(project) -> Path:
    return project.root / ".ai_cache"


class LockTests(unittest.TestCase):
    def setUp(self):
        self.p = TempProject()
        self.path = self.p.root / ".lock"

    def tearDown(self):
        self.p.cleanup()

    def test_second_lock_is_refused_until_released(self):
        first, second = cm.RefreshLock(self.path, 3600), cm.RefreshLock(self.path, 3600)
        self.assertTrue(first.acquire())
        self.assertFalse(second.acquire())
        first.release()
        self.assertTrue(second.acquire())
        second.release()
        self.assertFalse(self.path.exists())

    def test_stale_lock_is_taken_over(self):
        self.path.write_text("{}")
        os.utime(self.path, (1, 1))  # ancient
        lock = cm.RefreshLock(self.path, 60)
        self.assertTrue(lock.acquire())
        lock.release()


if __name__ == "__main__":
    unittest.main()
