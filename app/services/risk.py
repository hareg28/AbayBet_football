"""Risk controls: stake/payout caps and odds-drift protection."""
from __future__ import annotations

from decimal import Decimal

from app.config import settings
from app.utils.money import payout as calc_payout
from app.utils.money import to_money


class RiskRejection(Exception):
    """Raised when a stake/odds combination violates house risk limits."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def validate_stake(stake: Decimal) -> None:
    if stake < settings.min_stake:
        raise RiskRejection(
            "STAKE_BELOW_MIN",
            f"Minimum stake is {to_money(settings.min_stake)} {settings.currency_symbol}.",
        )
    if stake > settings.max_stake:
        raise RiskRejection(
            "STAKE_ABOVE_MAX",
            f"Maximum stake is {to_money(settings.max_stake)} {settings.currency_symbol}.",
        )


def validate_payout_cap(stake: Decimal, odds: Decimal) -> Decimal:
    """Return the potential payout, rejecting bets that breach the house cap."""
    potential = calc_payout(stake, odds)
    if potential > settings.max_payout_per_bet:
        raise RiskRejection(
            "PAYOUT_CAP_EXCEEDED",
            "This selection would exceed the maximum payout per bet "
            f"({to_money(settings.max_payout_per_bet)} {settings.currency_symbol}). "
            "Please reduce your stake.",
        )
    return potential


def check_odds_drift(
    displayed_odds: Decimal | None, current_odds: Decimal, tolerance: Decimal = Decimal("0.001")
) -> None:
    """Reject a confirmation if the odds dropped since the slip was rendered.

    Improved odds (current > displayed) are auto-accepted.
    """
    if displayed_odds is None:
        return
    if current_odds < displayed_odds - tolerance:
        raise RiskRejection(
            "ODDS_CHANGED",
            f"Odds moved from {displayed_odds} to {current_odds}. "
            "Please review and confirm again.",
        )
