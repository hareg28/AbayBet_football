"""Unit tests for settlement grading rules (no database required).

These exercise the house rules from the blueprint: 1X2, Over/Under with
push/void on whole lines, Correct Score incl. OTHER, and whole-match voids.
"""
from __future__ import annotations

import unittest
from decimal import Decimal

from app.services.settlement import LOST, VOID, WON, grade_bet


def bet(selection_key: str, market_type: str, line_value=None, *, stake="100", payout="200"):
    return {
        "selection_key": selection_key,
        "market_type": market_type,
        "line_value": Decimal(line_value) if line_value is not None else None,
        "stake": Decimal(stake),
        "potential_payout": Decimal(payout),
    }


def match(home, away, status="FINISHED"):
    return {"status": status, "home_goals": home, "away_goals": away}


class OneXTwoTests(unittest.TestCase):
    def test_home_wins(self) -> None:
        self.assertEqual(grade_bet(bet("HOME", "1X2"), match(2, 1)), (WON, Decimal("200")))

    def test_home_loses(self) -> None:
        self.assertEqual(grade_bet(bet("HOME", "1X2"), match(1, 1)), (LOST, Decimal("0")))

    def test_draw(self) -> None:
        self.assertEqual(grade_bet(bet("DRAW", "1X2"), match(1, 1)), (WON, Decimal("200")))

    def test_away(self) -> None:
        self.assertEqual(grade_bet(bet("AWAY", "1X2"), match(0, 3)), (WON, Decimal("200")))


class OverUnderTests(unittest.TestCase):
    def test_over_25_wins(self) -> None:
        self.assertEqual(
            grade_bet(bet("OVER_2.5", "OVER_UNDER", "2.5"), match(2, 1)),
            (WON, Decimal("200")),
        )

    def test_over_25_loses(self) -> None:
        self.assertEqual(
            grade_bet(bet("OVER_2.5", "OVER_UNDER", "2.5"), match(1, 1)),
            (LOST, Decimal("0")),
        )

    def test_under_25_wins(self) -> None:
        self.assertEqual(
            grade_bet(bet("UNDER_2.5", "OVER_UNDER", "2.5"), match(1, 0)),
            (WON, Decimal("200")),
        )

    def test_whole_line_push_voids_and_refunds(self) -> None:
        # Line 3.0 with exactly 3 goals -> PUSH -> void, stake refunded.
        self.assertEqual(
            grade_bet(bet("OVER_3.0", "OVER_UNDER", "3.0"), match(2, 1)),
            (VOID, Decimal("100")),
        )


class CorrectScoreTests(unittest.TestCase):
    def test_exact_score_wins(self) -> None:
        self.assertEqual(
            grade_bet(bet("2-1", "CORRECT_SCORE"), match(2, 1)), (WON, Decimal("200"))
        )

    def test_exact_score_loses(self) -> None:
        self.assertEqual(
            grade_bet(bet("2-1", "CORRECT_SCORE"), match(1, 1)), (LOST, Decimal("0"))
        )

    def test_other_wins_on_unlisted(self) -> None:
        # 6-5 is not in the standard ledger -> OTHER wins.
        self.assertEqual(
            grade_bet(bet("OTHER", "CORRECT_SCORE"), match(6, 5)), (WON, Decimal("200"))
        )

    def test_other_loses_on_listed(self) -> None:
        self.assertEqual(
            grade_bet(bet("OTHER", "CORRECT_SCORE"), match(1, 0)), (LOST, Decimal("0"))
        )


class DoubleChanceTests(unittest.TestCase):
    def test_1x_wins_on_home_or_draw(self) -> None:
        self.assertEqual(grade_bet(bet("1X", "DOUBLE_CHANCE"), match(2, 1)), (WON, Decimal("200")))
        self.assertEqual(grade_bet(bet("1X", "DOUBLE_CHANCE"), match(1, 1)), (WON, Decimal("200")))

    def test_1x_loses_on_away_win(self) -> None:
        self.assertEqual(grade_bet(bet("1X", "DOUBLE_CHANCE"), match(0, 1)), (LOST, Decimal("0")))

    def test_12_loses_on_draw(self) -> None:
        self.assertEqual(grade_bet(bet("12", "DOUBLE_CHANCE"), match(1, 1)), (LOST, Decimal("0")))

    def test_12_wins_when_no_draw(self) -> None:
        self.assertEqual(grade_bet(bet("12", "DOUBLE_CHANCE"), match(0, 2)), (WON, Decimal("200")))

    def test_x2_wins_on_away_or_draw(self) -> None:
        self.assertEqual(grade_bet(bet("X2", "DOUBLE_CHANCE"), match(0, 1)), (WON, Decimal("200")))
        self.assertEqual(grade_bet(bet("X2", "DOUBLE_CHANCE"), match(1, 1)), (WON, Decimal("200")))

    def test_x2_loses_on_home_win(self) -> None:
        self.assertEqual(grade_bet(bet("X2", "DOUBLE_CHANCE"), match(3, 0)), (LOST, Decimal("0")))


class BothTeamsToScoreTests(unittest.TestCase):
    def test_yes_wins_when_both_score(self) -> None:
        self.assertEqual(grade_bet(bet("YES", "BTTS"), match(2, 1)), (WON, Decimal("200")))

    def test_yes_loses_on_clean_sheet(self) -> None:
        self.assertEqual(grade_bet(bet("YES", "BTTS"), match(1, 0)), (LOST, Decimal("0")))

    def test_no_wins_on_clean_sheet(self) -> None:
        self.assertEqual(grade_bet(bet("NO", "BTTS"), match(1, 0)), (WON, Decimal("200")))

    def test_no_loses_when_both_score(self) -> None:
        self.assertEqual(grade_bet(bet("NO", "BTTS"), match(3, 3)), (LOST, Decimal("0")))

    def test_goalless_draw_is_no(self) -> None:
        self.assertEqual(grade_bet(bet("NO", "BTTS"), match(0, 0)), (WON, Decimal("200")))


class VoidMatchTests(unittest.TestCase):
    def test_void_match_refunds_any_selection(self) -> None:
        self.assertEqual(
            grade_bet(bet("HOME", "1X2"), match(None, None, status="VOID")),
            (VOID, Decimal("100")),
        )

    def test_missing_score_refunds(self) -> None:
        self.assertEqual(
            grade_bet(bet("HOME", "1X2"), match(None, None)), (VOID, Decimal("100"))
        )


if __name__ == "__main__":
    unittest.main()
