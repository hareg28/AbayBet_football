"""Market (purchasable outcome) queries."""
from __future__ import annotations

from decimal import Decimal

import asyncpg


async def upsert_market(
    conn: asyncpg.Connection,
    *,
    match_id: int,
    market_type: str,
    selection_key: str,
    odds: Decimal,
    line_value: Decimal | None = None,
    is_open: bool = True,
) -> None:
    await conn.execute(
        """
        INSERT INTO markets
            (match_id, market_type, selection_key, line_value, odds, is_open)
        VALUES ($1, $2, $3, $4, $5, $6)
        ON CONFLICT (match_id, market_type, selection_key) DO UPDATE SET
            line_value = EXCLUDED.line_value,
            odds       = EXCLUDED.odds,
            updated_at = now()
        """,
        match_id,
        market_type,
        selection_key,
        line_value,
        odds,
        is_open,
    )


async def get(conn: asyncpg.Connection, market_id: int) -> asyncpg.Record | None:
    return await conn.fetchrow("SELECT * FROM markets WHERE id = $1", market_id)


async def get_with_match(
    conn: asyncpg.Connection, market_id: int
) -> asyncpg.Record | None:
    return await conn.fetchrow(
        """
        SELECT mk.id, mk.market_type, mk.selection_key, mk.line_value, mk.odds,
               mk.is_open, mk.match_id,
               m.status AS match_status, m.kickoff_at, m.home_team, m.away_team
        FROM markets mk
        JOIN matches m ON m.id = mk.match_id
        WHERE mk.id = $1
        """,
        market_id,
    )


async def lock_with_match(
    conn: asyncpg.Connection, market_id: int
) -> asyncpg.Record | None:
    """Lock the market row and read its fixture state in one shot.

    ``FOR UPDATE OF mk`` serialises concurrent bet placements on the same
    outcome so odds/status cannot change under a placement.
    """
    return await conn.fetchrow(
        """
        SELECT mk.id, mk.match_id, mk.market_type, mk.selection_key,
               mk.line_value, mk.odds, mk.is_open,
               m.status AS match_status, m.kickoff_at,
               m.home_team, m.away_team
        FROM markets mk
        JOIN matches m ON m.id = mk.match_id
        WHERE mk.id = $1
        FOR UPDATE OF mk
        """,
        market_id,
    )


async def list_open_for_match(
    conn: asyncpg.Connection, match_id: int
) -> list[asyncpg.Record]:
    return await conn.fetch(
        """
        SELECT * FROM markets
        WHERE match_id = $1 AND is_open = TRUE
        ORDER BY market_type, selection_key
        """,
        match_id,
    )


async def lock_markets_before_kickoff(
    conn: asyncpg.Connection, window_minutes: int = 1
) -> int:
    """Close markets slightly ahead of kickoff to prevent courtsiding.

    Returns the number of markets closed.
    """
    rows = await conn.fetch(
        """
        UPDATE markets mk
        SET is_open = FALSE, updated_at = now()
        FROM matches m
        WHERE mk.match_id = m.id
          AND mk.is_open = TRUE
          AND m.kickoff_at <= now() + make_interval(mins => $1)
        RETURNING mk.id
        """,
        window_minutes,
    )
    return len(rows)


async def freeze_for_match(conn: asyncpg.Connection, match_id: int) -> int:
    rows = await conn.fetch(
        """
        UPDATE markets SET is_open = FALSE, updated_at = now()
        WHERE match_id = $1 AND is_open = TRUE
        RETURNING id
        """,
        match_id,
    )
    return len(rows)
