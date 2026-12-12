"""Wallet-request review: one credit/refund path for the console and Telegram.

``PATCH /admin/wallet-requests/{id}`` (Mini App / browser console) and the
✅/❌ buttons attached to the admin Telegram alert both call
:func:`review_wallet_request`, so a deposit is only ever credited through a
single atomic transaction and an approval can never silently skip the balance.
"""
from __future__ import annotations

from decimal import Decimal

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.config import settings
from app.db.pool import get_pool
from app.db.repositories import ledger as ledger_repo
from app.db.repositories import users as users_repo
from app.services.notifications import get_notifier
from app.utils.logging import get_logger

log = get_logger(__name__)

CALLBACK_PREFIX = "wr"
APPROVE = "approve"
REJECT = "reject"


class WalletReviewError(Exception):
    """A review that cannot proceed, carrying the HTTP status to report."""

    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _money(value: Decimal) -> str:
    return f"{value:.2f}"


def player_label(user) -> str:
    """Prefer a name/username/phone number over the raw Telegram ID."""
    name = (user.get("first_name") or "").strip()
    username = (user.get("username") or "").strip()
    phone = (user.get("phone_number") or "").strip()
    parts = [
        part for part in (name, f"@{username}" if username else "", phone) if part
    ]
    label = " · ".join(parts)
    telegram_id = user.get("telegram_id")
    if label and telegram_id:
        return f"{label} (ID {telegram_id})"
    if label:
        return label
    return f"ID {telegram_id}" if telegram_id else "unknown"


def review_keyboard(request_id: int) -> InlineKeyboardMarkup:
    """✅/❌ buttons for an admin alert awaiting a decision."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Approve",
                    callback_data=f"{CALLBACK_PREFIX}:{request_id}:{APPROVE}",
                ),
                InlineKeyboardButton(
                    text="❌ Reject",
                    callback_data=f"{CALLBACK_PREFIX}:{request_id}:{REJECT}",
                ),
            ]
        ]
    )


def request_alert(
    *,
    heading: str,
    player: str,
    request_type: str,
    amount: Decimal,
    method: str,
    extra: list[str] | None = None,
) -> str:
    """Build the admin alert body for a wallet request."""
    lines = [
        heading,
        f"Player: {player}",
        f"Type: {request_type.title()}",
        f"Amount: {_money(amount)} {settings.currency_symbol}",
        f"Method: {(method or '').replace('_', ' ')}",
        *(extra or []),
    ]
    return "\n".join(lines)


async def _notify_player(
    telegram_id: int | None,
    *,
    request_type: str,
    approve: bool,
    amount: Decimal,
    balance_after: Decimal | None,
    payment_method: str | None,
) -> None:
    notifier = get_notifier()
    if notifier is None or telegram_id is None:
        return
    sym = settings.currency_symbol
    if request_type == "WITHDRAWAL":
        if approve:
            text = (
                "✅ <b>Withdrawal approved</b>\n"
                f"{_money(amount)} {sym} is being paid to your "
                f"{(payment_method or '').replace('_', ' ')} account."
            )
        else:
            text = (
                "↩️ <b>Withdrawal declined</b>\n"
                f"{_money(amount)} {sym} has been returned to your wallet.\n"
                f"New balance: <b>{_money(balance_after)} {sym}</b>"
            )
    elif approve:
        text = (
            "✅ <b>Deposit approved</b>\n"
            f"+{_money(amount)} {sym} credited.\n"
            f"New balance: <b>{_money(balance_after)} {sym}</b>"
        )
    else:
        text = f"❌ <b>Deposit request declined</b>\nAmount: {_money(amount)} {sym}"
    await notifier.enqueue(telegram_id, text)


async def review_wallet_request(
    request_id: int,
    *,
    approve: bool,
    note: str | None = None,
    reviewed_by: int | None = None,
) -> dict:
    """Settle a PENDING wallet request, then notify the player.

    An approved deposit is credited (a rejected withdrawal is refunded) exactly
    once: the balance change, the ledger row and the status update commit
    together, so a failure rolls all of them back rather than leaving money in
    an inconsistent state.
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            request_row = await conn.fetchrow(
                "SELECT * FROM wallet_requests WHERE id = $1 FOR UPDATE",
                request_id,
            )
            if request_row is None:
                raise WalletReviewError("Wallet request not found", 404)
            if request_row["status"] != "PENDING":
                raise WalletReviewError("Request was already reviewed", 409)

            request_type = request_row["request_type"]
            amount = request_row["amount"]
            status_value = "APPROVED" if approve else "REJECTED"
            balance_after: Decimal | None = None

            if request_type == "DEPOSIT" and approve:
                balance_after = await users_repo.adjust_balance(
                    conn, request_row["user_id"], amount
                )
                entry_id = await ledger_repo.add_entry(
                    conn,
                    user_id=request_row["user_id"],
                    entry_type="DEPOSIT",
                    amount=amount,
                    balance_after=balance_after,
                    idempotency_key=f"wallet-request:{request_id}:deposit",
                    meta={
                        "request_id": request_id,
                        "reviewed_by": reviewed_by,
                        "note": note,
                    },
                )
                if entry_id is None:
                    raise WalletReviewError(
                        "This request was already credited.", 409
                    )
            elif request_type == "WITHDRAWAL" and not approve:
                # The funds were debited when the request was raised, so a
                # rejection must return them to the player.
                balance_after = await users_repo.adjust_balance(
                    conn, request_row["user_id"], amount
                )
                entry_id = await ledger_repo.add_entry(
                    conn,
                    user_id=request_row["user_id"],
                    entry_type="ADMIN_ADJUST",
                    amount=amount,
                    balance_after=balance_after,
                    idempotency_key=f"wallet-request:{request_id}:refund",
                    meta={
                        "request_id": request_id,
                        "reason": "withdrawal rejected — funds returned",
                        "reviewed_by": reviewed_by,
                        "note": note,
                    },
                )
                if entry_id is None:
                    raise WalletReviewError("This request was already refunded.", 409)
            # Approving a WITHDRAWAL is a balance no-op: the payout is made
            # out-of-band. Rejecting a DEPOSIT likewise leaves the balance alone.

            await conn.execute(
                """
                UPDATE wallet_requests
                SET status = $2, reviewed_by = $3, reviewed_at = now(),
                    note = COALESCE($4, note)
                WHERE id = $1
                """,
                request_id,
                status_value,
                reviewed_by,
                note,
            )
            player = await conn.fetchrow(
                "SELECT telegram_id, first_name, username, phone_number "
                "FROM users WHERE id = $1",
                request_row["user_id"],
            )

    log.info(
        "wallet request %s %s by %s", request_id, status_value.lower(), reviewed_by
    )
    # Notify the requesting player out-of-transaction (best effort).
    await _notify_player(
        player["telegram_id"] if player else None,
        request_type=request_type,
        approve=approve,
        amount=amount,
        balance_after=balance_after,
        payment_method=request_row["payment_method"],
    )
    return {
        "id": request_id,
        "type": request_type,
        "status": status_value,
        "balance": _money(balance_after) if balance_after is not None else None,
        "amount": _money(amount),
        "player": player_label(player) if player else "unknown",
    }
