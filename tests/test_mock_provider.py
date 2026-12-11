"""Unit tests for the deterministic offline sports feed (no database required).

The mock provider underpins local development and the bet -> settle lifecycle,
so we assert that it always emits every market the UI and settlement engine
expect (1X2, Double Chance, Both Teams To Score, Asian Handicap, Odd/Even,
Over/Under, Correct Score).
"""
from __future__ import annotations

import unittest

from app.sports.mock_provider import MockProvider


class MockProviderTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.provider = MockProvider()
        self.fixtures = await self.provider.upcoming_fixtures(within_hours=72)
        self.assertTrue(self.fixtures, "fixture list should not be empty")

    async def test_fixtures_have_unique_ids(self) -> None:
        ids = [f.external_fixture_id for f in self.fixtures]
        self.assertEqual(len(ids), len(set(ids)))

    async def test_emits_all_market_types(self) -> None:
        quotes = await self.provider.odds_for(self.fixtures[0])
        types = {q.market_type for q in quotes}
        self.assertEqual(
            types,
            {
                "1X2", "DOUBLE_CHANCE", "BTTS", "OVER_UNDER",
                "CORRECT_SCORE", "HANDICAP", "ODD_EVEN",
            },
        )

    async def test_double_chance_selections(self) -> None:
        quotes = await self.provider.odds_for(self.fixtures[0])
        keys = {q.selection_key for q in quotes if q.market_type == "DOUBLE_CHANCE"}
        self.assertEqual(keys, {"1X", "12", "X2"})

    async def test_btts_selections(self) -> None:
        quotes = await self.provider.odds_for(self.fixtures[0])
        keys = {q.selection_key for q in quotes if q.market_type == "BTTS"}
        self.assertEqual(keys, {"YES", "NO"})

    async def test_odds_are_deterministic(self) -> None:
        first = await self.provider.odds_for(self.fixtures[0])
        second = await self.provider.odds_for(self.fixtures[0])
        self.assertEqual(
            [(q.market_type, q.selection_key, q.odds) for q in first],
            [(q.market_type, q.selection_key, q.odds) for q in second],
        )


if __name__ == "__main__":
    unittest.main()
