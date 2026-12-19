"""Throttling: at most one accepted write per user+episode per window.

Redis is used when REDIS_URL is configured (atomic SET NX EX). Without Redis
an in-process limiter is used, which is correct for a single process and is
exercised by offline tests (injectable clock); integration tests use Redis.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from .config import settings


class RateLimiter:
    def hit(self, key: str, window_seconds: int) -> bool:
        """Return True when the caller may proceed, False when throttled."""
        raise NotImplementedError


class InMemoryRateLimiter(RateLimiter):
    def __init__(self, now: Callable[[], float] = time.monotonic) -> None:
        self._now = now
        self._seen: dict[str, float] = {}

    def hit(self, key: str, window_seconds: int) -> bool:
        now = self._now()
        expires_at = self._seen.get(key)
        if expires_at is not None and now < expires_at:
            return False
        self._seen[key] = now + window_seconds
        if len(self._seen) > 10_000:
            self._seen = {
                k: v for k, v in self._seen.items() if v > now
            }
        return True


class RedisRateLimiter(RateLimiter):
    def __init__(self, url: str) -> None:
        import redis  # imported lazily so Redis stays optional

        self._client = redis.Redis.from_url(url, decode_responses=True)

    def hit(self, key: str, window_seconds: int) -> bool:
        # NX => only the first writer inside the window succeeds.
        return bool(self._client.set(key, "1", nx=True, ex=window_seconds))


def build_limiter() -> RateLimiter:
    if settings.redis_url:
        return RedisRateLimiter(settings.redis_url)
    return InMemoryRateLimiter()


def limiter_key(user_id: str, episode_id: str) -> str:
    return f"podcast:progress:rl:{user_id}:{episode_id}"
