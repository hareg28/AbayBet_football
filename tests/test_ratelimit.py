"""Unit tests for the Redis-backed per-user rate limiter (blueprint §1)."""
from __future__ import annotations

import unittest

from app.db import redis as redis_mod
from app.services import ratelimit


class _FakeRedis:
    def __init__(self) -> None:
        self.counters: dict[str, int] = {}
        self.ttls: dict[str, int] = {}

    async def incr(self, key: str) -> int:
        self.counters[key] = self.counters.get(key, 0) + 1
        return self.counters[key]

    async def expire(self, key: str, ttl: int) -> None:
        self.ttls[key] = ttl


class RateLimitTests(unittest.IsolatedAsyncioTestCase):
    def tearDown(self) -> None:
        redis_mod._client = None

    async def test_fails_open_without_redis(self) -> None:
        redis_mod._client = None
        self.assertTrue(await ratelimit.hit("bet", 1, limit=1, window_seconds=10))

    async def test_blocks_after_limit_within_window(self) -> None:
        fake = _FakeRedis()
        redis_mod._client = fake  # type: ignore[assignment]
        self.assertTrue(await ratelimit.hit("bet", 42, limit=2, window_seconds=10))
        self.assertTrue(await ratelimit.hit("bet", 42, limit=2, window_seconds=10))
        self.assertFalse(await ratelimit.hit("bet", 42, limit=2, window_seconds=10))
        # Window was opened on the first hit.
        self.assertEqual(fake.ttls["rl:bet:42"], 10)

    async def test_limits_are_isolated_per_user(self) -> None:
        redis_mod._client = _FakeRedis()  # type: ignore[assignment]
        self.assertTrue(await ratelimit.hit("bet", 1, limit=1, window_seconds=10))
        self.assertTrue(await ratelimit.hit("bet", 2, limit=1, window_seconds=10))


if __name__ == "__main__":
    unittest.main()
