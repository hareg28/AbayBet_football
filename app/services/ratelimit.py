"""Redis-backed per-user rate limiting (blueprint §1).

A fixed-window counter (``INCR`` + ``EXPIRE``) is sufficient for abuse control
and keeps the moving parts small. The limiter *fails open*: if Redis is down a
user is allowed through rather than being unable to bet at all.
"""
from __future__ import annotations

from app.config import settings
from app.db.redis import get_redis
from app.utils.logging import get_logger

log = get_logger(__name__)


async def hit(
    scope: str, identity: int | str, limit: int, window_seconds: int
) -> bool:
    """Record one event for ``identity`` and return ``True`` while within the
    limit for the current ``window_seconds`` window."""
    client = get_redis()
    if client is None:  # limiter disabled (e.g. tests / Redis not wired)
        return True
    key = f"rl:{scope}:{identity}"
    try:
        count = await client.incr(key)
        if count == 1:
            await client.expire(key, window_seconds)
        return count <= limit
    except Exception:  # noqa: BLE001 - never block betting on a Redis hiccup
        log.warning("rate-limit check failed for %s", key, exc_info=True)
        return True


async def check_bet(user_id: int) -> bool:
    """Convenience wrapper for the bet-placement choke point."""
    return await hit("bet", user_id, settings.bet_rate_limit, settings.bet_rate_window)
