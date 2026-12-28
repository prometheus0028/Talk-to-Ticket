"""Thread-safe sliding-window rate limiter for auth, upload, AI, and webhook endpoints.

Single-process defense-in-depth limiter; pair with Azure API Management, Front Door WAF,
or Redis-backed throttling when scaling horizontally across multiple replicas.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable

from fastapi import Depends, Request, status

from app.core.config import Settings, get_settings
from app.core.errors import AppError


class SlidingWindowRateLimiter:
    """In-memory per-(bucket, key) sliding-window request counter."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[tuple[str, str], deque[float]] = {}

    def check(self, *, bucket: str, key: str, limit: int, window_seconds: int) -> int:
        """Record a hit and return retry_after_seconds (0 if allowed, >0 if throttled)."""
        now = time.monotonic()
        cutoff = now - window_seconds
        compound = (bucket, key)
        with self._lock:
            dq = self._hits.get(compound)
            if dq is None:
                dq = deque()
                self._hits[compound] = dq
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= limit:
                oldest = dq[0]
                return max(1, int(oldest + window_seconds - now) + 1)
            dq.append(now)
            # Periodic opportunistic prune to prevent unbounded memory growth.
            if len(self._hits) > 5000:
                stale_keys = [k for k, v in self._hits.items() if not v or v[-1] <= cutoff]
                for sk in stale_keys:
                    self._hits.pop(sk, None)
        return 0

    def reset(self) -> None:
        """Clear all recorded buckets (used in isolated tests)."""
        with self._lock:
            self._hits.clear()


rate_limiter = SlidingWindowRateLimiter()


def _client_key(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    if forwarded:
        return forwarded[:64]
    if request.client and request.client.host:
        return request.client.host[:64]
    return "unknown"


def rate_limit_dependency(bucket: str, *, limit: int, window_seconds: int = 60) -> Callable[..., None]:
    """Build a FastAPI dependency that enforces per-client sliding-window throttling."""

    def _enforce(request: Request, settings: Settings = Depends(get_settings)) -> None:
        if not settings.rate_limit_enabled or settings.app_env == "test":
            return
        retry_after = rate_limiter.check(
            bucket=bucket,
            key=_client_key(request),
            limit=limit,
            window_seconds=window_seconds,
        )
        if retry_after > 0:
            raise AppError(
                code="RATE_LIMITED",
                message="Too many requests. Please wait before trying again.",
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                retryable=True,
                next_action=f"Retry after {retry_after} seconds.",
            )

    return _enforce
