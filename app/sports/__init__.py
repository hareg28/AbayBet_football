"""Sports feed factory."""
from __future__ import annotations

from app.config import settings
from app.sports.api_football import ApiFootballProvider
from app.sports.football_data import FootballDataProvider
from app.sports.mock_provider import MockProvider
from app.sports.provider import (
    FixtureDTO,
    LiveStatusDTO,
    MarketQuote,
    SportsProvider,
)
from app.sports.sportsgameodds import SportsGameOddsProvider

__all__ = [
    "FixtureDTO",
    "LiveStatusDTO",
    "MarketQuote",
    "SportsProvider",
    "get_odds_provider",
    "get_provider",
]

_provider: SportsProvider | None = None
_odds_provider: SportsProvider | None = None


def get_provider() -> SportsProvider:
    """Return the singleton feed configured by ``SPORTS_PROVIDER``."""
    global _provider
    if _provider is None:
        if settings.sports_provider == "api_football":
            _provider = ApiFootballProvider()
        elif settings.sports_provider == "football_data":
            _provider = FootballDataProvider()
        elif settings.sports_provider == "sportsgameodds":
            _provider = SportsGameOddsProvider()
        else:
            _provider = MockProvider()
    return _provider


def get_odds_provider() -> SportsProvider:
    """Return the feed that supplies odds.

    Odds come from SportsGameOdds while ``ODDS_API_KEY`` is set, even if the
    fixtures come from another provider (the events are then matched by team
    name and kickoff window). Otherwise the main provider is used.
    """
    global _odds_provider
    if _odds_provider is None:
        if settings.sports_provider == "sportsgameodds" or not settings.odds_api_key:
            _odds_provider = get_provider()
        else:
            _odds_provider = SportsGameOddsProvider(match_by_name=True)
    return _odds_provider
