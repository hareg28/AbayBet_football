"""Database-backed tests for virtual-points wallet requests."""
from __future__ import annotations

import os
import time
import unittest

import asyncpg
from fastapi import HTTPException

from app.config import settings
from app.db import pool as pool_mod
from app.db.migrate import run_migrations
from app.web.api import WalletRequestReview, review_wallet_request


class WalletWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        dsn = os.environ.get("DATABASE_URL")
        if not dsn:
            self.skipTest("DATABASE_URL not set")
        try:
            self.pool = await asyncpg.create_pool(
                dsn=dsn, min_size=1, max_size=4, init=pool_mod._init_connection
            )
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"no reachable database: {exc}")
            return
        await run_migrations(self.pool)
        self.original_admin_ids = list(settings.admin_ids)
        self.admin_id = 987654321
        settings.admin_ids = [*self.original_admin_ids, self.admin_id]

    async def asyncTearDown(self) -> None:
        if hasattr(self, "original_admin_ids"):
            settings.admin_ids = self.original_admin_ids
        if getattr(self, "pool", None):
            await self.pool.close()

    async def test_deposit_approval_credits_once_and_is_audited(self) -> None:
        telegram_id = 1_700_000_000_000 + time.time_ns() % 1_000_000_000
        async with self.pool.acquire() as conn:
            user_id = await conn.fetchval(
                """
                INSERT INTO users (telegram_id, first_name, balance)
                VALUES ($1, 'Wallet Tester', 0)
                RETURNING id
                """,
                telegram_id,
            )
            request_id = await conn.fetchval(
                """
                INSERT INTO wallet_requests (user_id, request_type, amount, note)
                VALUES ($1, 'DEPOSIT', 25.00, 'integration test')
                RETURNING id
                """,
                user_id,
            )

        reviewed = await review_wallet_request(
            request_id,
            WalletRequestReview(approve=True),
            user={"telegram_id": self.admin_id},
        )
        self.assertEqual(reviewed["status"], "APPROVED")
        self.assertEqual(reviewed["balance"], "25.00")

        with self.assertRaises(HTTPException) as duplicate:
            await review_wallet_request(
                request_id,
                WalletRequestReview(approve=True),
                user={"telegram_id": self.admin_id},
            )
        self.assertEqual(duplicate.exception.status_code, 409)

        async with self.pool.acquire() as conn:
            balance = await conn.fetchval(
                "SELECT balance FROM users WHERE id = $1", user_id
            )
            credits = await conn.fetchval(
                """
                SELECT count(*) FROM ledger_entries
                WHERE user_id = $1 AND idempotency_key = $2
                """,
                user_id,
                f"wallet-request:{request_id}:deposit",
            )
        self.assertEqual(balance, 25)
        self.assertEqual(credits, 1)


    async def _seed_withdrawal(self, balance: float, amount: float) -> tuple[int, int]:
        """Create a funded user, debit a withdrawal and park it as PENDING.

        Mirrors ``POST /api/wallet/withdrawal-requests``: the amount leaves the
        wallet up-front, which is exactly why approving must not credit again
        and rejecting must refund.
        """
        telegram_id = 1_700_000_000_000 + time.time_ns() % 1_000_000_000
        async with self.pool.acquire() as conn:
            user_id = await conn.fetchval(
                """
                INSERT INTO users (telegram_id, first_name, balance)
                VALUES ($1, 'Withdrawal Tester', $2)
                RETURNING id
                """,
                telegram_id,
                balance,
            )
            await conn.execute(
                "UPDATE users SET balance = balance - $2 WHERE id = $1",
                user_id,
                amount,
            )
            request_id = await conn.fetchval(
                """
                INSERT INTO wallet_requests (user_id, request_type, amount, payment_method, account_ref)
                VALUES ($1, 'WITHDRAWAL', $2, 'TELEBIRR', '0911000000')
                RETURNING id
                """,
                user_id,
                amount,
            )
            await conn.execute(
                """
                INSERT INTO ledger_entries
                    (user_id, entry_type, amount, balance_after, idempotency_key)
                VALUES ($1, 'WITHDRAWAL', $2, $3, $4)
                """,
                user_id,
                -amount,
                balance - amount,
                f"withdraw-req:{request_id}",
            )
        return user_id, request_id

    async def test_withdrawal_approval_marks_reviewed_without_crediting(self) -> None:
        user_id, request_id = await self._seed_withdrawal(balance=100, amount=40)

        reviewed = await review_wallet_request(
            request_id,
            WalletRequestReview(approve=True),
            user={"telegram_id": self.admin_id},
        )
        self.assertEqual(reviewed["status"], "APPROVED")
        # Approval settles the payout out-of-band, so the wallet is untouched.
        self.assertIsNone(reviewed["balance"])

        async with self.pool.acquire() as conn:
            balance = await conn.fetchval(
                "SELECT balance FROM users WHERE id = $1", user_id
            )
            credits = await conn.fetchval(
                "SELECT count(*) FROM ledger_entries WHERE user_id = $1 AND amount > 0",
                user_id,
            )
        self.assertEqual(balance, 60)
        self.assertEqual(credits, 0)

    async def test_withdrawal_rejection_refunds_the_debited_amount(self) -> None:
        user_id, request_id = await self._seed_withdrawal(balance=100, amount=40)

        reviewed = await review_wallet_request(
            request_id,
            WalletRequestReview(approve=False, note="invalid account"),
            user={"telegram_id": self.admin_id},
        )
        self.assertEqual(reviewed["status"], "REJECTED")
        self.assertEqual(reviewed["balance"], "100.00")

        async with self.pool.acquire() as conn:
            balance = await conn.fetchval(
                "SELECT balance FROM users WHERE id = $1", user_id
            )
            refunds = await conn.fetchval(
                """
                SELECT count(*) FROM ledger_entries
                WHERE user_id = $1 AND idempotency_key = $2
                """,
                user_id,
                f"wallet-request:{request_id}:refund",
            )
        self.assertEqual(balance, 100)
        self.assertEqual(refunds, 1)


if __name__ == "__main__":
    unittest.main()
