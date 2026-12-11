"""Provider-agnostic data transfer objects and interface.

Both the mock feed and the real REST feed speak in terms of these DTOs, so the
ingestion workers never depend on a specific vendor's JSON shape.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol


@dataclass(slots=True)
class FixtureDTO:
    external_fixture_id: str
    league: str
    home_team: str
    away_team: str
    kickoff_at: datetime  # timezone-aware, UTC


@dataclass(slots=True)
class MarketQuote:
    """A single purchasable outcome with its current decimal price."""

    market_type: str  # '1X2' | 'OVER_UNDER' | 'CORRECT_SCORE'
    selection_key: str  # HOME / DRAW / AWAY / OVER_2.5 / 2-1 / OTHER
    odds: Decimal
    line_value: Decimal | None = None


@dataclass(slots=True)
class LiveStatusDTO:
    external_fixture_id: str
    status: str  # 'UPCOMING' | 'LIVE' | 'FINISHED' | 'VOID'
    home_goals: int | None
    away_goals: int | None


class SportsProvider(Protocol):
    """Interface implemented by every concrete feed."""

    async def upcoming_fixtures(self, within_hours: int = 72) -> list[FixtureDTO]:
        ...

    async def odds_for(self, fixture: FixtureDTO) -> list[MarketQuote]:
        ...

    async def live_statuses(
        self, external_fixture_ids: list[str]
    ) -> list[LiveStatusDTO]:
        ...
