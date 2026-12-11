"""Production launch & verification checklist (from the blueprint, §8).

These are end-to-end database tests. They are skipped automatically when no
PostgreSQL is reachable, so the unit suite still runs anywhere.

Run against a throwaway database:
    set DATABASE_URL=postgresql://betting:betting@localhost:5432/betting_test
    python -m unittest discover -s tests -p "test_*.py" -v
"""
from __future__ import annotations

import asyncio
import itertools
import os
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import asyncpg

from app.db import pool as pool_mod
from app.db.migrate import run_migrations
from app.db.repositories import ledger as ledger_repo
from app.db.repositories import markets as markets_repo
from app.db.repositories import matches as matches_repo
from app.db.repositories import users as users_repo
from app.services import betting, settlement
from app.utils.money import to_money

_ids = itertools.count(1)


def _uid() -> int:
    return 900_000_000 + next(_ids)


class VerificationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        dsn = os.environ.get("DATABASE_URL")
        if not dsn:
            self.skipTest("DATABASE_URL not set")
        try:
            self.pool = await asyncpg.create_pool(
                dsn=dsn, min_size=1, max_size=10, init=pool_mod._init_connection
            )
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"no reachable database: {exc}")
            return
        await run_migrations(self.pool)

    async def asyncTearDown(self) -> None:
        if getattr(self, "pool", None):
            await self.pool.close()

    # ---- helpers -----------------------------------------------------------
    async def _seed_user(self, starting: str = "100") -> int:
        """Create a funded user with a matching DEPOSIT ledger row so the
        reconciliation invariant (SUM(ledger) == balance) holds from t=0."""
        tg_id = _uid()
        amount = to_money(starting)
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                user = await users_repo.get_or_create(
                    conn, tg_id, None, "Tester", amount
                )
                await ledger_repo.add_entry(
                    conn,
                    user_id=user["id"],
                    entry_type="DEPOSIT",
                    amount=amount,
                    balance_after=amount,
                    idempotency_key=f"deposit:{tg_id}",
                )
        return user["id"]

    async def _seed_market(
        self, *, odds: str = "2.000", kickoff_delta: timedelta = timedelta(hours=2),
        status: str = "UPCOMING",
    ) -> tuple[int, int]:
        tag = _uid()
        async with self.pool.acquire() as conn:
            match_id = await matches_repo.upsert_fixture(
                conn,
                external_fixture_id=f"test-{tag}",
                league="Test League",
                home_team="Alpha",
                away_team="Bravo",
                kickoff_at=datetime.now(timezone.utc) + kickoff_delta,
            )
            if status != "UPCOMING":
                await matches_repo.set_status(conn, match_id, status)
            await markets_repo.upsert_market(
                conn,
                match_id=match_id,
                market_type="1X2",
                selection_key="HOME",
                odds=Decimal(odds),
            )
            market_id = await conn.fetchval(
                "SELECT id FROM markets WHERE match_id = $1 AND selection_key = 'HOME'",
                match_id,
            )
        return match_id, market_id

    # ---- §8: Concurrency stress test --------------------------------------
    async def test_concurrency_only_one_bet_succeeds(self) -> None:
        user_id = await self._seed_user("100")
        _, market_id = await self._seed_market(odds="2.000")

        results = await asyncio.gather(
            *[
                betting.place_bet(
                    self.pool, user_id=user_id, market_id=market_id, stake=Decimal("100")
                )
                for _ in range(20)
            ]
        )
        succeeded = [r for r in results if r.ok]
        self.assertEqual(len(succeeded), 1, "exactly one bet must win the race")

        async with self.pool.acquire() as conn:
            balance = await conn.fetchval(
                "SELECT balance FROM users WHERE id = $1", user_id
            )
            bets = await conn.fetchval(
                "SELECT count(*) FROM bets WHERE user_id = $1", user_id
            )
        self.assertEqual(balance, Decimal("0.00"))
        self.assertEqual(bets, 1)

    # ---- §8: Kickoff cutoff test ------------------------------------------
    async def test_bet_rejected_after_kickoff(self) -> None:
        user_id = await self._seed_user("100")
        # Market still flag-open but kickoff already passed (stale inline button).
        _, market_id = await self._seed_market(
            kickoff_delta=timedelta(seconds=-5)
        )
        result = await betting.place_bet(
            self.pool, user_id=user_id, market_id=market_id, stake=Decimal("50")
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "MATCH_STARTED")

        async with self.pool.acquire() as conn:
            balance = await conn.fetchval(
                "SELECT balance FROM users WHERE id = $1", user_id
            )
        self.assertEqual(balance, Decimal("100.00"), "no funds may be locked")

    # ---- §8: Settlement replay test ---------------------------------------
    async def test_settlement_is_idempotent(self) -> None:
        user_id = await self._seed_user("100")
        match_id, market_id = await self._seed_market(odds="2.000")

        placed = await betting.place_bet(
            self.pool, user_id=user_id, market_id=market_id, stake=Decimal("100")
        )
        self.assertTrue(placed.ok)

        async with self.pool.acquire() as conn:
            await matches_repo.set_status(conn, match_id, "FINISHED", 2, 1)

        # Replaying the worker three times must credit exactly once.
        await settlement.settle_match(self.pool, match_id)
        await settlement.settle_match(self.pool, match_id)
        await settlement.settle_match(self.pool, match_id)

        async with self.pool.acquire() as conn:
            balance = await conn.fetchval(
                "SELECT balance FROM users WHERE id = $1", user_id
            )
            wins = await conn.fetchval(
                "SELECT count(*) FROM ledger_entries WHERE bet_id = $1 AND entry_type = 'BET_WIN'",
                placed.bet_id,
            )
        self.assertEqual(balance, Decimal("200.00"))
        self.assertEqual(wins, 1, "a winning bet must never be paid twice")

    # ---- §8: Ledger reconciliation ----------------------------------------
    async def test_ledger_reconciles_with_balance(self) -> None:
        user_id = await self._seed_user("100")
        match_id, market_id = await self._seed_market(odds="1.500")
        await betting.place_bet(
            self.pool, user_id=user_id, market_id=market_id, stake=Decimal("40")
        )
        async with self.pool.acquire() as conn:
            await matches_repo.set_status(conn, match_id, "FINISHED", 0, 2)  # HOME loses
        await settlement.settle_match(self.pool, match_id)

        async with self.pool.acquire() as conn:
            discrepancies = await ledger_repo.reconcile(conn)
        self.assertEqual(list(discrepancies), [])


if __name__ == "__main__":
    unittest.main()
