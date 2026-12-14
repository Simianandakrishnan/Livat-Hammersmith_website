"""Runtime governance, execution guardrails, and OWASP input validation helpers.

Provides deterministic bounds for Antigravity agent / search pipeline execution:
- RetryBudget: bounded retries with exponential backoff and hard elapsed-time cap.
- ExecutionGuard: iteration and wall-clock stop conditions preventing infinite loops.
- OWASP input validation helpers for query parameters, route slugs, and redirect URLs.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Callable, Iterable, Optional, Tuple, TypeVar
from urllib.parse import urlparse

logger = logging.getLogger(__name__)
T = TypeVar("T")

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]+")
_SLUG_RE = re.compile(r"^[a-z0-9_-]{1,64}$")


def sanitize_query_param(raw: object, max_len: int = 200) -> str:
    """Validate and sanitize a user query parameter per OWASP input validation."""
    text = str(raw or "")
    text = _CTRL_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_len:
        text = text[:max_len].strip()
    return text


def sanitize_slug_param(raw: object, max_len: int = 64) -> str:
    """Return a strict lowercase route slug (or '' if invalid)."""
    val = sanitize_query_param(raw, max_len=max_len).lower()
    return val if _SLUG_RE.match(val) else ""


def validate_redirect_url(
    raw_url: object,
    allowed_host: str,
    allowed_schemes: Iterable[str] = ("http", "https"),
    max_len: int = 512,
) -> Optional[str]:
    """Allow only absolute URLs matching the approved host and scheme (OWASP A10)."""
    text = sanitize_query_param(raw_url, max_len=max_len)
    if not text or "\\" in text or text.startswith("//"):
        return None
    parsed = urlparse(text)
    if parsed.scheme.lower() not in set(allowed_schemes):
        return None
    if parsed.username or parsed.password:
        return None
    if parsed.netloc.lower() != str(allowed_host or "").lower():
        return None
    return text


class ExecutionLimitError(RuntimeError):
    """Raised when a governance stop condition (iterations, retries, or timeout) trips."""


class ExecutionGuard:
    """Bounded loop / execution checkpoint preventing runaway or infinite loops."""

    def __init__(self, max_steps: int = 100, timeout_s: float = 5.0, name: str = "task") -> None:
        self.max_steps = max(1, int(max_steps))
        self.timeout_s = max(0.05, float(timeout_s))
        self.name = name
        self.steps = 0
        self.started_at = time.monotonic()

    def checkpoint(self) -> None:
        self.steps += 1
        elapsed = time.monotonic() - self.started_at
        if self.steps > self.max_steps:
            raise ExecutionLimitError(
                f"Governance stop condition: {self.name} exceeded max_steps={self.max_steps}"
            )
        if elapsed > self.timeout_s:
            raise ExecutionLimitError(
                f"Governance stop condition: {self.name} exceeded timeout_s={self.timeout_s:.2f}s"
            )


class RetryBudget:
    """Bounded retry helper with exponential backoff and total elapsed cap."""

    def __init__(
        self,
        max_attempts: int = 3,
        base_delay: float = 0.05,
        max_elapsed_s: float = 2.0,
    ) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self.base_delay = max(0.0, float(base_delay))
        self.max_elapsed_s = max(0.05, float(max_elapsed_s))

    def run(
        self,
        fn: Callable[[], T],
        retry_exceptions: Tuple[type[BaseException], ...] = (OSError, TimeoutError),
        on_error: Optional[Callable[[int, BaseException], None]] = None,
    ) -> T:
        started = time.monotonic()
        last_err: Optional[BaseException] = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                return fn()
            except retry_exceptions as exc:
                last_err = exc
                if on_error is not None:
                    on_error(attempt, exc)
                else:
                    logger.warning("Retry %d/%d failed: %s", attempt, self.max_attempts, exc)
                if attempt >= self.max_attempts:
                    break
                delay = min(self.base_delay * (2 ** (attempt - 1)), 0.5)
                if (time.monotonic() - started + delay) > self.max_elapsed_s:
                    break
                if delay > 0:
                    time.sleep(delay)
        if last_err is not None:
            raise last_err
        raise ExecutionLimitError("RetryBudget exhausted")
