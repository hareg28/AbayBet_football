"""Fixed-point money helpers.

Every monetary value in this system is a ``decimal.Decimal`` and is persisted
as ``NUMERIC(14, 2)``. Floats are never used for money: binary rounding drift
would silently corrupt player balances and the ledger.
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

TWO_PLACES = Decimal("0.01")
THREE_PLACES = Decimal("0.001")


def to_money(value: object) -> Decimal:
    """Coerce ``value`` to a 2-dp ``Decimal`` (banker-friendly half-up)."""
    if isinstance(value, Decimal):
        dec = value
    else:
        try:
            dec = Decimal(str(value))
        except (InvalidOperation, TypeError) as exc:  # pragma: no cover - defensive
            raise ValueError(f"not a valid money value: {value!r}") from exc
    return dec.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def to_odds(value: object) -> Decimal:
    """Coerce ``value`` to a 3-dp ``Decimal`` for decimal odds."""
    dec = value if isinstance(value, Decimal) else Decimal(str(value))
    return dec.quantize(THREE_PLACES, rounding=ROUND_HALF_UP)


def payout(stake: Decimal, odds: Decimal) -> Decimal:
    """``stake * odds`` rounded to 2 dp, matching the SQL ``ROUND(..., 2)``."""
    return to_money(stake * odds)


def fmt(value: Decimal) -> str:
    """Human-facing amount with thousands separators and 2 dp."""
    return f"{value:,.2f}"
