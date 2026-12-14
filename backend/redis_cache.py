"""Redis cache layer: the one place the project keeps cached data.

What is cached (see ``config.py`` for the expiry times)
-------------------------------------------------------
    livat:data:sig:<mtime>:<size>   cleaned CSV rows, keyed by the CSV file's signature
    livat:data:last_good            the last CSV that loaded fine (fallback)
    livat:records:<hash>            search records for the browser widget, keyed by content hash
    livat:clicks                    click counts used for "popular" suggestions
    livat:emb:<model>:<hash>        AI embeddings, keyed by a hash of the page text
    livat:emb:index:<model>         which embeddings exist (so old ones can be removed)

Why this is safe
----------------
* Keys contain the CSV signature or a content hash. When the CSV changes the
  app asks for a NEW key, so it can never be answered with old data.
* After every successful refresh the pipeline also deletes the old data keys
  (``invalidate_data``). Embeddings are keyed by content, so they stay.
* Every method swallows Redis errors. If Redis is off, slow or crashes, the
  methods return ``None`` / ``False`` and the caller carries on without cache.
  After a failure Redis is not tried again for ``REDIS_RETRY_SECONDS``, so a
  dead server never slows the app down.

Command line (to check your setup)::

    python redis_cache.py --check    # can we reach Redis? write/read test, key count
    python redis_cache.py --clear    # delete every livat:* key
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import Any, Callable, Dict, Iterable, Optional

import config

logger = logging.getLogger(__name__)


def mask_url(url: str) -> str:
    """Hide a password inside a Redis URL before it is logged."""
    return re.sub(r"://([^:@/]*):([^@]*)@", r"://\1:***@", url)


class RedisCache:
    """A thin, failure-proof wrapper around a Redis connection."""

    def __init__(
        self,
        url: Optional[str] = None,
        prefix: Optional[str] = None,
        enabled: Optional[bool] = None,
        client_factory: Optional[Callable[[], Any]] = None,
        connect_timeout: Optional[float] = None,
        retry_seconds: Optional[float] = None,
    ) -> None:
        self.url = config.REDIS_URL if url is None else url
        self.prefix = config.REDIS_PREFIX if prefix is None else prefix
        self.enabled = config.REDIS_ENABLED if enabled is None else enabled
        self.connect_timeout = (
            config.REDIS_CONNECT_TIMEOUT if connect_timeout is None else connect_timeout
        )
        self.retry_seconds = (
            config.REDIS_RETRY_SECONDS if retry_seconds is None else retry_seconds
        )
        self._client_factory = client_factory   # tests pass a fake server here
        self._client: Any = None
        self._down_until = 0.0
        self._warned = False
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Connection handling
    # ------------------------------------------------------------------
    def _connect(self) -> Any:
        if self._client_factory is not None:
            client = self._client_factory()
        else:
            import redis  # ImportError is handled by the caller (cache is just off)
            from urllib.parse import urlparse as _urlparse

            _host = (_urlparse(self.url).hostname or "").lower()
            _conn_t = min(self.connect_timeout, 0.15) if _host in ("127.0.0.1", "localhost", "::1") else self.connect_timeout
            client = redis.Redis.from_url(
                self.url,
                socket_connect_timeout=_conn_t,
                socket_timeout=max(_conn_t, 1.0),
                decode_responses=False,
            )
        client.ping()
        return client

    def _mark_down(self, error: BaseException) -> None:
        self._client = None
        self._down_until = time.monotonic() + self.retry_seconds
        if not self._warned:
            logger.warning(
                "Redis cache unavailable (%s: %s). Continuing without cache; "
                "will try again in %ds.",
                type(error).__name__, error, self.retry_seconds,
            )
            self._warned = True

    @property
    def client(self) -> Any:
        """A connected client, or ``None`` when Redis is off or unreachable."""
        if not self.enabled:
            return None
        if self._client is not None:
            return self._client
        if time.monotonic() < self._down_until:
            return None
        with self._lock:
            if self._client is None and time.monotonic() >= self._down_until:
                try:
                    self._client = self._connect()
                    self._warned = False
                    logger.info("Redis cache connected: %s", mask_url(self.url))
                except Exception as error:  # ImportError, ConnectionError, Timeout...
                    self._mark_down(error)
        return self._client

    @property
    def available(self) -> bool:
        return self.client is not None

    def execute(self, method: str, *args: Any, default: Any = None, **kwargs: Any) -> Any:
        """Call a Redis command. Any failure returns ``default`` instead of raising."""
        client = self.client
        if client is None:
            return default
        try:
            return getattr(client, method)(*args, **kwargs)
        except Exception as error:  # redis.RedisError, OSError, ...
            self._mark_down(error)
            return default

    # ------------------------------------------------------------------
    # Values
    # ------------------------------------------------------------------
    def key(self, name: str) -> str:
        return self.prefix + name

    def get_bytes(self, name: str) -> Optional[bytes]:
        value = self.execute("get", self.key(name))
        return bytes(value) if value is not None else None

    def set_bytes(self, name: str, value: bytes, ttl: Optional[int] = None) -> bool:
        return bool(self.execute("set", self.key(name), value, ex=ttl, default=False))

    def get_json(self, name: str) -> Any:
        raw = self.get_bytes(name)
        if raw is None:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            logger.warning("Ignoring damaged cache entry %s", name)
            self.delete(name)
            return None

    def set_json(self, name: str, value: Any, ttl: Optional[int] = None) -> bool:
        payload = json.dumps(value, ensure_ascii=False).encode("utf-8")
        return self.set_bytes(name, payload, ttl)

    def delete(self, *names: str) -> int:
        if not names:
            return 0
        return int(self.execute("delete", *[self.key(n) for n in names], default=0) or 0)

    # ------------------------------------------------------------------
    # Bulk invalidation
    # ------------------------------------------------------------------
    def delete_matching_detail(self, patterns: Iterable[str]) -> Dict[str, int]:
        """Like :meth:`delete_matching` but returns per-pattern removal counts.

        Patterns with nothing to remove are omitted; ``sum(detail.values())``
        equals what :meth:`delete_matching` would return.
        """
        client = self.client
        if client is None:
            return {}
        removed: Dict[str, int] = {}
        try:
            for pattern in patterns:
                batch: list = []
                count = 0
                for found in client.scan_iter(match=self.key(pattern), count=200):
                    batch.append(found)
                    if len(batch) >= 200:
                        count += int(client.delete(*batch))
                        batch = []
                if batch:
                    count += int(client.delete(*batch))
                if count:
                    removed[pattern] = count
        except Exception as error:  # redis.RedisError, OSError, ...
            self._mark_down(error)
        return removed

    def delete_matching(self, patterns: Iterable[str]) -> int:
        """Delete every key matching the given patterns (relative to the prefix).

        Uses SCAN (never KEYS), so a big database is not blocked.
        """
        return sum(self.delete_matching_detail(patterns).values())

    def invalidate_data(self) -> int:
        """Remove cached CSV rows, search records and click counts.

        Called by the refresh pipeline after new data is published. Embeddings
        are NOT removed: they are keyed by a hash of the page text, so they can
        only ever be matched with identical text.
        """
        return self.delete_matching(["data:sig:*", "records:*", "clicks"])

    def invalidate_data_detail(self) -> Dict[str, int]:
        """Like :meth:`invalidate_data` but returns per-pattern counts.

        Used by the refresh pipeline for monitoring ("how much of the old
        cache was dropped"). Embeddings are intentionally not included: they
        are keyed by a hash of the page text, so they can only ever be
        matched with identical text.
        """
        return self.delete_matching_detail(["data:sig:*", "records:*", "clicks"])

    def clear_all(self) -> int:
        return self.delete_matching(["*"])

    def key_count(self) -> int:
        client = self.client
        if client is None:
            return 0
        try:
            return sum(1 for _ in client.scan_iter(match=self.key("*"), count=500))
        except Exception as error:
            self._mark_down(error)
            return 0

    def describe(self) -> dict:
        return {
            "enabled": self.enabled,
            "available": self.available,
            "url": mask_url(self.url),
            "keys": self.key_count() if self.available else 0,
        }


# ----------------------------------------------------------------------
# Shared instance
# ----------------------------------------------------------------------
_cache: Optional[RedisCache] = None
_cache_lock = threading.Lock()


def get_cache() -> RedisCache:
    """The process-wide cache (created on first use from ``config.py``)."""
    global _cache
    if _cache is None:
        with _cache_lock:
            if _cache is None:
                _cache = RedisCache()
    return _cache


def set_cache(cache: Optional[RedisCache]) -> None:
    """Replace the shared cache (used by tests). ``None`` resets to default."""
    global _cache
    with _cache_lock:
        _cache = cache


# ----------------------------------------------------------------------
# Command line
# ----------------------------------------------------------------------
def _main(argv: Optional[list] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Check or clear the Livat Redis cache.")
    parser.add_argument("--check", action="store_true", help="test the connection")
    parser.add_argument("--clear", action="store_true", help="delete every livat:* key")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cache = RedisCache()
    print(f"Redis enabled : {cache.enabled}  (set LIVAT_REDIS=0 to turn off)")
    print(f"Redis URL     : {mask_url(cache.url)}  (change with LIVAT_REDIS_URL)")

    if not cache.enabled:
        print("Redis caching is switched off. The app reads the CSV directly.")
        return 0
    if not cache.available:
        print("RESULT: Redis is NOT reachable. The app still works without it.")
        print("        Start your Redis server (see README, section 6) and run this again.")
        return 1

    if args.clear:
        print(f"Deleted {cache.clear_all()} key(s) starting with {cache.prefix!r}.")
        return 0

    cache.set_json("healthcheck", {"ok": True}, ttl=30)
    roundtrip = cache.get_json("healthcheck") == {"ok": True}
    cache.delete("healthcheck")
    print(f"Write/read test: {'OK' if roundtrip else 'FAILED'}")
    print(f"Keys stored under {cache.prefix!r}: {cache.key_count()}")
    return 0 if roundtrip else 1


if __name__ == "__main__":
    raise SystemExit(_main())
