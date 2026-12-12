"""Scheduled job bodies.

Each function is idempotent and safe to run concurrently: fixtures and odds
are upserted, markets are closed with a single UPDATE, and settlement is
guarded by ``FOR UPDATE SKIP LOCKED`` plus ledger idempotency keys.
"""
from __future__ import annotations

import asyncpg

from app.config import settings
from app.db.repositories import matches as matches_repo
from app.services import markets as markets_service
from app.services import settlement
from app.services.notifications import NotificationService
from app.sports import FixtureDTO, get_odds_provider, get_provider
from app.utils.logging import get_logger
from app.utils.money import fmt

log = get_logger(__name__)


async def sync_fixtures(pool: asyncpg.Pool) -> int:
    """Every 6h: discover fixtures for the next 72h and publish their markets."""
    provider = get_provider()
    odds_provider = get_odds_provider()
    try:
        fixtures = await provider.upcoming_fixtures(within_hours=72)
    except Exception as exc:  # noqa: BLE001 - try the configured alternate feed
        log.warning("primary fixture feed failed: %s", exc)
        fixtures = []
    using_odds_fallback = False
    if not fixtures and odds_provider is not provider:
        # The configured fixture feed can be unavailable independently from
        # the odds feed (for example, an expired/suspended API-Football plan).
        # SportsGameOdds can provide both fixtures and prices for leagues the
        # configured account covers, so keep the app bettable from that feed.
        try:
            fixtures = await odds_provider.upcoming_fixtures(within_hours=72)
            using_odds_fallback = bool(fixtures)
            if fixtures:
                log.warning(
                    "primary fixture feed returned no events; using %s for fixtures",
                    type(odds_provider).__name__,
                )
        except Exception as exc:  # noqa: BLE001 - report fallback failure and keep startup alive
            log.warning("alternate fixture feed failed: %s", exc)
    count = 0
    fallback_matches: list[tuple[int, FixtureDTO]] = []
    async with pool.acquire() as conn:
        for fixture in fixtures:
            match_id = await matches_repo.upsert_fixture(
                conn,
                external_fixture_id=fixture.external_fixture_id,
                league=fixture.league,
                home_team=fixture.home_team,
                away_team=fixture.away_team,
                kickoff_at=fixture.kickoff_at,
            )
            count += 1
            if using_odds_fallback:
                fallback_matches.append((match_id, fixture))
    for match_id, fixture in fallback_matches:
        try:
            quotes = await odds_provider.odds_for(fixture)
            if quotes:
                await markets_service.sync_quotes(pool, match_id, quotes)
        except Exception as exc:  # noqa: BLE001 - keep other fixtures syncing
            log.warning(
                "fallback odds failed for %s vs %s: %s",
                fixture.home_team,
                fixture.away_team,
                exc,
            )
    # Seed/refresh odds so newly discovered fixtures are immediately bettable.
    await sync_odds(pool)
    log.info("fixture sync: %d fixtures", count)
    return count


async def sync_odds(pool: asyncpg.Pool) -> int:
    """Every 5–10 min: refresh pre-match odds for UPCOMING fixtures."""
    provider = get_provider()
    odds_provider = get_odds_provider()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, external_fixture_id, league, home_team, away_team, kickoff_at
            FROM matches
            WHERE status = 'UPCOMING' AND kickoff_at > now()
            ORDER BY kickoff_at ASC
            LIMIT 50
            """
        )
    updated = 0
    odds_feed_quotes = 0
    primary_feed_quotes = 0
    odds_feed_failed = False
    primary_feed_failed = False
    for row in rows:
        fixture = FixtureDTO(
            external_fixture_id=row["external_fixture_id"],
            league=row["league"] or "",
            home_team=row["home_team"],
            away_team=row["away_team"],
            kickoff_at=row["kickoff_at"],
        )
        quotes = []
        if not odds_feed_failed:
            try:
                quotes = await odds_provider.odds_for(fixture)
            except Exception as exc:  # noqa: BLE001 - fall back to the fixture feed
                odds_feed_failed = True
                log.warning("odds provider failed; skipping it for this sync: %s", exc)
        if quotes:
            odds_feed_quotes += len(quotes)
        elif odds_provider is not provider and not primary_feed_failed:
            # The odds feed may not cover a fixture's league. Try the fixture
            # provider before leaving the match without prices.
            try:
                quotes = await provider.odds_for(fixture)
                primary_feed_quotes += len(quotes)
            except Exception as exc:  # noqa: BLE001 - an unavailable feed isn't a worker crash
                primary_feed_failed = True
                log.warning(
                    "fixture provider odds unavailable; skipping it for this sync: %s",
                    exc,
                )
        if quotes:
            updated += await markets_service.sync_quotes(pool, row["id"], quotes)
    log.info(
        "odds sync: %d quotes across %d fixtures (odds feed=%d, fixture feed=%d)",
        updated, len(rows), odds_feed_quotes, primary_feed_quotes,
    )
    return updated


async def lock_markets(pool: asyncpg.Pool) -> int:
    """Every 30s: close markets within 1 minute of kickoff (anti-courtsiding)."""
    closed = await markets_service.lock_due_markets(pool, window_minutes=1)
    if closed:
        log.info("closed %d market(s) ahead of kickoff", closed)
    return closed


async def poll_live(pool: asyncpg.Pool, notifier: NotificationService) -> int:
    """Every 60s: refresh live scores and finalise completed fixtures."""
    provider = get_provider()
    async with pool.acquire() as conn:
        rows = await matches_repo.list_live_or_stale(conn)
    if not rows:
        return 0

    by_ext = {r["external_fixture_id"]: r for r in rows}
    statuses = await provider.live_statuses(list(by_ext.keys()))

    newly_finished: list[int] = []
    async with pool.acquire() as conn:
        async with conn.transaction():
            for st in statuses:
                row = by_ext.get(st.external_fixture_id)
                if row is None:
                    continue
                await matches_repo.set_status(
                    conn, row["id"], st.status, st.home_goals, st.away_goals
                )
                if st.status == "FINISHED" and row["status"] != "FINISHED":
                    newly_finished.append(row["id"])

    for match_id in newly_finished:
        await _settle_and_notify(pool, match_id, notifier)
    if newly_finished:
        log.info("finalised %d match(es)", len(newly_finished))
    return len(newly_finished)


async def settle_finished(pool: asyncpg.Pool, notifier: NotificationService) -> int:
    """Safety-net sweep: settle any FINISHED/VOID fixture with pending bets."""
    async with pool.acquire() as conn:
        rows = await matches_repo.list_finished_needing_settlement(conn)
    total = 0
    for row in rows:
        total += await _settle_and_notify(pool, row["id"], notifier)
    return total


async def _settle_and_notify(
    pool: asyncpg.Pool, match_id: int, notifier: NotificationService
) -> int:
    outcomes = await settlement.settle_match(pool, match_id)
    sym = settings.currency_symbol
    for out in outcomes:
        if out.telegram_id is None:
            continue
        if out.status == "WON":
            text = (
                f"✅ <b>Bet won</b>\n{out.match_label}\n"
                f"Return: <b>+{fmt(out.credit)} {sym}</b> @ {out.locked_odds}"
            )
        elif out.status == "VOID":
            text = (
                f"↩️ <b>Bet void — stake refunded</b>\n{out.match_label}\n"
                f"Refund: <b>+{fmt(out.credit)} {sym}</b>"
            )
        else:
            text = f"❌ <b>Bet lost</b>\n{out.match_label}\nStake: -{fmt(out.stake)} {sym}"
        await notifier.enqueue(out.telegram_id, text)
    return len(outcomes)
