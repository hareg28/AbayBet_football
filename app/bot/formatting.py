"""Shared formatting helpers for bot messages."""
from __future__ import annotations

from datetime import datetime, timezone

import asyncpg

from app.config import settings


def kickoff_str(dt: datetime) -> str:
    """Render a kickoff time in UTC (house standard)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%a %d %b, %H:%M UTC")


def match_title(row: asyncpg.Record) -> str:
    return f"{row['home_team']} vs {row['away_team']}"


def pager_footer(page: int, total_pages: int) -> str:
    return f"Page {page + 1}/{max(total_pages, 1)}"


def currency_suffix() -> str:
    return settings.currency_symbol
