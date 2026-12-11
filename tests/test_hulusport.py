"""Unit tests for AbayBet domain engines."""
from __future__ import annotations

import os
import sys
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".deps"))
sys.path.insert(0, str(ROOT))

os.environ.setdefault("BOT_TOKEN", "0:test")
os.environ.setdefault("DATABASE_URL", "postgresql://betting:betting@localhost:5432/betting")
os.environ.setdefault("ADMIN_IDS", "[]")

from app.services.abaybet import (  # noqa: E402
    accumulator_bonus_pct,
    apply_accumulator_bonus,
    calculate_cashout_offer,
    generate_aviator_crash_point,
    generate_virtual_fixtures,
    simulate_virtual_match,
)


class AbayBetTests(unittest.TestCase):
    def test_accumulator_bonus_tiers(self) -> None:
        self.assertEqual(accumulator_bonus_pct(2), Decimal("0"))
        self.assertEqual(accumulator_bonus_pct(3), Decimal("5"))
        self.assertEqual(accumulator_bonus_pct(5), Decimal("10"))
        self.assertEqual(accumulator_bonus_pct(7), Decimal("20"))
        self.assertEqual(accumulator_bonus_pct(10), Decimal("35"))
        self.assertEqual(accumulator_bonus_pct(15), Decimal("60"))

    def test_apply_accumulator_bonus(self) -> None:
        base, pct, total = apply_accumulator_bonus(
            Decimal("100.00"), Decimal("5.00"), 5
        )
        self.assertEqual(base, Decimal("500.00"))
        self.assertEqual(pct, Decimal("10"))
        # Profit = 400.00, 10% bonus = 40.00 -> total 540.00
        self.assertEqual(total, Decimal("540.00"))

    def test_cashout_offer(self) -> None:
        # Lost leg -> None
        self.assertIsNone(
            calculate_cashout_offer(
                stake=Decimal("100.00"),
                potential_payout=Decimal("500.00"),
                leg_statuses=["WON", "LOST", "PENDING"],
            )
        )
        # Pre-match pending -> 90%
        self.assertEqual(
            calculate_cashout_offer(
                stake=Decimal("100.00"),
                potential_payout=Decimal("500.00"),
                leg_statuses=["PENDING"],
                match_statuses=["UPCOMING"],
            ),
            Decimal("90.00"),
        )
        # Partial win in accumulator -> > stake
        offer = calculate_cashout_offer(
            stake=Decimal("100.00"),
            potential_payout=Decimal("600.00"),
            leg_statuses=["WON", "WON", "PENDING"],
            match_statuses=["FINISHED", "FINISHED", "UPCOMING"],
        )
        self.assertIsNotNone(offer)
        self.assertGreater(offer, Decimal("100.00"))

    def test_aviator_and_virtuals(self) -> None:
        crash = generate_aviator_crash_point()
        self.assertGreaterEqual(crash, Decimal("1.00"))
        self.assertLessEqual(crash, Decimal("100.00"))
        fixtures = generate_virtual_fixtures(4)
        self.assertEqual(len(fixtures), 4)
        hg, ag = simulate_virtual_match(2.0, 3.2, 3.5)
        self.assertGreaterEqual(hg, 0)
        self.assertGreaterEqual(ag, 0)


if __name__ == "__main__":
    unittest.main()
