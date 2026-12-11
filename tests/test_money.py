"""Unit tests for fixed-point money helpers."""
from __future__ import annotations

import unittest
from decimal import Decimal

from app.utils.money import fmt, payout, to_money, to_odds


class MoneyTests(unittest.TestCase):
    def test_to_money_quantizes_half_up(self) -> None:
        self.assertEqual(to_money("1.005"), Decimal("1.01"))
        self.assertEqual(to_money(2.5), Decimal("2.50"))
        self.assertEqual(to_money(Decimal("10")), Decimal("10.00"))

    def test_to_money_rejects_garbage(self) -> None:
        with self.assertRaises(ValueError):
            to_money("not-a-number")

    def test_to_odds_three_places(self) -> None:
        self.assertEqual(to_odds("1.8555"), Decimal("1.856"))

    def test_payout_matches_sql_round(self) -> None:
        # ROUND(stake * odds, 2)
        self.assertEqual(payout(Decimal("100"), Decimal("1.85")), Decimal("185.00"))
        self.assertEqual(payout(Decimal("10"), Decimal("3.333")), Decimal("33.33"))

    def test_no_float_drift(self) -> None:
        # 0.1 + 0.2 in float is 0.30000000000000004; Decimal is exact.
        self.assertEqual(to_money(Decimal("0.1") + Decimal("0.2")), Decimal("0.30"))

    def test_fmt(self) -> None:
        self.assertEqual(fmt(Decimal("1234.5")), "1,234.50")


if __name__ == "__main__":
    unittest.main()
