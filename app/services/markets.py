"""Market lifecycle helpers: publish/refresh prices and void fixtures."""
from __future__ import annotations

import asyncpg

import app.db.repositories.markets as markets_repo
import app.db.repositories.matches as matches_repo
from app.sports import MarketQuote


async def sync_quotes(
    pool: asyncpg.Pool, match_id: int, quotes: list[MarketQuote]
) -> int:
    """Upsert the latest prices for a fixture's markets."""
    async with pool.acquire() as conn:
        async with conn.transaction():
            for quote in quotes:
                await markets_repo.upsert_market(
                    conn,
                    match_id=match_id,
                    market_type=quote.market_type,
                    selection_key=quote.selection_key,
                    odds=quote.odds,
                    line_value=quote.line_value,
                )
    return len(quotes)


async def void_match(pool: asyncpg.Pool, match_id: int) -> int:
    """Mark a fixture VOID and close its markets (refunds handled by the
    settlement engine)."""
    async with pool.acquire() as conn:
        async with conn.transaction():
            await matches_repo.set_status(conn, match_id, "VOID")
            closed = await markets_repo.freeze_for_match(conn, match_id)
    return closed


async def freeze_match_markets(pool: asyncpg.Pool, match_id: int) -> int:
    """Manually close every market on a fixture (admin /freeze_market)."""
    async with pool.acquire() as conn:
        return await markets_repo.freeze_for_match(conn, match_id)


async def lock_due_markets(pool: asyncpg.Pool, window_minutes: int = 1) -> int:
    """Close markets that are within ``window_minutes`` of kickoff."""
    async with pool.acquire() as conn:
        return await markets_repo.lock_markets_before_kickoff(conn, window_minutes)
