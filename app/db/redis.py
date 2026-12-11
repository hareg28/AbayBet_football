"""Shared async Redis client.

aiogram owns its own connection for FSM storage; this process-wide client backs
the bits of the blueprint's Redis layer that we control directly: per-user
rate-limit counters and the short-lived fixture-list cache. Every consumer must
degrade gracefully when Redis is unavailable.
"""
from __future__ import annotations

import redis.asyncio as aioredis

from app.config import settings

_client: aioredis.Redis | None = None


async def init_redis() -> aioredis.Redis:
    global _client
    if _client is None:
        _client = aioredis.from_url(
            settings.redis_url, decode_responses=True, health_check_interval=30
        )
    return _client


async def close_redis() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


def get_redis() -> aioredis.Redis | None:
    return _client
