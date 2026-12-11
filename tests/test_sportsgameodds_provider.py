"""Unit tests for the SportsGameOdds feed mapping (no network required)."""
from __future__ import annotations

import unittest
from datetime import datetime, timezone
from decimal import Decimal

from app.sports.provider import FixtureDTO
from app.sports.sportsgameodds import (
    SportsGameOddsProvider,
    american_to_decimal,
    map_event_odds,
)


def _event(**overrides: object) -> dict:
    event = {
        "eventID": "abc123",
        "sportID": "SOCCER",
        "leagueID": "EPL",
        "teams": {
            "home": {"teamID": "ARSENAL_EPL", "names": {"long": "Arsenal FC"}},
            "away": {"teamID": "CHELSEA_EPL", "names": {"long": "Chelsea"}},
        },
        "status": {"startsAt": "2099-01-01T15:00:00.000Z", "started": False, "ended": False},
        "scores": {},
        "odds": {},
    }
    event.update(overrides)
    return event


def _odd(odd_id: str, bet: str, side: str, **fields: object) -> dict:
    payload = {"oddID": odd_id, "periodID": "game", "betTypeID": bet, "sideID": side}
    payload.update(fields)
    return payload


class AmericanToDecimalTests(unittest.TestCase):
    def test_negative(self) -> None:
        self.assertEqual(american_to_decimal("-110"), Decimal("1.909"))

    def test_positive(self) -> None:
        self.assertEqual(american_to_decimal("+150"), Decimal("2.500"))

    def test_even(self) -> None:
        self.assertEqual(american_to_decimal("+100"), Decimal("2.000"))

    def test_invalid(self) -> None:
        self.assertIsNone(american_to_decimal("n/a"))
        self.assertIsNone(american_to_decimal(0))
        self.assertIsNone(american_to_decimal(None))


class MapEventOddsTests(unittest.TestCase):
    def test_maps_full_time_markets(self) -> None:
        event = _event(
            odds={
                "points-home-game-ml3way-home": _odd(
                    "h", "ml3way", "home", bookOdds="-140"
                ),
                "points-all-game-ml3way-draw": _odd(
                    "d", "ml3way", "draw", bookOdds="+250"
                ),
                "points-away-game-ml3way-away": _odd(
                    "a", "ml3way", "away", bookOdds="+320"
                ),
                "points-all-game-ou-over": _odd(
                    "o", "ou", "over", statEntityID="all",
                    bookOverUnder="2.5", bookOdds="-105",
                ),
                "points-all-game-ou-under": _odd(
                    "u", "ou", "under", statEntityID="all",
                    bookOverUnder="2.5", bookOdds="-115",
                ),
                "points-all-game-yn-yes": _odd(
                    "by", "yn", "yes", statEntityID="all",
                    marketName="Both Teams To Score", bookOdds="-120",
                ),
                "points-all-game-yn-no": _odd(
                    "bn", "yn", "no", statEntityID="all",
                    marketName="Both Teams To Score", bookOdds="+100",
                ),
                # Ignored: a first-half market.
                "points-home-1h-ml3way-home": _odd(
                    "1h", "ml3way", "home", periodID="1h", bookOdds="-101"
                ),
            }
        )
        quotes = map_event_odds(event)
        by_key = {(q.market_type, q.selection_key): q for q in quotes}
        self.assertEqual(
            set(by_key),
            {
                ("1X2", "HOME"),
                ("1X2", "DRAW"),
                ("1X2", "AWAY"),
                ("OVER_UNDER", "OVER_2.5"),
                ("OVER_UNDER", "UNDER_2.5"),
                ("BTTS", "YES"),
                ("BTTS", "NO"),
            },
        )
        self.assertEqual(by_key[("OVER_UNDER", "OVER_2.5")].line_value, Decimal("2.5"))
        self.assertEqual(by_key[("1X2", "HOME")].odds, american_to_decimal("-140"))

    def test_prefers_book_odds_then_fair_then_median(self) -> None:
        event = _event(
            odds={
                "a": _odd("a", "ml3way", "home", bookOdds="-200", fairOdds="-150"),
                "b": _odd(
                    "b", "ml3way", "away",
                    byBookmaker={"fanduel": {"odds": "-130", "available": True}},
                ),
            }
        )
        by_key = {q.selection_key: q for q in map_event_odds(event)}
        self.assertEqual(by_key["HOME"].odds, american_to_decimal("-200"))
        self.assertEqual(by_key["AWAY"].odds, american_to_decimal("-130"))


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_odds_for_looks_up_by_event_id(self) -> None:
        provider = SportsGameOddsProvider(key="test", base_url="https://example.test")
        self.addAsyncCleanup(provider.aclose)
        captured: dict = {}

        async def fake_get(path: str, params: dict | None = None) -> list[dict]:
            captured["params"] = params
            return [_event(odds={"h": _odd("h", "ml3way", "home", bookOdds="-140")})]

        provider._get = fake_get  # type: ignore[method-assign]
        fixture = FixtureDTO(
            "abc123", "EPL", "Arsenal", "Chelsea",
            datetime(2099, 1, 1, 15, tzinfo=timezone.utc),
        )
        quotes = await provider.odds_for(fixture)
        self.assertEqual(captured["params"]["eventIDs"], "abc123")
        self.assertEqual(
            [(q.market_type, q.selection_key) for q in quotes], [("1X2", "HOME")]
        )

    async def test_odds_for_matches_event_by_team_names(self) -> None:
        provider = SportsGameOddsProvider(
            key="test", base_url="https://example.test", match_by_name=True
        )
        self.addAsyncCleanup(provider.aclose)

        async def fake_get(path: str, params: dict | None = None) -> list[dict]:
            return [
                _event(
                    eventID="other",
                    teams={
                        "home": {"names": {"long": "Liverpool"}},
                        "away": {"names": {"long": "Everton"}},
                    },
                ),
                _event(odds={"h": _odd("h", "ml3way", "home", bookOdds="-140")}),
            ]

        provider._get = fake_get  # type: ignore[method-assign]
        fixture = FixtureDTO(
            "api-99", "England - Premier League", "Arsenal", "Chelsea",
            datetime(2099, 1, 1, 15, tzinfo=timezone.utc),
        )
        quotes = await provider.odds_for(fixture)
        self.assertEqual(quotes[0].odds, american_to_decimal("-140"))

    async def test_upcoming_fixtures_maps_events(self) -> None:
        provider = SportsGameOddsProvider(key="test", base_url="https://example.test")
        self.addAsyncCleanup(provider.aclose)

        async def fake_get(path: str, params: dict | None = None) -> list[dict]:
            return [_event(), _event(eventID="bad", teams={"home": {}, "away": {}})]

        provider._get = fake_get  # type: ignore[method-assign]
        fixtures = await provider.upcoming_fixtures(within_hours=24 * 365 * 200)
        self.assertEqual(len(fixtures), 1)
        self.assertEqual(fixtures[0].external_fixture_id, "abc123")
        self.assertEqual(fixtures[0].home_team, "Arsenal FC")
        self.assertEqual(fixtures[0].league, "EPL")

    async def test_live_statuses_maps_states_and_scores(self) -> None:
        provider = SportsGameOddsProvider(key="test", base_url="https://example.test")
        self.addAsyncCleanup(provider.aclose)

        async def fake_get(path: str, params: dict | None = None) -> list[dict]:
            return [
                _event(
                    eventID="a",
                    status={"started": True, "ended": True},
                    scores={"home": 2, "away": 1},
                ),
                _event(eventID="b", status={"started": True}),
                _event(eventID="c", status={"cancelled": True}),
            ]

        provider._get = fake_get  # type: ignore[method-assign]
        statuses = await provider.live_statuses(["a", "b", "c"])
        self.assertEqual([s.status for s in statuses], ["FINISHED", "LIVE", "VOID"])
        self.assertEqual((statuses[0].home_goals, statuses[0].away_goals), (2, 1))


if __name__ == "__main__":
    unittest.main()
