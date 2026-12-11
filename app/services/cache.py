"""Short-lived Redis cache for read-heavy fixture lists (blueprint §1).

The Mini App polls the upcoming-fixtures endpoint frequently; a few seconds of
caching spares PostgreSQL without serving noticeably stale data. Reads and
writes fail open — a cache miss simply falls through to the database.
"""
from __future__ import annotations

import json

from app.config import settings
from app.db.redis import get_redis
from app.utils.logging import get_logger

log = get_logger(__name__)


async def get_json(key: str) -> object | None:
    client = get_redis()
    if client is None:
        return None
    try:
        raw = await client.get(key)
    except Exception:  # noqa: BLE001
        log.warning("cache read failed for %s", key, exc_info=True)
        return None
    return json.loads(raw) if raw else None


async def set_json(key: str, value: object, ttl: int | None = None) -> None:
    client = get_redis()
    if client is None:
        return
    try:
        await client.set(
            key, json.dumps(value), ex=ttl or settings.fixture_cache_ttl
        )
    except Exception:  # noqa: BLE001
        log.warning("cache write failed for %s", key, exc_info=True)
