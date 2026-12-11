"""Automated settlement engine.

Standard sportsbook convention: 1X2, Over/Under, Both Teams To Score, Double
Chance and Correct Score settle on 90 minutes + injury time (the provider's
full-time score), excluding extra time and penalty shootouts unless explicitly
labelled otherwise.

Grading is idempotent on two levels:
  1. Only ``PENDING`` bets/legs are selected, with ``FOR UPDATE SKIP LOCKED`` so
     two workers can never grade the same ticket at once.
  2. Payouts/refunds carry a unique ledger ``idempotency_key``
     (``win:<bet_id>`` / ``refund:<bet_id>``).

Accumulators are graded leg-by-leg as each fixture finishes. A ticket only
settles once *every* leg is resolved: any losing leg loses the whole ticket; if
there are no losing legs but some voided ones, the ticket is recalculated at the
reduced odds of the surviving legs (a full void refunds the stake).
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

import asyncpg

from app.db.repositories import bets as bets_repo
from app.db.repositories import ledger as ledger_repo
from app.db.repositories import matches as matches_repo
from app.db.repositories import users as users_repo
from app.utils.logging import get_logger
from app.utils.money import to_money, to_odds

log = get_logger(__name__)

# Correct Score outcomes we actually offer. "OTHER" wins on anything unlisted.
STANDARD_CORRECT_SCORES = {f"{h}-{a}" for h in range(5) for a in range(5)}

WON, LOST, VOID, PENDING = "WON", "LOST", "VOID", "PENDING"


@dataclass(slots=True)
class SettlementOutcome:
    bet_id: int
    user_id: int
    telegram_id: int | None
    status: str
    credit: Decimal  # 0 for a losing ticket
    stake: Decimal
    locked_odds: Decimal
    match_label: str


def grade_selection(
    market_type: str,
    selection: str,
    line: Decimal | None,
    match: asyncpg.Record,
) -> str:
    """Grade a single selection to ``WON`` / ``LOST`` / ``VOID``."""
    # Whole-fixture void (postponed / abandoned), or no score yet.
    if match["status"] == "VOID" or match["home_goals"] is None or match["away_goals"] is None:
        return VOID

    home = int(match["home_goals"])
    away = int(match["away_goals"])

    if market_type == "1X2":
        if selection == "HOME":
            won = home > away
        elif selection == "DRAW":
            won = home == away
        elif selection == "AWAY":
            won = away > home
        else:
            return VOID
        return WON if won else LOST

    if market_type == "DOUBLE_CHANCE":
        if selection == "1X":
            won = home >= away
        elif selection == "12":
            won = home != away
        elif selection == "X2":
            won = away >= home
        else:
            return VOID
        return WON if won else LOST

    if market_type == "BTTS":
        both_scored = home > 0 and away > 0
        if selection == "YES":
            won = both_scored
        elif selection == "NO":
            won = not both_scored
        else:
            return VOID
        return WON if won else LOST

    if market_type == "OVER_UNDER":
        if line is None:
            return VOID
        total = home + away
        line = Decimal(line)
        is_over = selection.upper().startswith("OVER")
        if total == line:
            # Whole-number line landing exactly: PUSH -> void/refund.
            return VOID
        won = (total > line) if is_over else (total < line)
        return WON if won else LOST

    if market_type == "CORRECT_SCORE":
        actual = f"{home}-{away}"
        if selection == "OTHER":
            won = actual not in STANDARD_CORRECT_SCORES
        else:
            won = selection == actual
        return WON if won else LOST

    if market_type == "HANDICAP":
        if line is None:
            return VOID
        line_val = Decimal(line)
        if selection.upper().startswith("HOME"):
            diff = Decimal(home) + line_val - Decimal(away)
        elif selection.upper().startswith("AWAY"):
            diff = Decimal(away) + line_val - Decimal(home)
        else:
            return VOID
        if diff == 0:
            return VOID
        return WON if diff > 0 else LOST

    if market_type == "ODD_EVEN":
        total = home + away
        if selection == "ODD":
            return WON if total % 2 == 1 else LOST
        if selection == "EVEN":
            return WON if total % 2 == 0 else LOST
        return VOID

    # Unknown market type: be conservative and refund.
    return VOID


def grade_bet(bet: asyncpg.Record, match: asyncpg.Record) -> tuple[str, Decimal]:
    """Return ``(status, credit)`` for a single-leg ticket.

    ``credit`` is the amount added back to the balance (0 / stake refund /
    winning payout).
    """
    status = grade_selection(
        bet["market_type"], bet["selection_key"], bet["line_value"], match
    )
    if status == WON:
        return WON, bet["potential_payout"]
    if status == VOID:
        return VOID, bet["stake"]
    return LOST, Decimal("0")


async def settle_match(
    pool: asyncpg.Pool, match_id: int
) -> list[SettlementOutcome]:
    """Grade and pay every pending ticket/ticket-leg for a FINISHED / VOID
    fixture."""
    outcomes: list[SettlementOutcome] = []

    async with pool.acquire() as conn:
        async with conn.transaction():
            match = await matches_repo.get(conn, match_id)
            if match is None or match["status"] not in ("FINISHED", "VOID"):
                return outcomes

            match_label = (
                f"{match['home_team']} {match['home_goals']}-{match['away_goals']} "
                f"{match['away_team']}"
            )

            outcomes += await _settle_singles(conn, match_id, match_label)
            outcomes += await _settle_legs(conn, match_id, match)

    if outcomes:
        log.info("settled match=%s tickets=%d", match_id, len(outcomes))
    return outcomes


async def _settle_singles(
    conn: asyncpg.Connection, match_id: int, match_label: str
) -> list[SettlementOutcome]:
    outcomes: list[SettlementOutcome] = []
    match = await matches_repo.get(conn, match_id)
    pending = await bets_repo.lock_pending_for_match(conn, match_id)
    for bet in pending:
        status, credit = grade_bet(bet, match)
        await bets_repo.set_status(conn, bet["id"], status)

        if credit > 0:
            user = await users_repo.lock_balance(conn, bet["user_id"])
            if user is not None:
                if status == WON:
                    key, entry_type = f"win:{bet['id']}", "BET_WIN"
                else:
                    key, entry_type = f"refund:{bet['id']}", "BET_VOID_REFUND"
                # Insert the ledger row first: if the idempotency key already
                # exists, skip the balance mutation entirely.
                entry_id = await ledger_repo.add_entry(
                    conn,
                    user_id=bet["user_id"],
                    bet_id=bet["id"],
                    entry_type=entry_type,
                    amount=credit,
                    balance_after=user["balance"] + credit,
                    idempotency_key=key,
                )
                if entry_id is not None:
                    await users_repo.adjust_balance(conn, bet["user_id"], credit)

        telegram_id = await conn.fetchval(
            "SELECT telegram_id FROM users WHERE id = $1", bet["user_id"]
        )
        outcomes.append(
            SettlementOutcome(
                bet_id=bet["id"],
                user_id=bet["user_id"],
                telegram_id=telegram_id,
                status=status,
                credit=Decimal(credit),
                stake=bet["stake"],
                locked_odds=bet["locked_odds"],
                match_label=match_label,
            )
        )
    return outcomes


async def _settle_legs(
    conn: asyncpg.Connection, match_id: int, match: asyncpg.Record
) -> list[SettlementOutcome]:
    """Grade accumulator legs on this fixture, then finalise any ticket whose
    legs have all now been resolved."""
    outcomes: list[SettlementOutcome] = []
    legs = await bets_repo.lock_pending_legs_for_match(conn, match_id)
    if not legs:
        return outcomes

    touched: list[int] = []
    for leg in legs:
        leg_status = grade_selection(
            leg["market_type"], leg["selection_key"], leg["line_value"], match
        )
        await bets_repo.set_leg_status(conn, leg["id"], leg_status)
        if leg["bet_id"] not in touched:
            touched.append(leg["bet_id"])

    for bet_id in touched:
        outcome = await _finalize_accumulator(conn, bet_id)
        if outcome is not None:
            outcomes.append(outcome)
    return outcomes


async def _finalize_accumulator(
    conn: asyncpg.Connection, bet_id: int
) -> SettlementOutcome | None:
    """Settle an accumulator once all legs are resolved, or return ``None`` if
    it still has pending legs (or was already settled)."""
    ticket = await bets_repo.lock_ticket(conn, bet_id)
    if ticket is None or ticket["bet_type"] != "ACCUMULATOR":
        return None
    if ticket["status"] != PENDING:
        return None

    legs = await bets_repo.get_legs_for_bet(conn, bet_id)
    if not legs or any(leg["leg_status"] == PENDING for leg in legs):
        return None

    statuses = [leg["leg_status"] for leg in legs]
    won_legs = [leg for leg in legs if leg["leg_status"] == WON]

    if LOST in statuses:
        status, credit = LOST, Decimal("0")
    elif len(won_legs) == len(legs):
        status, credit = WON, Decimal(ticket["potential_payout"])
    elif not won_legs:
        # Every remaining leg voided -> full refund.
        status, credit = VOID, Decimal(ticket["stake"])
    else:
        # Some legs voided, none lost: recompute at the surviving odds.
        reduced = Decimal("1")
        for leg in won_legs:
            reduced *= leg["locked_odds"]
        status = WON
        credit = to_money(ticket["stake"] * to_odds(reduced))

    await bets_repo.set_status(conn, bet_id, status)

    if credit > 0:
        user = await users_repo.lock_balance(conn, ticket["user_id"])
        if user is not None:
            if status == WON:
                key, entry_type = f"win:{bet_id}", "BET_WIN"
            else:
                key, entry_type = f"refund:{bet_id}", "BET_VOID_REFUND"
            entry_id = await ledger_repo.add_entry(
                conn,
                user_id=ticket["user_id"],
                bet_id=bet_id,
                entry_type=entry_type,
                amount=credit,
                balance_after=user["balance"] + credit,
                idempotency_key=key,
                meta={"bet_type": "ACCUMULATOR", "legs": len(legs)},
            )
            if entry_id is not None:
                await users_repo.adjust_balance(conn, ticket["user_id"], credit)

    telegram_id = await conn.fetchval(
        "SELECT telegram_id FROM users WHERE id = $1", ticket["user_id"]
    )
    return SettlementOutcome(
        bet_id=bet_id,
        user_id=ticket["user_id"],
        telegram_id=telegram_id,
        status=status,
        credit=Decimal(credit),
        stake=ticket["stake"],
        locked_odds=ticket["locked_odds"],
        match_label=f"{len(legs)}-fold accumulator",
    )
