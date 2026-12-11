"""Bet ticket queries."""
from __future__ import annotations

from decimal import Decimal

import asyncpg


async def insert(
    conn: asyncpg.Connection,
    *,
    user_id: int,
    match_id: int,
    market_id: int,
    selection_key: str,
    locked_odds: Decimal,
    stake: Decimal,
    potential_payout: Decimal,
) -> int:
    return await conn.fetchval(
        """
        INSERT INTO bets
            (user_id, match_id, market_id, selection_key, locked_odds,
             stake, potential_payout, status)
        VALUES ($1, $2, $3, $4, $5, $6, $7, 'PENDING')
        RETURNING id
        """,
        user_id,
        match_id,
        market_id,
        selection_key,
        locked_odds,
        stake,
        potential_payout,
    )


async def insert_accumulator(
    conn: asyncpg.Connection,
    *,
    user_id: int,
    combined_odds: Decimal,
    stake: Decimal,
    potential_payout: Decimal,
    bonus_pct: Decimal = Decimal("0"),
) -> int:
    """Open an accumulator ticket. ``match_id``/``market_id`` stay NULL — the
    ticket is defined entirely by its rows in ``bet_legs``."""
    return await conn.fetchval(
        """
        INSERT INTO bets
            (user_id, match_id, market_id, selection_key, locked_odds,
             stake, potential_payout, status, bet_type, bonus_pct)
        VALUES ($1, NULL, NULL, 'ACCUMULATOR', $2, $3, $4, 'PENDING', 'ACCUMULATOR', $5)
        RETURNING id
        """,
        user_id,
        combined_odds,
        stake,
        potential_payout,
        bonus_pct,
    )


async def insert_leg(
    conn: asyncpg.Connection,
    *,
    bet_id: int,
    match_id: int,
    market_id: int,
    selection_key: str,
    locked_odds: Decimal,
) -> int:
    return await conn.fetchval(
        """
        INSERT INTO bet_legs
            (bet_id, match_id, market_id, selection_key, locked_odds)
        VALUES ($1, $2, $3, $4, $5)
        RETURNING id
        """,
        bet_id,
        match_id,
        market_id,
        selection_key,
        locked_odds,
    )


async def list_for_user(
    conn: asyncpg.Connection,
    user_id: int,
    limit: int = 15,
    bet_id: int | None = None,
) -> list[asyncpg.Record]:
    return await conn.fetch(
        """
        SELECT b.*, m.home_team, m.away_team, m.kickoff_at, m.status AS match_status,
               (SELECT count(*) FROM bet_legs bl WHERE bl.bet_id = b.id) AS leg_count
        FROM bets b
        LEFT JOIN matches m ON m.id = b.match_id
        WHERE b.user_id = $1
          AND ($2::bigint IS NULL OR b.id = $2)
        ORDER BY b.created_at DESC
        LIMIT $3
        """,
        user_id,
        bet_id,
        limit,
    )


async def lock_ticket(
    conn: asyncpg.Connection, bet_id: int
) -> asyncpg.Record | None:
    return await conn.fetchrow(
        "SELECT * FROM bets WHERE id = $1 FOR UPDATE", bet_id
    )


async def mark_cashout(
    conn: asyncpg.Connection, bet_id: int, cashout_amount: Decimal
) -> None:
    await conn.execute(
        """
        UPDATE bets
        SET status = 'CASHOUT', cashout_amount = $2, settled_at = now()
        WHERE id = $1
        """,
        bet_id,
        cashout_amount,
    )


async def get_legs_for_bet(
    conn: asyncpg.Connection, bet_id: int
) -> list[asyncpg.Record]:
    return await conn.fetch(
        """
        SELECT bl.*, mk.market_type, mk.line_value
        FROM bet_legs bl
        JOIN markets mk ON mk.id = bl.market_id
        WHERE bl.bet_id = $1
        ORDER BY bl.id
        """,
        bet_id,
    )


async def get_legs_with_matches(
    conn: asyncpg.Connection, bet_id: int
) -> list[asyncpg.Record]:
    """Legs of an accumulator including the fixture and market they belong to."""
    return await conn.fetch(
        """
        SELECT bl.selection_key, bl.locked_odds, bl.leg_status,
               mk.market_type, mk.line_value,
               m.home_team, m.away_team, m.kickoff_at, m.status AS match_status
        FROM bet_legs bl
        JOIN markets mk ON mk.id = bl.market_id
        JOIN matches m ON m.id = bl.match_id
        WHERE bl.bet_id = $1
        ORDER BY bl.id
        """,
        bet_id,
    )


async def lock_pending_legs_for_match(
    conn: asyncpg.Connection, match_id: int
) -> list[asyncpg.Record]:
    """Lock PENDING legs of accumulators that belong to this fixture.

    ``SKIP LOCKED`` lets concurrent settlement workers proceed without blocking.
    """
    return await conn.fetch(
        """
        SELECT bl.*, mk.market_type, mk.line_value
        FROM bet_legs bl
        JOIN markets mk ON mk.id = bl.market_id
        WHERE bl.match_id = $1 AND bl.leg_status = 'PENDING'
        FOR UPDATE OF bl SKIP LOCKED
        """,
        match_id,
    )


async def set_leg_status(
    conn: asyncpg.Connection, leg_id: int, status: str
) -> None:
    await conn.execute(
        "UPDATE bet_legs SET leg_status = $2, settled_at = now() WHERE id = $1",
        leg_id,
        status,
    )


async def lock_pending_for_match(
    conn: asyncpg.Connection, match_id: int
) -> list[asyncpg.Record]:
    """Grade-safe selection: lock only PENDING rows and skip rows another
    worker is already grading (``SKIP LOCKED``)."""
    return await conn.fetch(
        """
        SELECT b.*, mk.market_type, mk.line_value
        FROM bets b
        JOIN markets mk ON mk.id = b.market_id
        WHERE b.match_id = $1 AND b.status = 'PENDING'
        FOR UPDATE OF b SKIP LOCKED
        """,
        match_id,
    )


async def set_status(
    conn: asyncpg.Connection, bet_id: int, status: str
) -> None:
    await conn.execute(
        "UPDATE bets SET status = $2, settled_at = now() WHERE id = $1",
        bet_id,
        status,
    )
