"""Tests for redis_cache.RedisCache.

Most tests use an in-memory fake Redis (fakeredis), so no server is needed.
``LiveRedisTests`` talk to a REAL Redis server and run only when you set
LIVAT_TEST_REDIS_URL, for example:

    set LIVAT_TEST_REDIS_URL=redis://127.0.0.1:6379/15
    python -m unittest tests.test_redis_cache -v
"""

import io
import os
import sys
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

import fakeredis

from tests.support import TempProject
import config
import redis_cache
from redis_cache import RedisCache, mask_url


def fake_cache(**kwargs):
    server = fakeredis.FakeServer()
    kwargs.setdefault("retry_seconds", 0)
    return RedisCache(client_factory=lambda: fakeredis.FakeRedis(server=server), **kwargs), server


class ValuesTests(unittest.TestCase):
    def test_json_roundtrip_keeps_unicode(self):
        cache, _ = fake_cache()
        value = {"title": "Caf\u00e9 \u2013 Livat", "n": [1, 2, 3], "ok": True}
        self.assertTrue(cache.set_json("k", value))
        self.assertEqual(cache.get_json("k"), value)

    def test_bytes_roundtrip(self):
        cache, _ = fake_cache()
        cache.set_bytes("b", b"\x00\x01\xff")
        self.assertEqual(cache.get_bytes("b"), b"\x00\x01\xff")

    def test_missing_key_is_none(self):
        cache, _ = fake_cache()
        self.assertIsNone(cache.get_json("nope"))
        self.assertIsNone(cache.get_bytes("nope"))

    def test_every_key_uses_the_prefix(self):
        cache, _ = fake_cache()
        cache.set_json("thing", 1)
        self.assertEqual([k.decode() for k in cache.client.scan_iter("*")], ["livat:thing"])

    def test_values_expire_after_their_ttl(self):
        cache, _ = fake_cache()
        cache.set_json("short", {"a": 1}, ttl=1)
        self.assertEqual(cache.get_json("short"), {"a": 1})
        self.assertGreater(cache.client.ttl("livat:short"), 0)
        time.sleep(1.2)
        self.assertIsNone(cache.get_json("short"))

    def test_damaged_json_is_dropped_and_reported_as_missing(self):
        cache, _ = fake_cache()
        cache.set_bytes("bad", b"{not json")
        self.assertIsNone(cache.get_json("bad"))
        self.assertIsNone(cache.get_bytes("bad"))      # and it was deleted

    def test_delete(self):
        cache, _ = fake_cache()
        cache.set_json("a", 1); cache.set_json("b", 2)
        self.assertEqual(cache.delete("a", "b", "zzz"), 2)
        self.assertEqual(cache.delete(), 0)


class InvalidationTests(unittest.TestCase):
    def test_invalidate_data_removes_data_records_clicks_but_keeps_embeddings_and_fallback(self):
        cache, server = fake_cache()
        for name in ("data:sig:1:2", "data:sig:3:4", "records:abc", "clicks",
                     "data:last_good", "emb:m:k1", "emb:index:m"):
            cache.set_json(name, 1)
        foreign = fakeredis.FakeRedis(server=server)
        foreign.set("someone_else:key", "keep me")

        self.assertEqual(cache.invalidate_data(), 4)
        left = sorted(k.decode() for k in cache.client.scan_iter("*"))
        self.assertEqual(left, ["livat:data:last_good", "livat:emb:index:m",
                                "livat:emb:m:k1", "someone_else:key"])

    def test_clear_all_only_touches_own_prefix(self):
        cache, server = fake_cache()
        cache.set_json("a", 1); cache.set_json("emb:x", 1)
        fakeredis.FakeRedis(server=server).set("other", "1")
        self.assertEqual(cache.clear_all(), 2)
        self.assertEqual(fakeredis.FakeRedis(server=server).get("other"), b"1")

    def test_key_count_and_describe(self):
        cache, _ = fake_cache()
        cache.set_json("a", 1)
        info = cache.describe()
        self.assertTrue(info["available"] and info["keys"] == 1)


class InvalidationDetailTests(unittest.TestCase):
    """``invalidate_data_detail``: per-pattern counts for monitoring."""

    def test_detail_reports_per_pattern_counts(self):
        cache, _ = fake_cache()
        for name in ("data:sig:1:2", "data:sig:3:4", "records:abc", "clicks"):
            cache.set_json(name, 1)
        self.assertEqual(
            cache.invalidate_data_detail(),
            {"data:sig:*": 2, "records:*": 1, "clicks": 1},
        )

    def test_detail_matches_the_total_of_invalidate_data(self):
        cache, _ = fake_cache()
        for name in ("data:sig:1:2", "data:sig:3:4", "records:abc", "clicks"):
            cache.set_json(name, 1)
        self.assertEqual(cache.invalidate_data(), 4)

        cache2, _ = fake_cache()
        for name in ("data:sig:1:2", "data:sig:3:4", "records:abc", "clicks"):
            cache2.set_json(name, 1)
        detail = cache2.invalidate_data_detail()
        self.assertEqual(sum(detail.values()), 4)

    def test_detail_is_empty_when_nothing_matches(self):
        cache, _ = fake_cache()
        cache.set_json("data:last_good", 1)
        cache.set_json("emb:m:k1", 1)
        self.assertEqual(cache.invalidate_data_detail(), {})
        self.assertEqual(cache.invalidate_data(), 0)

    def test_detail_is_empty_when_redis_is_unavailable(self):
        def refuse():
            raise ConnectionError("nope")

        cache = RedisCache(client_factory=refuse, retry_seconds=0)
        self.assertEqual(cache.invalidate_data_detail(), {})
        self.assertEqual(cache.invalidate_data(), 0)


class FailureTests(unittest.TestCase):
    """A Redis problem must never crash or slow down the app."""

    def refusing(self, retry_seconds=60):
        calls = {"n": 0}

        def factory():
            calls["n"] += 1
            raise ConnectionError("connection refused (simulated)")

        return RedisCache(client_factory=factory, retry_seconds=retry_seconds), calls

    def test_unreachable_redis_returns_defaults_and_never_raises(self):
        cache, _ = self.refusing()
        self.assertFalse(cache.available)
        self.assertIsNone(cache.get_json("x"))
        self.assertFalse(cache.set_json("x", 1))
        self.assertEqual(cache.delete("x"), 0)
        self.assertEqual(cache.invalidate_data(), 0)
        self.assertEqual(cache.key_count(), 0)

    def test_a_dead_server_is_not_retried_on_every_call(self):
        cache, calls = self.refusing(retry_seconds=60)
        for _ in range(50):
            cache.get_json("x")
        self.assertEqual(calls["n"], 1)

    def test_warning_is_logged_once_per_outage(self):
        cache, _ = self.refusing()
        with self.assertLogs("redis_cache", level="WARNING") as logs:
            for _ in range(5):
                cache.get_json("x")
        self.assertEqual(len(logs.records), 1)
        self.assertIn("Continuing without cache", logs.output[0])

    def test_reconnects_after_the_retry_delay(self):
        server = fakeredis.FakeServer()
        state = {"up": False}

        def factory():
            if not state["up"]:
                raise ConnectionError("down")
            return fakeredis.FakeRedis(server=server)

        cache = RedisCache(client_factory=factory, retry_seconds=60)
        self.assertFalse(cache.set_json("k", 1))
        state["up"] = True
        self.assertFalse(cache.available)          # still inside the 60 s wait
        cache._down_until = 0                      # ...time passes
        self.assertTrue(cache.set_json("k", 1))
        self.assertEqual(cache.get_json("k"), 1)

    def test_server_dying_mid_session_is_handled(self):
        cache, _ = fake_cache(retry_seconds=60)
        cache.set_json("k", 1)
        with mock.patch.object(cache._client, "get", side_effect=ConnectionError("gone")):
            self.assertIsNone(cache.get_json("k"))
        self.assertFalse(cache.available)

    def test_disabled_cache_never_connects(self):
        calls = {"n": 0}

        def factory():
            calls["n"] += 1
            return fakeredis.FakeRedis()

        cache = RedisCache(client_factory=factory, enabled=False)
        self.assertFalse(cache.set_json("k", 1))
        self.assertIsNone(cache.get_json("k"))
        self.assertEqual(calls["n"], 0)

    def test_missing_redis_package_just_turns_the_cache_off(self):
        cache = RedisCache(url="redis://127.0.0.1:1/0")
        with mock.patch.dict(sys.modules, {"redis": None}):    # import redis -> ImportError
            self.assertFalse(cache.available)
            self.assertIsNone(cache.get_json("k"))


class HelperTests(unittest.TestCase):
    def test_password_is_masked_in_logs(self):
        self.assertEqual(mask_url("redis://:secret@host:6379/0"), "redis://:***@host:6379/0")
        self.assertEqual(mask_url("redis://user:pw@host/1"), "redis://user:***@host/1")
        self.assertEqual(mask_url("redis://127.0.0.1:6379/0"), "redis://127.0.0.1:6379/0")

    def test_shared_instance_can_be_replaced_and_reset(self):
        cache, _ = fake_cache()
        redis_cache.set_cache(cache)
        self.assertIs(redis_cache.get_cache(), cache)
        redis_cache.set_cache(None)
        self.assertIsNot(redis_cache.get_cache(), cache)
        redis_cache.set_cache(None)

    def test_defaults_come_from_config(self):
        cache = RedisCache()
        self.assertEqual(cache.url, config.REDIS_URL)
        self.assertEqual(cache.prefix, config.REDIS_PREFIX)
        self.assertEqual(config.REDIS_URL, os.getenv("LIVAT_REDIS_URL", "redis://127.0.0.1:6379/0"))


class CommandLineTests(unittest.TestCase):
    def run_cli(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            code = redis_cache._main(list(args))
        return code, out.getvalue()

    def test_check_reports_unreachable_redis_without_crashing(self):
        with mock.patch.object(config, "REDIS_URL", "redis://127.0.0.1:1/0"), \
                mock.patch.object(config, "REDIS_CONNECT_TIMEOUT", 0.2):
            code, text = self.run_cli("--check")
        self.assertEqual(code, 1)
        self.assertIn("NOT reachable", text)

    def test_check_when_switched_off(self):
        with mock.patch.object(config, "REDIS_ENABLED", False):
            code, text = self.run_cli("--check")
        self.assertEqual(code, 0)
        self.assertIn("switched off", text)


LIVE_URL = os.getenv("LIVAT_TEST_REDIS_URL")


@unittest.skipUnless(LIVE_URL, "set LIVAT_TEST_REDIS_URL to run the tests against a real Redis server")
class LiveRedisTests(unittest.TestCase):
    """The same behaviour against a REAL Redis server (unique prefix, cleaned up)."""

    def setUp(self):
        self.cache = RedisCache(url=LIVE_URL, prefix=f"livat_test_{os.getpid()}:", retry_seconds=0)
        self.assertTrue(self.cache.available, f"cannot reach {LIVE_URL}")

    def tearDown(self):
        self.cache.clear_all()

    def test_roundtrip_ttl_and_expiry(self):
        self.cache.set_json("k", {"x": "caf\u00e9"}, ttl=1)
        self.assertEqual(self.cache.get_json("k"), {"x": "caf\u00e9"})
        self.assertIn(self.cache.client.ttl(self.cache.key("k")), (0, 1))
        time.sleep(1.3)
        self.assertIsNone(self.cache.get_json("k"))

    def test_invalidate_data_with_scan(self):
        for i in range(250):                       # more than one SCAN/delete batch
            self.cache.set_json(f"data:sig:{i}:1", i)
        self.cache.set_json("records:x", 1)
        self.cache.set_json("clicks", 1)
        self.cache.set_json("data:last_good", 1)
        self.cache.set_json("emb:m:k", 1)
        self.assertEqual(self.cache.invalidate_data(), 252)
        self.assertEqual(self.cache.key_count(), 2)

    def test_command_line_check_and_clear(self):
        with mock.patch.object(config, "REDIS_URL", LIVE_URL):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(redis_cache._main(["--check"]), 0)
            self.assertIn("Write/read test: OK", out.getvalue())

    def test_numpy_embeddings_roundtrip_through_a_real_server(self):
        import numpy as np
        import cache_manager
        redis_cache.set_cache(self.cache)
        try:
            calls = {"n": 0}

            def encode(texts):
                calls["n"] += 1
                return np.arange(len(texts) * 3, dtype="float32").reshape(len(texts), 3)

            first = cache_manager.load_or_build_embeddings(["a", "b"], "k1", "m", encode, "/nonexistent")
            second = cache_manager.load_or_build_embeddings(["a", "b"], "k1", "m", encode, "/nonexistent")
            self.assertEqual(calls["n"], 1)
            self.assertTrue((first == second).all())
        finally:
            redis_cache.set_cache(None)


if __name__ == "__main__":
    unittest.main()
