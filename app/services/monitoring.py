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
from aiogram.types import InlineKeyboardMarkup

from app.config import settings
from app.db.repositories import ledger as ledger_repo
from app.services.notifications import get_notifier
from app.utils.logging import get_logger

log = get_logger(__name__)

# Suppress duplicate Telegram alerts for an unchanged discrepancy while the
# periodic monitor continues checking it. A healthy result clears this state.
_last_ledger_alert_fingerprint: tuple[tuple[int, str, str], ...] | None = None


async def alert_admins(
    text: str, reply_markup: InlineKeyboardMarkup | None = None
) -> None:
    """Best-effort operational alert to every configured admin."""
    if not settings.admin_ids:
        log.warning("admin alert has no recipients (ADMIN_IDS is empty): %s", text)
        return
    notifier = get_notifier()
    if notifier is None:
        log.warning("admin alert dropped (notifier not ready): %s", text)
        return
    for admin_id in settings.admin_ids:
        await notifier.enqueue(admin_id, text, reply_markup)


async def check_ledger_reconciliation(pool: asyncpg.Pool) -> list[asyncpg.Record]:
    async with pool.acquire() as conn:
        return await ledger_repo.reconcile(conn)


async def monitor_health(pool: asyncpg.Pool) -> int:
    """Reconcile balances and alert admins on any discrepancy. Returns the
    number of discrepant users (0 == healthy)."""
    global _last_ledger_alert_fingerprint
    try:
        rows = await check_ledger_reconciliation(pool)
    except Exception:  # noqa: BLE001 - a monitoring failure must not crash the worker
        log.exception("ledger reconciliation check failed")
        return 0
    if not rows:
        _last_ledger_alert_fingerprint = None
        return 0
    log.error("ledger reconciliation found %d discrepant user(s)", len(rows))
    fingerprint = tuple(
        sorted(
            (int(row["id"]), str(row["balance"]), str(row["ledger_sum"]))
            for row in rows
        )
    )
    if fingerprint == _last_ledger_alert_fingerprint:
        log.info("suppressing repeat alert for unchanged ledger discrepancy")
        return len(rows)

    lines = ["🚨 <b>Ledger discrepancy detected</b>"]
    for row in rows[:20]:
        lines.append(
            f"user {row['id']} ({row['telegram_id']}): "
            f"balance {row['balance']} vs ledger {row['ledger_sum']}"
        )
    await alert_admins("\n".join(lines))
    _last_ledger_alert_fingerprint = fingerprint
    return len(rows)
