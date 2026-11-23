"""Small, dependency-light helpers for safe file handling and caching.

Used by both ``refresh_pipeline.py`` (a separate process started by Windows
Task Scheduler) and ``app.py`` (the Streamlit process). Because they are
different processes, they cannot share Python memory. They share *files*, so
everything here is about making file hand-over safe:

* ``atomic_write_bytes`` / ``atomic_replace``  - a file is either the old
  version or the new version, never half written.
* ``file_signature`` / ``file_sha256``         - cheap "did this CSV change?"
* ``load_or_build_embeddings``                 - reuse the embeddings stored in
  Redis when the text has not changed, rebuild (and store them) when it has.
  An existing ``.ai_cache/*.npy`` file is only READ (imported into Redis once);
  nothing new is written to ``.ai_cache``.
* ``process_state``                            - the loaded AI model and its
  lock, held in memory (a model object cannot be stored in Redis).
* ``RefreshLock``                              - stops two refreshes overlapping.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Callable, Sequence, Tuple

import config
import redis_cache

logger = logging.getLogger(__name__)


# ------------------------------------------------------------------
# Atomic file operations
# ------------------------------------------------------------------
def _replace_with_retry(source: Path, target: Path, attempts: int = 5, delay: float = 0.5) -> None:
    """``os.replace`` that waits and retries when Windows reports the file busy.

    On Windows, replacing a file fails with PermissionError while another
    program (for example the app reading the CSV) has it open for a moment.
    """
    for attempt in range(1, attempts + 1):
        try:
            os.replace(source, target)
            return
        except PermissionError as error:
            if attempt == attempts:
                raise
            logger.warning(
                "%s is busy (attempt %d/%d): %s", Path(target).name, attempt, attempts, error
            )
            time.sleep(delay)


def atomic_write_bytes(target: Path, data: bytes) -> None:
    """Write ``data`` to ``target`` so readers never see a partial file."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    with open(tmp, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    _replace_with_retry(tmp, target)  # atomic on Windows and Linux (same drive)


def atomic_replace(source: Path, target: Path) -> None:
    """Copy ``source`` next to ``target`` and swap it in atomically."""
    source, target = Path(source), Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    try:
        shutil.copyfile(source, tmp)
        _replace_with_retry(tmp, target)
    finally:
        if tmp.exists():  # only left behind if the swap failed
            try:
                tmp.unlink()
            except OSError:
                pass


def write_json_atomic(target: Path, payload: dict) -> None:
    """Save a small JSON status file atomically."""
    atomic_write_bytes(
        Path(target),
        json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8"),
    )


def read_json(path: Path) -> dict:
    """Read a JSON file, returning ``{}`` if it is missing or damaged."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


# ------------------------------------------------------------------
# "Did the file change?" helpers
# ------------------------------------------------------------------
def file_signature(path: Path) -> Tuple[int, int]:
    """Cheap fingerprint (modified-time, size). ``(0, 0)`` if missing.

    Passed as an argument to ``@st.cache_data`` functions: when the CSV is
    replaced the signature changes, so Streamlit reloads it automatically.
    """
    try:
        stat = Path(path).stat()
        return (stat.st_mtime_ns, stat.st_size)
    except OSError:
        return (0, 0)


def file_sha256(path: Path) -> str:
    """Content hash of a file ("" if it does not exist)."""
    path = Path(path)
    if not path.exists():
        return ""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ------------------------------------------------------------------
# Embedding cache (.ai_cache/*.npy)
# ------------------------------------------------------------------
def embedding_cache_path(cache_dir: Path, model_name: str, key: str) -> Path:
    """File name format is unchanged from the original project."""
    return Path(cache_dir) / f"emb_{model_name}_{key}.npy"


def prune_embedding_cache(
    cache_dir: Path,
    keep: int = config.EMBEDDING_FILES_TO_KEEP,
) -> int:
    """Delete old ``emb_*.npy`` files, keeping the ``keep`` newest per model.

    Returns how many files were removed.
    """
    cache_dir = Path(cache_dir)
    if not cache_dir.exists():
        return 0

    by_model: dict = {}
    for item in cache_dir.glob("emb_*_*.npy"):
        model = item.name[len("emb_"):].rsplit("_", 1)[0]
        by_model.setdefault(model, []).append(item)

    removed = 0
    for files in by_model.values():
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[keep:]:
            try:
                old.unlink()
                removed += 1
            except OSError as error:
                logger.warning("Could not delete %s: %s", old.name, error)
    return removed


def _embeddings_from_bytes(data: bytes, rows: int):
    """Decode embeddings stored in Redis; ``None`` if damaged or the wrong size."""
    import numpy as np

    try:
        array = np.load(io.BytesIO(data), allow_pickle=False)
    except Exception as error:
        logger.warning("Embeddings in Redis are unreadable (%s); rebuilding.", error)
        return None
    if array.ndim != 2 or len(array) != rows:
        logger.warning("Embeddings in Redis have the wrong size; rebuilding.")
        return None
    return array


def _store_embeddings(cache: "redis_cache.RedisCache", model_name: str, key: str, embeddings) -> None:
    """Save embeddings in Redis and remove the oldest sets of this model."""
    import numpy as np

    buffer = io.BytesIO()
    np.save(buffer, np.asarray(embeddings), allow_pickle=False)
    name = f"emb:{model_name}:{key}"
    if not cache.set_bytes(name, buffer.getvalue(), config.EMBEDDING_TTL_SECONDS):
        return

    index = cache.key(f"emb:index:{model_name}")
    cache.execute("zadd", index, {key: time.time()})
    keep = config.EMBEDDING_FILES_TO_KEEP
    for old in cache.execute("zrange", index, 0, -(keep + 1), default=[]) or []:
        old_key = old.decode() if isinstance(old, bytes) else str(old)
        cache.delete(f"emb:{model_name}:{old_key}")
        cache.execute("zrem", index, old_key)


def load_or_build_embeddings(
    texts: Sequence[str],
    key: str,
    model_name: str,
    encode: Callable[[Sequence[str]], "object"],
    cache_dir: Path = config.CACHE_DIR,
):
    """Return embeddings for ``texts``, reusing the Redis cache when valid.

    ``key`` is a hash of the texts (computed by the app) and is part of the
    Redis key. So an unchanged site loads the stored vectors and does no AI
    work, while changed text produces a new key and can never be matched with
    old vectors. The row count is checked as well.

    Order: Redis -> an existing ``.ai_cache/emb_<model>_<key>.npy`` (read-only,
    copied into Redis) -> compute with ``encode``. If Redis is not available
    the embeddings are simply computed (and not stored).
    """
    import numpy as np  # local import keeps this module light for the pipeline

    cache = redis_cache.get_cache()
    name = f"emb:{model_name}:{key}"

    stored = cache.get_bytes(name)
    if stored is not None:
        found = _embeddings_from_bytes(stored, len(texts))
        if found is not None:
            return found
        cache.delete(name)

    path = embedding_cache_path(cache_dir, model_name, key)
    if path.exists():
        try:
            legacy = np.load(path, allow_pickle=False)
            if legacy.ndim == 2 and len(legacy) == len(texts):
                logger.info("Imported existing %s into Redis.", path.name)
                _store_embeddings(cache, model_name, key, legacy)
                return legacy
            logger.warning("Existing %s has the wrong size; rebuilding.", path.name)
        except Exception as error:  # damaged file -> rebuild
            logger.warning("Existing %s unreadable (%s); rebuilding.", path.name, error)

    embeddings = encode(texts)
    _store_embeddings(cache, model_name, key, embeddings)
    return embeddings


# ------------------------------------------------------------------
# In-memory state of the AI model (not a data cache)
# ------------------------------------------------------------------
_process_state = None
_process_state_lock = threading.Lock()


def _new_process_state() -> dict:
    return {
        "lock": threading.Lock(),
        "started": False,
        "started_key": None,
        "ready": False,
        "failed": False,
        "encode": None,       # the loaded AI model (cannot be stored in Redis)
        "model_name": "",
        "doc_emb": None,
        "key": None,
        "tfidf_key": None,    # cache of the TF-IDF index while page text is unchanged
        "tfidf_index": None,
    }


def process_state() -> dict:
    """The one AI-state dictionary shared by every session of this server.

    Python imports this module once per process, so the dictionary survives
    Streamlit re-running ``app.py``. It holds the loaded model and a lock,
    nothing that belongs in a cache.
    """
    global _process_state
    if _process_state is None:
        with _process_state_lock:
            if _process_state is None:
                _process_state = _new_process_state()
    return _process_state


def reset_process_state() -> None:
    """Forget the loaded model (used by tests to simulate a server restart)."""
    global _process_state
    with _process_state_lock:
        _process_state = None


# ------------------------------------------------------------------
# Lock file: only one refresh at a time
# ------------------------------------------------------------------
class RefreshLock:
    """Cross-platform lock using an exclusive-create lock file.

    ``os.open(..., O_CREAT | O_EXCL)`` succeeds for exactly one process.
    A lock older than ``stale_after`` seconds is assumed to belong to a
    crashed run and is taken over.
    """

    def __init__(self, path: Path = config.LOCK_FILE,
                 stale_after: int = config.LOCK_STALE_SECONDS):
        self.path = Path(path)
        self.stale_after = stale_after
        self.held = False

    def acquire(self) -> bool:
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                if self._is_stale():
                    logger.warning("Removing stale lock file %s", self.path.name)
                    try:
                        self.path.unlink()
                    except OSError:
                        return False
                    continue
                return False
            with os.fdopen(fd, "w") as handle:
                json.dump({"pid": os.getpid(), "started": time.time()}, handle)
            self.held = True
            return True
        return False

    def _is_stale(self) -> bool:
        try:
            return (time.time() - self.path.stat().st_mtime) > self.stale_after
        except OSError:
            return True

    def release(self) -> None:
        if self.held:
            try:
                self.path.unlink()
            except OSError:
                pass
            self.held = False

    def __enter__(self) -> "RefreshLock":
        return self

    def __exit__(self, *exc) -> None:
        self.release()
