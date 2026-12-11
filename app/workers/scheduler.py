"""APScheduler wiring for the ingestion/settlement workers."""
from __future__ import annotations

import asyncio

import asyncpg
from apscheduler.events import EVENT_JOB_ERROR
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

from app.config import settings
from app.services.monitoring import alert_admins, monitor_health
from app.services.notifications import NotificationService
from app.workers import jobs


def _on_job_error(event) -> None:
    """Forward any uncaught worker exception to the admin allowlist (covers
    sports-API failures, settlement errors, etc.)."""
    detail = str(event.exception)[:400]
    asyncio.create_task(
        alert_admins(
            f"⚠️ <b>Worker job failed</b>: <code>{event.job_id}</code>\n"
            f"<pre>{detail}</pre>"
        )
    )


def build_scheduler(
    pool: asyncpg.Pool, notifier: NotificationService
) -> AsyncIOScheduler:
    """Create the interval scheduler. Jobs are coalesced and single-instance so
    a slow run never overlaps itself."""
    scheduler = AsyncIOScheduler(timezone="UTC")
    common = {"max_instances": 1, "coalesce": True, "misfire_grace_time": 30}
    scheduler.add_listener(_on_job_error, EVENT_JOB_ERROR)

    scheduler.add_job(
        jobs.sync_fixtures,
        IntervalTrigger(seconds=settings.fixture_sync_interval),
        args=[pool],
        id="sync_fixtures",
        **common,
    )
    scheduler.add_job(
        jobs.sync_odds,
        IntervalTrigger(seconds=settings.odds_sync_interval),
        args=[pool],
        id="sync_odds",
        **common,
    )
    scheduler.add_job(
        jobs.lock_markets,
        IntervalTrigger(seconds=settings.market_lock_interval),
        args=[pool],
        id="lock_markets",
        **common,
    )
    scheduler.add_job(
        jobs.poll_live,
        IntervalTrigger(seconds=settings.live_poll_interval),
        args=[pool, notifier],
        id="poll_live",
        **common,
    )
    scheduler.add_job(
        jobs.settle_finished,
        IntervalTrigger(seconds=120),
        args=[pool, notifier],
        id="settle_finished",
        **common,
    )
    scheduler.add_job(
        monitor_health,
        IntervalTrigger(seconds=settings.monitor_interval),
        args=[pool],
        id="monitor_health",
        **common,
    )
    return scheduler
