"""User account queries."""
from __future__ import annotations

from decimal import Decimal

import asyncpg

from app.db.repositories import ledger as ledger_repo


async def get_by_telegram_id(
    conn: asyncpg.Connection, telegram_id: int
) -> asyncpg.Record | None:
    return await conn.fetchrow(
        "SELECT * FROM users WHERE telegram_id = $1", telegram_id
    )


async def get_or_create(
    conn: asyncpg.Connection,
    telegram_id: int,
    username: str | None,
    first_name: str | None,
    starting_balance: Decimal,
) -> asyncpg.Record:
    """Fetch the user or create it, granting the beta starting balance.

    ``ON CONFLICT`` keeps identity details current across /start and Mini App visits.
    The grant is mirrored into ``ledger_entries`` so the stored balance and the
    ledger always agree; the idempotency key credits a revisiting user only once.
    """
    await conn.execute(
        """
        INSERT INTO users (telegram_id, username, first_name, balance)
        VALUES ($1, $2, $3, $4)
        ON CONFLICT (telegram_id) DO UPDATE SET
            username = COALESCE(EXCLUDED.username, users.username),
            first_name = COALESCE(EXCLUDED.first_name, users.first_name)
        """,
        telegram_id,
        username,
        first_name,
        starting_balance,
    )
    row = await get_by_telegram_id(conn, telegram_id)
    assert row is not None
    await ensure_starting_balance_ledger(conn, row, starting_balance)
    return row


async def ensure_starting_balance_ledger(
    conn: asyncpg.Connection,
    user: asyncpg.Record,
    starting_balance: Decimal,
) -> bool:
    """Record a missing signup grant without changing the stored balance.

    This repairs accounts created before signup grants were written to the
    ledger. Only backfill when the balance gap is exactly the configured
    starting grant; other discrepancies need separate investigation.
    """
    if starting_balance <= 0:
        return False

    user_id = user["id"]
    idempotency_key = f"signup:{user_id}"
    exists = await conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM ledger_entries WHERE idempotency_key = $1)",
        idempotency_key,
    )
    if exists:
        return False

    ledger_sum = await conn.fetchval(
        "SELECT COALESCE(SUM(amount), 0) FROM ledger_entries WHERE user_id = $1",
        user_id,
    )
    if user["balance"] - Decimal(ledger_sum or 0) != starting_balance:
        return False

    entry_id = await ledger_repo.add_entry(
        conn,
        user_id=user_id,
        entry_type="ADMIN_ADJUST",
        amount=starting_balance,
        balance_after=starting_balance,
        idempotency_key=idempotency_key,
        meta={"reason": "starting balance ledger backfill"},
    )
    return entry_id is not None


async def get_by_id(conn: asyncpg.Connection, user_id: int) -> asyncpg.Record | None:
    return await conn.fetchrow("SELECT * FROM users WHERE id = $1", user_id)


async def lock_balance(conn: asyncpg.Connection, user_id: int) -> asyncpg.Record | None:
    """``SELECT ... FOR UPDATE`` — serialises concurrent bets on one account."""
    return await conn.fetchrow(
        "SELECT id, balance, is_banned FROM users WHERE id = $1 FOR UPDATE",
        user_id,
    )


async def set_banned(
    conn: asyncpg.Connection, user_id: int, banned: bool
) -> None:
    await conn.execute(
        "UPDATE users SET is_banned = $2 WHERE id = $1", user_id, banned
    )


async def set_role(conn: asyncpg.Connection, telegram_id: int, role: str) -> None:
    """Grant or revoke the console ``admin`` role (``admin`` | ``player``)."""
    await conn.execute(
        "UPDATE users SET role = $2 WHERE telegram_id = $1", telegram_id, role
    )


async def set_phone_number(
    conn: asyncpg.Connection, telegram_id: int, phone_number: str
) -> None:
    await conn.execute(
        "UPDATE users SET phone_number = $2 WHERE telegram_id = $1",
        telegram_id,
        phone_number,
    )


async def adjust_balance(
    conn: asyncpg.Connection, user_id: int, delta: Decimal
) -> Decimal:
    """Atomically add ``delta`` (may be negative) and return the new balance.

    The ``balance >= 0`` CHECK constraint rejects over-withdrawal.
    """
    return await conn.fetchval(
        "UPDATE users SET balance = balance + $2 WHERE id = $1 RETURNING balance",
        user_id,
        delta,
    )
