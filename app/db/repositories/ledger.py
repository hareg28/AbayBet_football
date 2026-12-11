"""Append-only ledger queries.

``ledger_entries`` is the immutable source of truth for every balance change.
A unique ``idempotency_key`` protects against double-crediting when a worker
or request is retried.
"""
from __future__ import annotations

from decimal import Decimal

import asyncpg


async def add_entry(
    conn: asyncpg.Connection,
    *,
    user_id: int,
    entry_type: str,
    amount: Decimal,
    balance_after: Decimal,
    idempotency_key: str,
    bet_id: int | None = None,
    meta: dict | None = None,
) -> int | None:
    """Insert a ledger row. Returns the row id, or ``None`` if the
    ``idempotency_key`` already exists (i.e. this credit already happened)."""
    row = await conn.fetchrow(
        """
        INSERT INTO ledger_entries
            (user_id, bet_id, entry_type, amount, balance_after,
             idempotency_key, meta)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        ON CONFLICT (idempotency_key) DO NOTHING
        RETURNING id
        """,
        user_id,
        bet_id,
        entry_type,
        amount,
        balance_after,
        idempotency_key,
        meta or {},
    )
    return row["id"] if row else None


async def list_for_user(
    conn: asyncpg.Connection, user_id: int, limit: int = 20
) -> list[asyncpg.Record]:
    return await conn.fetch(
        """
        SELECT * FROM ledger_entries
        WHERE user_id = $1
        ORDER BY created_at DESC
        LIMIT $2
        """,
        user_id,
        limit,
    )


async def total_deposited(conn: asyncpg.Connection, user_id: int) -> Decimal:
    """Cumulative amount the user has deposited.

    Deposited funds are never withdrawable, so ``balance - total_deposited`` is
    the amount the user may actually cash out (their winnings/profit).
    """
    value = await conn.fetchval(
        """
        SELECT COALESCE(SUM(amount), 0) FROM ledger_entries
        WHERE user_id = $1 AND entry_type = 'DEPOSIT'
        """,
        user_id,
    )
    return Decimal(value or 0)


async def reconcile(conn: asyncpg.Connection) -> list[asyncpg.Record]:
    """Return users whose ledger sum diverges from their stored balance."""
    return await conn.fetch(
        """
        SELECT u.id, u.telegram_id, u.balance,
               COALESCE(SUM(l.amount), 0) AS ledger_sum
        FROM users u
        LEFT JOIN ledger_entries l ON l.user_id = u.id
        GROUP BY u.id
        HAVING COALESCE(SUM(l.amount), 0) <> u.balance
        """
    )
