"""Operational alerts and health monitoring (blueprint §8).

Covers the *monitoring* half of the launch checklist: manual/automated actions,
worker failures and webhook errors are pushed to the admin allowlist, and a
periodic job reconciles the ledger against stored balances so any divergence is
surfaced immediately instead of silently corrupting money.

(The *backup* half — automated daily PostgreSQL dumps — lives out of process in
``scripts/backup.sh`` and the ``backup`` compose service.)
"""
from __future__ import annotations

import asyncpg

from app.config import settings
from app.db.repositories import ledger as ledger_repo
from app.services.notifications import get_notifier
from app.utils.logging import get_logger

log = get_logger(__name__)


async def alert_admins(text: str) -> None:
    """Best-effort operational alert to every configured admin."""
    if not settings.admin_ids:
        return
    notifier = get_notifier()
    if notifier is None:
        log.warning("admin alert dropped (notifier not ready): %s", text)
        return
    for admin_id in settings.admin_ids:
        await notifier.enqueue(admin_id, text)


async def check_ledger_reconciliation(pool: asyncpg.Pool) -> list[asyncpg.Record]:
    async with pool.acquire() as conn:
        return await ledger_repo.reconcile(conn)


async def monitor_health(pool: asyncpg.Pool) -> int:
    """Reconcile balances and alert admins on any discrepancy. Returns the
    number of discrepant users (0 == healthy)."""
    try:
        rows = await check_ledger_reconciliation(pool)
    except Exception:  # noqa: BLE001 - a monitoring failure must not crash the worker
        log.exception("ledger reconciliation check failed")
        return 0
    if not rows:
        return 0
    log.error("ledger reconciliation found %d discrepant user(s)", len(rows))
    lines = ["🚨 <b>Ledger discrepancy detected</b>"]
    for row in rows[:20]:
        lines.append(
            f"user {row['id']} ({row['telegram_id']}): "
            f"balance {row['balance']} vs ledger {row['ledger_sum']}"
        )
    await alert_admins("\n".join(lines))
    return len(rows)
