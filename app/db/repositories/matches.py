"""Fixture (match) queries."""
from __future__ import annotations

from datetime import datetime

import asyncpg

FINISHED = "FINISHED"
PENDING_SETTLEMENT = ("FINISHED",)


async def upsert_fixture(
    conn: asyncpg.Connection,
    *,
    external_fixture_id: str,
    league: str | None,
    home_team: str,
    away_team: str,
    kickoff_at: datetime,
) -> int:
    """Insert or update a fixture keyed on the provider's fixture id."""
    return await conn.fetchval(
        """
        INSERT INTO matches
            (external_fixture_id, league, home_team, away_team, kickoff_at, status)
        VALUES ($1, $2, $3, $4, $5, 'UPCOMING')
        ON CONFLICT (external_fixture_id) DO UPDATE SET
            league     = EXCLUDED.league,
            home_team  = EXCLUDED.home_team,
            away_team  = EXCLUDED.away_team,
            kickoff_at = EXCLUDED.kickoff_at,
            updated_at = now()
        RETURNING id
        """,
        external_fixture_id,
        league,
        home_team,
        away_team,
        kickoff_at,
    )


async def get(conn: asyncpg.Connection, match_id: int) -> asyncpg.Record | None:
    return await conn.fetchrow("SELECT * FROM matches WHERE id = $1", match_id)


async def list_upcoming(
    conn: asyncpg.Connection,
    limit: int = 6,
    offset: int = 0,
    popular_first: bool = False,
) -> list[asyncpg.Record]:
    return await conn.fetch(
        """
        SELECT * FROM matches AS m
        WHERE m.status = 'UPCOMING' AND m.kickoff_at > now()
          AND EXISTS (
              SELECT 1 FROM markets AS mk
              WHERE mk.match_id = m.id AND mk.is_open = true
          )
        ORDER BY
            CASE
                WHEN $3 AND lower(coalesce(m.league, '')) LIKE '%ethiopia%' THEN 0
                WHEN $3 AND lower(coalesce(m.league, '')) LIKE '%england%' THEN 1
                WHEN $3 AND lower(coalesce(m.league, '')) LIKE '%spain%' THEN 2
                WHEN $3 AND lower(coalesce(m.league, '')) LIKE '%italy%' THEN 3
                WHEN $3 AND lower(coalesce(m.league, '')) LIKE '%germany%' THEN 4
                WHEN $3 AND lower(coalesce(m.league, '')) LIKE '%france%' THEN 5
                WHEN $3 AND lower(coalesce(m.league, '')) LIKE '%portugal%' THEN 6
                WHEN $3 AND lower(coalesce(m.league, '')) LIKE '%netherlands%' THEN 7
                WHEN $3 AND lower(coalesce(m.league, '')) LIKE '%brazil%' THEN 8
                WHEN $3 AND lower(coalesce(m.league, '')) LIKE '%argentina%' THEN 9
                WHEN $3 AND lower(coalesce(m.league, '')) LIKE '%belgium%' THEN 10
                WHEN $3 AND lower(coalesce(m.league, '')) LIKE '%turkey%' THEN 11
                WHEN $3 AND lower(coalesce(m.league, '')) LIKE '%saudi arabia%' THEN 12
                WHEN $3 AND (
                    lower(coalesce(m.league, '')) LIKE '%united states%'
                    OR lower(coalesce(m.league, '')) LIKE '%usa%'
                ) THEN 13
                WHEN $3 AND lower(coalesce(m.league, '')) LIKE '%mexico%' THEN 14
                WHEN $3 AND lower(coalesce(m.league, '')) LIKE '%japan%' THEN 15
                WHEN $3 AND (
                    lower(coalesce(m.league, '')) LIKE '%uefa%'
                    OR lower(coalesce(m.league, '')) LIKE '%europe%'
                ) THEN 16
                WHEN $3 AND lower(coalesce(m.league, '')) LIKE '%caf%' THEN 17
                ELSE 99
            END ASC,
            m.kickoff_at ASC
        LIMIT $1 OFFSET $2
        """,
        limit,
        offset,
        popular_first,
    )


async def count_upcoming(conn: asyncpg.Connection) -> int:
    return await conn.fetchval(
        """
        SELECT count(*) FROM matches AS m
        WHERE m.status = 'UPCOMING' AND m.kickoff_at > now()
          AND EXISTS (
              SELECT 1 FROM markets AS mk
              WHERE mk.match_id = m.id AND mk.is_open = true
          )
        """
    )


async def set_status(
    conn: asyncpg.Connection,
    match_id: int,
    status: str,
    home_goals: int | None = None,
    away_goals: int | None = None,
) -> None:
    await conn.execute(
        """
        UPDATE matches
        SET status = $2, home_goals = $3, away_goals = $4, updated_at = now()
        WHERE id = $1
        """,
        match_id,
        status,
        home_goals,
        away_goals,
    )


async def update_score(
    conn: asyncpg.Connection, match_id: int, home_goals: int, away_goals: int
) -> None:
    await conn.execute(
        """
        UPDATE matches
        SET home_goals = $2, away_goals = $3, updated_at = now()
        WHERE id = $1
        """,
        match_id,
        home_goals,
        away_goals,
    )


async def list_live_or_stale(conn: asyncpg.Connection) -> list[asyncpg.Record]:
    """Fixtures to poll: LIVE, or UPCOMING past expected 105-minute window."""
    return await conn.fetch(
        """
        SELECT * FROM matches
        WHERE status = 'LIVE'
           OR (status = 'UPCOMING'
               AND kickoff_at <= now() - INTERVAL '105 minutes')
        ORDER BY kickoff_at ASC
        """
    )


async def list_finished_needing_settlement(
    conn: asyncpg.Connection,
) -> list[asyncpg.Record]:
    """FINISHED/VOID fixtures that still have non-settled PENDING bets."""
    return await conn.fetch(
        """
        SELECT DISTINCT m.id
        FROM matches m
        JOIN bets b ON b.match_id = m.id
        WHERE m.status IN ('FINISHED', 'VOID') AND b.status = 'PENDING'
        ORDER BY m.id
        """
    )


async def list_leagues(conn: asyncpg.Connection) -> list[asyncpg.Record]:
    """Distinct leagues with upcoming fixtures, each with its match count."""
    return await conn.fetch(
        """
        SELECT COALESCE(league, 'Football') AS league, count(*) AS match_count
        FROM matches
        WHERE status = 'UPCOMING' AND kickoff_at > now()
        GROUP BY COALESCE(league, 'Football')
        ORDER BY league ASC
        """
    )


async def count_in_league(conn: asyncpg.Connection, league: str) -> int:
    return await conn.fetchval(
        """
        SELECT count(*) FROM matches
        WHERE status = 'UPCOMING' AND kickoff_at > now()
          AND COALESCE(league, 'Football') = $1
        """,
        league,
    )


async def list_upcoming_in_league(
    conn: asyncpg.Connection, league: str, limit: int = 6, offset: int = 0
) -> list[asyncpg.Record]:
    return await conn.fetch(
        """
        SELECT * FROM matches
        WHERE status = 'UPCOMING' AND kickoff_at > now()
          AND COALESCE(league, 'Football') = $1
        ORDER BY kickoff_at ASC
        LIMIT $2 OFFSET $3
        """,
        league,
        limit,
        offset,
    )
