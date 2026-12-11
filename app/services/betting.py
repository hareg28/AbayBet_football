"""Atomic bet placement.

Everything a placement touches (balance check, stake deduction, ticket insert
and ledger debit) happens inside ONE database transaction with row-level locks,
so concurrent confirm-button taps can never double-spend a balance.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

import asyncpg

from app.config import settings
from app.db.repositories import bets as bets_repo
from app.db.repositories import ledger as ledger_repo
from app.db.repositories import markets as markets_repo
from app.db.repositories import users as users_repo
from app.services import ratelimit, risk
from app.services.abaybet import apply_accumulator_bonus, calculate_cashout_offer
from app.utils.logging import get_logger
from app.utils.money import to_money, to_odds

log = get_logger(__name__)

MIN_ACCUMULATOR_LEGS = 2
MAX_ACCUMULATOR_LEGS = 10


@dataclass(slots=True)
class PlacementResult:
    ok: bool
    bet_id: int | None = None
    reason: str | None = None
    message: str | None = None
    stake: Decimal | None = None
    locked_odds: Decimal | None = None
    potential_payout: Decimal | None = None


async def place_bet(
    pool: asyncpg.Pool,
    *,
    user_id: int,
    market_id: int,
    stake: Decimal,
    displayed_odds: Decimal | None = None,
) -> PlacementResult:
    stake = to_money(stake)

    # --- Per-user rate limit (Redis) before touching the database ----------
    if not await ratelimit.check_bet(user_id):
        return PlacementResult(
            False,
            reason="RATE_LIMITED",
            message="You're placing bets too quickly — please wait a moment.",
        )

    # --- Pure pre-checks (no DB): fail fast on obviously invalid stakes ----
    try:
        risk.validate_stake(stake)
    except risk.RiskRejection as exc:
        return PlacementResult(False, reason=exc.code, message=exc.message)

    async with pool.acquire() as conn:
        async with conn.transaction():
            # 1. Serialise concurrent placements for this account.
            user = await users_repo.lock_balance(conn, user_id)
            if user is None:
                return PlacementResult(False, reason="USER_NOT_FOUND")
            if user["is_banned"]:
                return PlacementResult(
                    False, reason="BANNED", message="Your account is suspended."
                )

            # 2. Lock the market row and re-verify live server-side state.
            market = await markets_repo.lock_with_match(conn, market_id)
            if market is None:
                return PlacementResult(False, reason="MARKET_NOT_FOUND")

            if not market["is_open"]:
                return PlacementResult(
                    False, reason="MARKET_CLOSED", message="This market is closed."
                )
            if market["match_status"] not in ("UPCOMING", "LIVE"):
                return PlacementResult(
                    False, reason="MATCH_STARTED", message="This match is no longer open."
                )
            # Re-check kickoff server-side for pre-match markets (guards cached buttons).
            if market["match_status"] == "UPCOMING" and await conn.fetchval(
                "SELECT $1 <= now()", market["kickoff_at"]
            ):
                return PlacementResult(
                    False, reason="MATCH_STARTED", message="This match has already started."
                )

            current_odds = to_odds(market["odds"])

            # 3. Odds-drift protection against the value the user saw.
            try:
                risk.check_odds_drift(
                    to_odds(displayed_odds) if displayed_odds is not None else None,
                    current_odds,
                )
            except risk.RiskRejection as exc:
                return PlacementResult(False, reason=exc.code, message=exc.message)

            # 4. House liability cap for this single outcome.
            try:
                potential = risk.validate_payout_cap(stake, current_odds)
            except risk.RiskRejection as exc:
                return PlacementResult(False, reason=exc.code, message=exc.message)

            # 5. Sufficient funds (balance already row-locked).
            if user["balance"] < stake:
                return PlacementResult(
                    False,
                    reason="INSUFFICIENT_FUNDS",
                    message="Insufficient balance for this stake.",
                )

            # 6. Deduct stake, open the ticket and record the ledger debit.
            new_balance = await users_repo.adjust_balance(conn, user_id, -stake)
            bet_id = await bets_repo.insert(
                conn,
                user_id=user_id,
                match_id=market["match_id"],
                market_id=market_id,
                selection_key=market["selection_key"],
                locked_odds=current_odds,
                stake=stake,
                potential_payout=potential,
            )
            await ledger_repo.add_entry(
                conn,
                user_id=user_id,
                bet_id=bet_id,
                entry_type="BET_STAKE",
                amount=-stake,
                balance_after=new_balance,
                idempotency_key=f"stake:{bet_id}",
            )

    log.info(
        "bet placed id=%s user=%s market=%s stake=%s odds=%s",
        bet_id, user_id, market_id, stake, current_odds,
    )
    return PlacementResult(
        True,
        bet_id=bet_id,
        stake=stake,
        locked_odds=current_odds,
        potential_payout=potential,
    )


async def place_accumulator(
    pool: asyncpg.Pool,
    *,
    user_id: int,
    legs: list[tuple[int, Decimal | None]],
    stake: Decimal,
) -> PlacementResult:
    """Place a multi-leg accumulator atomically.

    ``legs`` is a list of ``(market_id, displayed_odds_or_None)``. Every leg is
    locked and re-verified server-side; the combined price is the product of the
    locked prices and the whole ticket rides on one stake debit.
    """
    stake = to_money(stake)

    if len(legs) < MIN_ACCUMULATOR_LEGS:
        return PlacementResult(
            False, reason="TOO_FEW_LEGS",
            message="An accumulator needs at least 2 selections.",
        )
    if len(legs) > MAX_ACCUMULATOR_LEGS:
        return PlacementResult(
            False, reason="TOO_MANY_LEGS",
            message=f"An accumulator can have at most {MAX_ACCUMULATOR_LEGS} selections.",
        )

    market_ids = [market_id for market_id, _ in legs]
    if len(set(market_ids)) != len(market_ids):
        return PlacementResult(
            False, reason="DUPLICATE_SELECTION",
            message="Each selection can only appear once.",
        )

    if not await ratelimit.check_bet(user_id):
        return PlacementResult(
            False,
            reason="RATE_LIMITED",
            message="You're placing bets too quickly — please wait a moment.",
        )

    try:
        risk.validate_stake(stake)
    except risk.RiskRejection as exc:
        return PlacementResult(False, reason=exc.code, message=exc.message)

    displayed = {market_id: disp for market_id, disp in legs}
    locked: list[tuple[asyncpg.Record, Decimal]] = []

    async with pool.acquire() as conn:
        async with conn.transaction():
            # 1. Serialise concurrent placements for this account.
            user = await users_repo.lock_balance(conn, user_id)
            if user is None:
                return PlacementResult(False, reason="USER_NOT_FOUND")
            if user["is_banned"]:
                return PlacementResult(
                    False, reason="BANNED", message="Your account is suspended."
                )

            # 2. Lock every leg's market in a stable (ascending id) order to
            #    avoid deadlocks, and re-verify live server-side state.
            combined = Decimal("1")
            seen_matches: set[int] = set()
            for market_id in sorted(market_ids):
                market = await markets_repo.lock_with_match(conn, market_id)
                if market is None:
                    return PlacementResult(
                        False, reason="MARKET_NOT_FOUND",
                        message="One of your selections is no longer available.",
                    )
                if not market["is_open"]:
                    return PlacementResult(
                        False, reason="MARKET_CLOSED",
                        message="One of your selections is closed.",
                    )
                if market["match_status"] not in ("UPCOMING", "LIVE"):
                    return PlacementResult(
                        False, reason="MATCH_STARTED",
                        message="One of your selections is no longer open.",
                    )
                if market["match_status"] == "UPCOMING" and await conn.fetchval(
                    "SELECT $1 <= now()", market["kickoff_at"]
                ):
                    return PlacementResult(
                        False, reason="MATCH_STARTED",
                        message="One of your selections has already started.",
                    )
                if market["match_id"] in seen_matches:
                    return PlacementResult(
                        False, reason="SAME_MATCH",
                        message="An accumulator can include only one selection per match.",
                    )
                seen_matches.add(market["match_id"])

                current = to_odds(market["odds"])
                try:
                    risk.check_odds_drift(displayed.get(market_id), current)
                except risk.RiskRejection as exc:
                    return PlacementResult(False, reason=exc.code, message=exc.message)

                combined *= current
                locked.append((market, current))

            combined = to_odds(combined)

            # 3. House liability cap on the combined price (including HuluSport multi-bet bonus).
            try:
                risk.validate_payout_cap(stake, combined)
                _, bonus_pct, potential = apply_accumulator_bonus(
                    stake, combined, len(locked)
                )
                if potential > settings.max_payout_per_bet:
                    potential = to_money(settings.max_payout_per_bet)
            except risk.RiskRejection as exc:
                return PlacementResult(False, reason=exc.code, message=exc.message)

            # 4. Sufficient funds (balance already row-locked).
            if user["balance"] < stake:
                return PlacementResult(
                    False, reason="INSUFFICIENT_FUNDS",
                    message="Insufficient balance for this stake.",
                )

            # 5. Deduct the stake once, open the ticket + legs, record the debit.
            new_balance = await users_repo.adjust_balance(conn, user_id, -stake)
            bet_id = await bets_repo.insert_accumulator(
                conn,
                user_id=user_id,
                combined_odds=combined,
                stake=stake,
                potential_payout=potential,
                bonus_pct=bonus_pct,
            )
            for market, current in locked:
                await bets_repo.insert_leg(
                    conn,
                    bet_id=bet_id,
                    match_id=market["match_id"],
                    market_id=market["id"],
                    selection_key=market["selection_key"],
                    locked_odds=current,
                )
            await ledger_repo.add_entry(
                conn,
                user_id=user_id,
                bet_id=bet_id,
                entry_type="BET_STAKE",
                amount=-stake,
                balance_after=new_balance,
                idempotency_key=f"stake:{bet_id}",
                meta={"bet_type": "ACCUMULATOR", "legs": len(locked)},
            )

    log.info(
        "accumulator placed id=%s user=%s legs=%d stake=%s odds=%s",
        bet_id, user_id, len(locked), stake, combined,
    )
    return PlacementResult(
        True,
        bet_id=bet_id,
        stake=stake,
        locked_odds=combined,
        potential_payout=potential,
    )


async def cashout_bet(
    pool: asyncpg.Pool, *, user_id: int, bet_id: int
) -> PlacementResult:
    """Settle a PENDING ticket early at its calculated cashout offer."""
    async with pool.acquire() as conn:
        async with conn.transaction():
            user = await users_repo.lock_balance(conn, user_id)
            if user is None:
                return PlacementResult(False, reason="USER_NOT_FOUND")
            ticket = await bets_repo.lock_ticket(conn, bet_id)
            if ticket is None or ticket["user_id"] != user_id:
                return PlacementResult(False, reason="NOT_FOUND", message="Ticket not found.")
            if ticket["status"] != "PENDING":
                return PlacementResult(
                    False, reason="ALREADY_SETTLED", message="Ticket is already settled."
                )

            if ticket["bet_type"] == "ACCUMULATOR":
                legs = await conn.fetch(
                    """
                    SELECT bl.leg_status, m.status AS match_status
                    FROM bet_legs bl
                    JOIN matches m ON m.id = bl.match_id
                    WHERE bl.bet_id = $1
                    """,
                    bet_id,
                )
                leg_statuses = [r["leg_status"] for r in legs]
                match_statuses = [r["match_status"] for r in legs]
            else:
                m_status = await conn.fetchval(
                    "SELECT status FROM matches WHERE id = $1", ticket["match_id"]
                )
                leg_statuses = ["PENDING"]
                match_statuses = [m_status or "UPCOMING"]

            offer = calculate_cashout_offer(
                stake=ticket["stake"],
                potential_payout=ticket["potential_payout"],
                leg_statuses=leg_statuses,
                match_statuses=match_statuses,
            )
            if offer is None:
                return PlacementResult(
                    False,
                    reason="CASHOUT_UNAVAILABLE",
                    message="Cashout is not available for this ticket.",
                )

            await bets_repo.mark_cashout(conn, bet_id, offer)
            new_balance = await users_repo.adjust_balance(conn, user_id, offer)
            await ledger_repo.add_entry(
                conn,
                user_id=user_id,
                bet_id=bet_id,
                entry_type="CASHOUT",
                amount=offer,
                balance_after=new_balance,
                idempotency_key=f"cashout:{bet_id}",
                meta={"stake": str(ticket["stake"]), "offer": str(offer)},
            )

    return PlacementResult(
        True,
        bet_id=bet_id,
        stake=ticket["stake"],
        locked_odds=ticket["locked_odds"],
        potential_payout=offer,
    )
