"""JSON API consumed by the Telegram Mini App front-end."""
from __future__ import annotations

from decimal import Decimal
import secrets
from typing import Literal

import asyncpg
from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, Field

from app.config import settings
from app.db.pool import get_pool
from app.db.repositories import bets as bets_repo
from app.db.repositories import ledger as ledger_repo
from app.db.repositories import markets as markets_repo
from app.db.repositories import matches as matches_repo
from app.db.repositories import users as users_repo
from app.services import betting, cache
from app.services import markets as markets_service
from app.services import monitoring
from app.services import payment_verification
from app.services import settlement
from app.services.abaybet import (
    accumulator_bonus_pct,
    calculate_cashout_offer,
    generate_aviator_crash_point,
    generate_virtual_fixtures,
    simulate_virtual_match,
)
from app.services.notifications import get_notifier
from app.services.provider_health import provider_health
from app.utils.money import to_money
from app.web.auth import current_user, verify_init_data
from app.workers import jobs

router = APIRouter(prefix="/api")

PAGE_SIZE = 20


def _money(value: Decimal) -> str:
    return f"{value:.2f}"


class BetRequest(BaseModel):
    market_id: int
    stake: Decimal = Field(gt=0)
    displayed_odds: Decimal | None = None


class DepositRequest(BaseModel):
    amount: Decimal = Field(gt=0)
    payment_method: str = Field(default="TELEBIRR", max_length=24)
    account_ref: str | None = Field(default=None, max_length=64)
    # A bare transaction reference or a full receipt URL (links.et).
    payment_ref: str | None = Field(default=None, max_length=256)
    note: str | None = Field(default=None, max_length=240)


class WithdrawalRequest(BaseModel):
    amount: Decimal = Field(gt=0)
    payment_method: str = Field(default="TELEBIRR", max_length=24)
    account_ref: str = Field(min_length=4, max_length=64)


class BookingCodeCreate(BaseModel):
    market_ids: list[int] = Field(min_length=1, max_length=20)


class AviatorPlayRequest(BaseModel):
    stake: Decimal = Field(gt=0)
    cashout_at: Decimal = Field(ge=Decimal("1.01"), le=Decimal("100.00"))


class VirtualPlayRequest(BaseModel):
    stake: Decimal = Field(gt=0)
    selection: str = Field(min_length=1, max_length=20)
    odds: Decimal = Field(gt=1)
    home_odds: float = 2.10
    draw_odds: float = 3.20
    away_odds: float = 3.10
    home_team: str = "Saint George"
    away_team: str = "Ethiopia Bunna"


class JackpotTicketRequest(BaseModel):
    picks: list[str] = Field(min_length=8, max_length=13)


class WalletRequestReview(BaseModel):
    approve: bool
    note: str | None = Field(default=None, max_length=240)


class AccumulatorLeg(BaseModel):
    market_id: int
    displayed_odds: Decimal | None = None


class AccumulatorRequest(BaseModel):
    legs: list[AccumulatorLeg] = Field(min_length=2, max_length=10)
    stake: Decimal = Field(gt=0)


def _is_admin_user(user) -> bool:
    """True when a user row is an admin (env allowlist or the DB ``admin`` role)."""
    return user["telegram_id"] in settings.admin_ids or user.get("role") == "admin"


def _require_admin(user) -> None:
    """Guard for handlers that receive an already-resolved actor.

    Kept separate from :func:`require_admin` so handlers can also be invoked
    directly (e.g. from tests) with a plain ``{"telegram_id": ...}`` mapping.
    """
    if not user:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admin access required")
    if user.get("_via") == "token":
        return
    if not _is_admin_user(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admin access required")


async def require_admin(
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
    x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict:
    """Authorise an administrative request.

    Two credential styles are accepted:

    * ``X-Admin-Token`` — the shared secret in ``ADMIN_API_TOKEN`` used by the
      standalone browser dashboard at ``/admin``.
    * ``X-Telegram-Init-Data`` — a verified Mini App session whose owner is in
      ``ADMIN_IDS`` or carries the ``admin`` role in the database (so the same
      dashboard also works inside Telegram).
    """
    if x_admin_token:
        if not settings.admin_api_token:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Admin token login is not configured on this server.",
            )
        if not secrets.compare_digest(x_admin_token, settings.admin_api_token):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Invalid admin token.")
        return {
            "telegram_id": None,
            "username": "token-admin",
            "first_name": "Admin",
            "_via": "token",
        }

    if not x_telegram_init_data:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Admin authentication required.")
    tg_user = verify_init_data(x_telegram_init_data)
    telegram_id = int(tg_user["id"])
    pool = get_pool()
    async with pool.acquire() as conn:
        user = await users_repo.get_or_create(
            conn,
            telegram_id=telegram_id,
            username=tg_user.get("username"),
            first_name=tg_user.get("first_name"),
            starting_balance=settings.starting_balance,
        )
    if telegram_id not in settings.admin_ids and user.get("role") != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admin access required.")
    actor = dict(user)
    actor["_via"] = "telegram"
    return actor


@router.get("/me")
async def me(user=Depends(current_user)) -> dict:
    return {
        "telegram_id": user["telegram_id"],
        "first_name": user["first_name"],
        "username": user["username"],
        "balance": _money(user["balance"]),
        "currency": settings.currency_symbol,
        "is_banned": user["is_banned"],
        # Lets the Mini App show its in-app admin tab. The real authorisation for
        # every /admin/* action is still enforced server-side by require_admin.
        "is_admin": _is_admin_user(user),
    }


@router.get("/wallet")
async def wallet(user=Depends(current_user)) -> dict:
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT
                COALESCE(SUM(amount) FILTER (WHERE entry_type = 'DEPOSIT'), 0) AS deposits,
                COALESCE(SUM(amount) FILTER (WHERE entry_type = 'BET_WIN'), 0) AS winnings,
                COALESCE(SUM(amount) FILTER (WHERE entry_type = 'ADMIN_ADJUST' AND amount > 0), 0) AS bonuses
            FROM ledger_entries
            WHERE user_id = $1
            """,
            user["id"],
        )
        requests = await conn.fetch(
            """
            SELECT id, request_type, amount, status, note, created_at, reviewed_at
            FROM wallet_requests
            WHERE user_id = $1
            ORDER BY created_at DESC
            LIMIT 20
            """,
            user["id"],
        )
    deposited = row["deposits"]
    withdrawable = user["balance"] - deposited
    if withdrawable < 0:
        withdrawable = Decimal("0")
    return {
        "balance": _money(user["balance"]),
        "currency": settings.currency_symbol,
        "min_withdrawal": _money(settings.min_withdrawal),
        "balances": {
            "available": _money(user["balance"]),
            "withdrawable": _money(withdrawable),
            "deposits": _money(row["deposits"]),
            "winnings": _money(row["winnings"]),
            "bonuses": _money(row["bonuses"]),
        },
        "requests": [
            {
                "id": item["id"],
                "type": item["request_type"],
                "amount": _money(item["amount"]),
                "status": item["status"],
                "note": item["note"],
                "created_at": item["created_at"].isoformat(),
                "reviewed_at": item["reviewed_at"].isoformat() if item["reviewed_at"] else None,
            }
            for item in requests
        ],
    }


@router.get("/wallet/deposit-info")
async def deposit_info(user=Depends(current_user)) -> dict:
    """Where to send a deposit, for the provider the user has selected.

    ``account`` is the merchant/collection number the customer pays into — the
    same number the receipt must have reached for auto-verification to credit
    the deposit. It is safe to show to the payer.
    """
    methods = []
    for method, label in (("TELEBIRR", "Telebirr"), ("CBE_BIRR", "CBE / CBE Birr")):
        account, name = settings.receiver_for(method)
        methods.append(
            {
                "method": method,
                "label": label,
                "account": account,
                "name": name,
                "configured": bool(account),
            }
        )
    return {
        "currency": settings.currency_symbol,
        "min_amount": _money(settings.min_deposit),
        "max_amount": _money(settings.max_deposit_request),
        "auto_verify": settings.auto_verify_deposits,
        "methods": methods,
    }


@router.post("/wallet/deposit-requests", status_code=status.HTTP_201_CREATED)
async def create_deposit_request(
    payload: DepositRequest, user=Depends(current_user)
) -> dict:
    amount = to_money(payload.amount)
    if amount < settings.min_deposit or amount > settings.max_deposit_request:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Request amount must be between {settings.min_deposit} and {settings.max_deposit_request}.",
        )
    method = payload.payment_method.upper()
    if method not in {"TELEBIRR", "CBE_BIRR"}:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Only Telebirr and CBE (CBE Birr) are supported.",
        )
    if settings.auto_verify_deposits:
        return await _auto_verify_deposit(user, amount, method, payload)

    # Manual path: park the request for an admin to approve.
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO wallet_requests (user_id, request_type, amount, payment_method, account_ref, note)
            VALUES ($1, 'DEPOSIT', $2, $3, $4, $5)
            RETURNING id, amount, status, payment_method, account_ref, created_at
            """,
            user["id"],
            amount,
            method,
            payload.account_ref,
            payload.note,
        )
    return {
        "id": row["id"],
        "amount": _money(row["amount"]),
        "status": row["status"],
        "payment_method": row["payment_method"],
        "account_ref": row["account_ref"],
        "created_at": row["created_at"].isoformat(),
        "message": f"{method.replace('_', ' ')} deposit request submitted.",
    }


def _verification_hint(method: str) -> str:
    """Guidance when links.et rejects the submitted reference."""
    if method == "TELEBIRR":
        return (
            "We could not read that receipt. Paste the receipt link from your "
            "Telebirr SMS, or the exact transaction number, and try again."
        )
    return (
        "For this provider paste the full receipt link from your payment SMS "
        "(a bare reference only resolves for Telebirr)."
    )


async def _park_deposit_for_review(
    user,
    amount: Decimal,
    method: str,
    payload: DepositRequest,
    reference: str,
    *,
    reason: str,
) -> dict:
    """Queue a deposit an admin must approve.

    Used when a receipt could not be confirmed or the verifier was unavailable,
    so nothing is credited until a human checks the payment.
    """
    note = " · ".join(part for part in (payload.note, reason) if part)
    pool = get_pool()
    try:
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO wallet_requests
                    (user_id, request_type, amount, payment_method, account_ref,
                     note, payment_ref)
                VALUES ($1, 'DEPOSIT', $2, $3, $4, $5, $6)
                RETURNING id, amount, status, payment_method, account_ref, created_at
                """,
                user["id"],
                amount,
                method,
                payload.account_ref,
                note,
                reference,
            )
    except asyncpg.UniqueViolationError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "A deposit with this reference is already awaiting review.",
        ) from exc

    await monitoring.alert_admins(
        "🟡 <b>Deposit awaiting review</b>\n"
        f"Player: {user['id']} ({user.get('telegram_id')})\n"
        f"Amount: {_money(amount)} {settings.currency_symbol}\n"
        f"Method: {method.replace('_', ' ')}\n"
        f"Reference: <code>{reference}</code>\n"
        f"Reason: {reason}\n"
        "Approve it under Admin → Wallet requests."
    )
    return {
        "id": row["id"],
        "amount": _money(row["amount"]),
        "status": row["status"],
        "payment_method": row["payment_method"],
        "account_ref": row["account_ref"],
        "balance": None,
        "created_at": row["created_at"].isoformat(),
        "message": (
            "Deposit received. Our team has been notified and will verify it — "
            "you will get a Telegram message once it is credited."
        ),
    }


async def _auto_verify_deposit(
    user, amount: Decimal, method: str, payload: DepositRequest
) -> dict:
    """Confirm the deposit against the bank, then credit it immediately.

    The receipt must confirm both the exact amount and the configured receiver
    account before any money moves. Missing configuration or inconclusive
    verification is parked for admin review rather than credited blindly.
    """
    reference = (payload.payment_ref or "").strip()
    if len(reference) < 4:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Enter the transaction reference or receipt link from your payment confirmation.",
        )

    receiver_account, _ = settings.receiver_for(method)
    if not payment_verification.is_configured():
        return await _park_deposit_for_review(
            user, amount, method, payload, reference,
            reason="links.et verification is not configured",
        )
    if not receiver_account.strip():
        return await _park_deposit_for_review(
            user, amount, method, payload, reference,
            reason="receiver account is not configured for this payment method",
        )

    try:
        result = await payment_verification.verify_deposit(
            value=reference, expect_amount=amount, payment_method=method
        )
    except payment_verification.PaymentVerificationError as exc:
        if exc.code == "invalid_request":
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, _verification_hint(method)
            ) from exc
        # The service is down or slow: never credit blind — park for review.
        return await _park_deposit_for_review(
            user, amount, method, payload, reference,
            reason=f"auto-verify unavailable ({exc})",
        )
    block_reason = payment_verification.auto_credit_block_reason(
        result,
        verifier_configured=payment_verification.is_configured(),
        receiver_account=receiver_account,
    )
    if block_reason:
        return await _park_deposit_for_review(
            user, amount, method, payload, reference,
            reason=block_reason,
        )

    pool = get_pool()
    try:
        async with pool.acquire() as conn:
            async with conn.transaction():
                existing = await conn.fetchval(
                    """
                    SELECT id FROM wallet_requests
                    WHERE lower(payment_ref) = lower($1) AND status <> 'REJECTED'
                    """,
                    reference,
                )
                if existing is not None:
                    raise HTTPException(
                        status.HTTP_409_CONFLICT,
                        "This transaction reference has already been used.",
                    )
                account = await users_repo.lock_balance(conn, user["id"])
                if account is None:
                    raise HTTPException(status.HTTP_404_NOT_FOUND, "Account not found.")
                if account["is_banned"]:
                    raise HTTPException(
                        status.HTTP_403_FORBIDDEN, "Your account is suspended."
                    )
                row = await conn.fetchrow(
                    """
                    INSERT INTO wallet_requests
                        (user_id, request_type, amount, payment_method, account_ref,
                         note, status, payment_ref, verified_via, reviewed_at)
                    VALUES ($1, 'DEPOSIT', $2, $3, $4, $5, 'APPROVED', $6, 'AUTO', now())
                    RETURNING id, amount, status, payment_method, account_ref, created_at
                    """,
                    user["id"],
                    amount,
                    method,
                    payload.account_ref,
                    payload.note,
                    reference,
                )
                new_balance = await users_repo.adjust_balance(conn, user["id"], amount)
                entry_id = await ledger_repo.add_entry(
                    conn,
                    user_id=user["id"],
                    entry_type="DEPOSIT",
                    amount=amount,
                    balance_after=new_balance,
                    idempotency_key=f"deposit-ref:{method}:{reference.lower()}",
                    meta={
                        "request_id": row["id"],
                        "payment_method": method,
                        "payment_ref": reference,
                        "verified_via": "AUTO",
                        # Informational: a masked receipt number reads as null.
                        "receiver_match": result.receiver_match,
                        "receiver_account": result.receiver_account,
                    },
                )
                if entry_id is None:
                    raise HTTPException(
                        status.HTTP_409_CONFLICT,
                        "This deposit was already credited.",
                    )
    except asyncpg.UniqueViolationError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This transaction reference has already been used.",
        ) from exc

    notifier = get_notifier()
    if notifier is not None and user["telegram_id"] is not None:
        sym = settings.currency_symbol
        await notifier.enqueue(
            user["telegram_id"],
            f"✅ <b>Deposit verified</b>\n"
            f"+{_money(amount)} {sym} credited.\n"
            f"Ref: <code>{reference}</code>\n"
            f"New balance: <b>{_money(new_balance)} {sym}</b>",
        )

    if result.receiver_match is not True:
        # The amount matched exactly but the receipt could not confirm the money
        # reached our account, so give an operator the chance to eyeball it.
        await monitoring.alert_admins(
            "🟠 <b>Deposit credited — receiver unconfirmed</b>\n"
            f"Player: {user['id']} ({user.get('telegram_id')})\n"
            f"Amount: {_money(amount)} {settings.currency_symbol}\n"
            f"Method: {method.replace('_', ' ')}\n"
            f"Reference: <code>{reference}</code>\n"
            f"Receiver on receipt: {result.receiver_name or '—'} / "
            f"{result.receiver_account or '—'}\n"
            "The amount matched to the cent, so it was credited automatically."
        )

    return {
        "id": row["id"],
        "amount": _money(row["amount"]),
        "status": "APPROVED",
        "payment_method": method,
        "account_ref": row["account_ref"],
        "balance": _money(new_balance),
        "created_at": row["created_at"].isoformat(),
        "message": (
            f"{method.replace('_', ' ')} deposit of {_money(amount)} "
            f"{settings.currency_symbol} verified and credited."
        ),
    }


@router.post("/wallet/withdrawal-requests", status_code=status.HTTP_201_CREATED)
async def request_withdrawal(
    payload: WithdrawalRequest, user=Depends(current_user)
) -> dict:
    amount = to_money(payload.amount)
    if amount < settings.min_withdrawal:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Minimum withdrawal is {settings.min_withdrawal} {settings.currency_symbol}.",
        )
    if amount > user["balance"]:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Withdrawal amount exceeds your available balance.",
        )
    method = payload.payment_method.upper()
    if method not in {"TELEBIRR", "CBE_BIRR"}:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Only Telebirr and CBE (CBE Birr) are supported.",
        )
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            account = await users_repo.lock_balance(conn, user["id"])
            if account["balance"] < amount:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "Insufficient balance.")
            # Deposited funds are not withdrawable — only winnings/profit can be
            # cashed out, i.e. the balance above the cumulative deposited total.
            deposited = await ledger_repo.total_deposited(conn, user["id"])
            withdrawable = account["balance"] - deposited
            if withdrawable < amount:
                available = withdrawable if withdrawable > Decimal("0") else Decimal("0")
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST,
                    f"Deposited funds cannot be withdrawn. Withdrawable amount: "
                    f"{available} {settings.currency_symbol}.",
                )
            new_balance = await users_repo.adjust_balance(conn, user["id"], -amount)
            row = await conn.fetchrow(
                """
                INSERT INTO wallet_requests (user_id, request_type, amount, payment_method, account_ref, status)
                VALUES ($1, 'WITHDRAWAL', $2, $3, $4, 'PENDING')
                RETURNING id, amount, status, payment_method, account_ref, created_at
                """,
                user["id"],
                amount,
                method,
                payload.account_ref,
            )
            await ledger_repo.add_entry(
                conn,
                user_id=user["id"],
                entry_type="WITHDRAWAL",
                amount=-amount,
                balance_after=new_balance,
                idempotency_key=f"withdraw-req:{row['id']}",
                meta={"payment_method": method, "account_ref": payload.account_ref},
            )
    await monitoring.alert_admins(
        "🟡 <b>Withdrawal request</b>\n"
        f"Player: {user['id']} ({user.get('telegram_id')})\n"
        f"Amount: {_money(amount)} {settings.currency_symbol}\n"
        f"Method: {method.replace('_', ' ')}\n"
        f"Pay to: <code>{payload.account_ref}</code>\n"
        "Approve it under Admin → Wallet requests."
    )
    return {
        "id": row["id"],
        "amount": _money(row["amount"]),
        "status": row["status"],
        "payment_method": row["payment_method"],
        "balance": _money(new_balance),
        "created_at": row["created_at"].isoformat(),
        "message": f"Withdrawal to {method.replace('_', ' ')} ({payload.account_ref}) submitted.",
    }


@router.get("/admin/wallet-requests")
async def list_wallet_requests(
    user=Depends(require_admin),
    pending_only: bool = True,
    request_type: str | None = None,
) -> dict:
    _require_admin(user)
    type_filter = request_type.upper() if request_type else None
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT wr.id, wr.request_type, wr.amount, wr.status, wr.note,
                   wr.payment_method, wr.account_ref, wr.payment_ref,
                   wr.created_at, wr.reviewed_at,
                   u.telegram_id, u.first_name, u.username
            FROM wallet_requests wr
            JOIN users u ON u.id = wr.user_id
            WHERE ($1::boolean = FALSE OR wr.status = 'PENDING')
              AND ($2::text IS NULL OR wr.request_type = $2)
            ORDER BY wr.created_at ASC
            LIMIT 200
            """,
            pending_only,
            type_filter,
        )
    return {
        "items": [
            {
                "id": row["id"],
                "type": row["request_type"],
                "amount": _money(row["amount"]),
                "status": row["status"],
                "note": row["note"],
                "payment_method": row["payment_method"],
                "account_ref": row["account_ref"],
                "payment_ref": row["payment_ref"],
                "created_at": row["created_at"].isoformat(),
                "reviewed_at": row["reviewed_at"].isoformat() if row["reviewed_at"] else None,
                "telegram_id": row["telegram_id"],
                "first_name": row["first_name"],
                "username": row["username"],
            }
            for row in rows
        ]
    }


@router.patch("/admin/wallet-requests/{request_id}")
async def review_wallet_request(
    request_id: int,
    payload: WalletRequestReview,
    user=Depends(require_admin),
) -> dict:
    _require_admin(user)
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            request_row = await conn.fetchrow(
                "SELECT * FROM wallet_requests WHERE id = $1 FOR UPDATE",
                request_id,
            )
            if request_row is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Wallet request not found")
            if request_row["status"] != "PENDING":
                raise HTTPException(status.HTTP_409_CONFLICT, "Request was already reviewed")

            request_type = request_row["request_type"]
            amount = request_row["amount"]
            status_value = "APPROVED" if payload.approve else "REJECTED"
            balance_after = None

            if request_type == "DEPOSIT" and payload.approve:
                # Credit the deposit exactly once.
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
                        "reviewed_by": user.get("telegram_id"),
                        "note": payload.note,
                    },
                )
                if entry_id is None:
                    raise HTTPException(
                        status.HTTP_409_CONFLICT,
                        "This request was already credited.",
                    )
            elif request_type == "WITHDRAWAL" and not payload.approve:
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
                        "reviewed_by": user.get("telegram_id"),
                        "note": payload.note,
                    },
                )
                if entry_id is None:
                    raise HTTPException(
                        status.HTTP_409_CONFLICT,
                        "This request was already refunded.",
                    )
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
                user.get("telegram_id"),
                payload.note,
            )
            telegram_id = await conn.fetchval(
                "SELECT telegram_id FROM users WHERE id = $1", request_row["user_id"]
            )

    # Notify the requesting player out-of-transaction (best effort).
    notifier = get_notifier()
    if notifier is not None and telegram_id is not None:
        sym = settings.currency_symbol
        if request_type == "WITHDRAWAL":
            if payload.approve:
                text = (
                    f"✅ <b>Withdrawal approved</b>\n"
                    f"{_money(amount)} {sym} is being paid to your "
                    f"{request_row['payment_method'].replace('_', ' ')} account."
                )
            else:
                text = (
                    f"↩️ <b>Withdrawal declined</b>\n"
                    f"{_money(amount)} {sym} has been returned to your wallet.\n"
                    f"New balance: <b>{_money(balance_after)} {sym}</b>"
                )
        elif payload.approve:
            text = (
                f"✅ <b>Deposit approved</b>\n"
                f"+{_money(amount)} {sym} credited.\n"
                f"New balance: <b>{_money(balance_after)} {sym}</b>"
            )
        else:
            text = (
                f"❌ <b>Deposit request declined</b>\n"
                f"Amount: {_money(amount)} {sym}"
            )
        await notifier.enqueue(telegram_id, text)

    return {
        "id": request_id,
        "type": request_type,
        "status": status_value,
        "balance": _money(balance_after) if balance_after is not None else None,
    }


# --------------------------------------------------------------------------- #
# Admin dashboard: game control, player management and operator overview.
# --------------------------------------------------------------------------- #
class ManualSettleRequest(BaseModel):
    home_goals: int = Field(ge=0, le=99)
    away_goals: int = Field(ge=0, le=99)


class BalanceAdjustRequest(BaseModel):
    amount: Decimal
    reason: str = Field(min_length=1, max_length=120)


class BanRequest(BaseModel):
    banned: bool = True


class RoleRequest(BaseModel):
    role: Literal["admin", "player"]


async def _settle_after_admin(pool, match_id: int) -> int:
    """Grade a fixture after an admin action and push the receipts."""
    notifier = get_notifier()
    if notifier is not None:
        return await jobs._settle_and_notify(pool, match_id, notifier)
    return len(await settlement.settle_match(pool, match_id))


@router.get("/admin/overview")
async def admin_overview(user=Depends(require_admin)) -> dict:
    _require_admin(user)
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT
                (SELECT count(*) FROM users)                             AS users_total,
                (SELECT count(*) FROM users WHERE is_banned)             AS users_banned,
                (SELECT COALESCE(SUM(balance), 0) FROM users)            AS player_balance,
                (SELECT count(*) FROM wallet_requests
                    WHERE status = 'PENDING' AND request_type = 'WITHDRAWAL')
                                                                         AS pending_withdrawals,
                (SELECT COALESCE(SUM(amount), 0) FROM wallet_requests
                    WHERE status = 'PENDING' AND request_type = 'WITHDRAWAL')
                                                                         AS pending_withdrawal_amount,
                (SELECT count(*) FROM wallet_requests
                    WHERE status = 'PENDING' AND request_type = 'DEPOSIT')
                                                                         AS pending_deposits,
                (SELECT count(*) FROM bets)                              AS bets_total,
                (SELECT count(*) FROM bets WHERE status = 'PENDING')     AS bets_pending,
                (SELECT COALESCE(SUM(stake), 0) FROM bets)               AS total_staked,
                (SELECT COALESCE(SUM(stake * locked_odds), 0) FROM bets
                    WHERE status = 'PENDING')                            AS open_liability,
                (SELECT count(*) FROM matches WHERE status = 'LIVE')     AS matches_live,
                (SELECT count(*) FROM matches WHERE status = 'UPCOMING') AS matches_upcoming
            """
        )
    return {
        "users_total": row["users_total"],
        "users_banned": row["users_banned"],
        "player_balance": _money(row["player_balance"]),
        "pending_withdrawals": row["pending_withdrawals"],
        "pending_withdrawal_amount": _money(row["pending_withdrawal_amount"]),
        "pending_deposits": row["pending_deposits"],
        "bets_total": row["bets_total"],
        "bets_pending": row["bets_pending"],
        "total_staked": _money(row["total_staked"]),
        "open_liability": _money(row["open_liability"]),
        "matches_live": row["matches_live"],
        "matches_upcoming": row["matches_upcoming"],
        "currency": settings.currency_symbol,
    }


@router.get("/admin/matches")
async def admin_matches(
    user=Depends(require_admin), status_filter: str | None = None, limit: int = 60
) -> dict:
    _require_admin(user)
    limit = max(1, min(limit, 200))
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, league, home_team, away_team, kickoff_at, status,
                   home_goals, away_goals
            FROM matches
            WHERE ($1::text IS NULL OR status = $1)
            ORDER BY
                CASE status WHEN 'LIVE' THEN 0 WHEN 'UPCOMING' THEN 1 ELSE 2 END,
                kickoff_at ASC
            LIMIT $2
            """,
            status_filter.upper() if status_filter else None,
            limit,
        )
    return {
        "items": [
            {
                "id": r["id"],
                "league": r["league"],
                "home_team": r["home_team"],
                "away_team": r["away_team"],
                "kickoff_at": r["kickoff_at"].isoformat(),
                "status": r["status"],
                "home_goals": r["home_goals"],
                "away_goals": r["away_goals"],
            }
            for r in rows
        ]
    }


@router.post("/admin/matches/{match_id}/void")
async def admin_void_match(match_id: int, user=Depends(require_admin)) -> dict:
    _require_admin(user)
    pool = get_pool()
    async with pool.acquire() as conn:
        match = await matches_repo.get(conn, match_id)
    if match is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Match not found")
    closed = await markets_service.void_match(pool, match_id)
    refunded = await _settle_after_admin(pool, match_id)
    return {"match_id": match_id, "markets_closed": closed, "bets_refunded": refunded}


@router.post("/admin/matches/{match_id}/freeze")
async def admin_freeze_match(match_id: int, user=Depends(require_admin)) -> dict:
    _require_admin(user)
    pool = get_pool()
    async with pool.acquire() as conn:
        match = await matches_repo.get(conn, match_id)
    if match is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Match not found")
    closed = await markets_service.freeze_match_markets(pool, match_id)
    return {"match_id": match_id, "markets_closed": closed}


@router.post("/admin/matches/{match_id}/settle")
async def admin_settle_match(
    match_id: int, payload: ManualSettleRequest, user=Depends(require_admin)
) -> dict:
    _require_admin(user)
    pool = get_pool()
    async with pool.acquire() as conn:
        match = await matches_repo.get(conn, match_id)
        if match is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Match not found")
        await matches_repo.set_status(
            conn, match_id, "FINISHED", payload.home_goals, payload.away_goals
        )
    graded = await _settle_after_admin(pool, match_id)
    return {
        "match_id": match_id,
        "status": "FINISHED",
        "score": f"{payload.home_goals}-{payload.away_goals}",
        "bets_graded": graded,
    }


@router.get("/admin/users")
async def admin_users(
    user=Depends(require_admin), query: str | None = None, limit: int = 50
) -> dict:
    _require_admin(user)
    limit = max(1, min(limit, 200))
    term = (query or "").strip()
    pool = get_pool()
    async with pool.acquire() as conn:
        if term:
            as_id = int(term) if term.lstrip("-").isdigit() else None
            rows = await conn.fetch(
                """
                SELECT id, telegram_id, username, first_name, balance, is_banned,
                       role, created_at
                FROM users
                WHERE telegram_id = $1
                   OR username ILIKE $2
                   OR first_name ILIKE $2
                ORDER BY created_at DESC
                LIMIT $3
                """,
                as_id,
                f"%{term}%",
                limit,
            )
        else:
            rows = await conn.fetch(
                """
                SELECT id, telegram_id, username, first_name, balance, is_banned,
                       role, created_at
                FROM users
                ORDER BY created_at DESC
                LIMIT $1
                """,
                limit,
            )
    return {
        "items": [
            {
                "id": r["id"],
                "telegram_id": r["telegram_id"],
                "username": r["username"],
                "first_name": r["first_name"],
                "balance": _money(r["balance"]),
                "is_banned": r["is_banned"],
                "role": r["role"],
                # ``is_super`` marks permanent admins from ADMIN_IDS who cannot
                # be demoted from the console.
                "is_super": r["telegram_id"] in settings.admin_ids,
                "is_admin": r["telegram_id"] in settings.admin_ids or r["role"] == "admin",
                "created_at": r["created_at"].isoformat(),
            }
            for r in rows
        ]
    }


@router.post("/admin/users/{telegram_id}/adjust-balance")
async def admin_adjust_balance(
    telegram_id: int, payload: BalanceAdjustRequest, user=Depends(require_admin)
) -> dict:
    _require_admin(user)
    delta = to_money(payload.amount)
    if delta == 0:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Adjustment amount cannot be zero."
        )
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            account = await conn.fetchrow(
                "SELECT id, balance FROM users WHERE telegram_id = $1 FOR UPDATE",
                telegram_id,
            )
            if account is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
            new_balance = account["balance"] + delta
            if new_balance < 0:
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST,
                    "Adjustment would make the balance negative.",
                )
            entry_id = await ledger_repo.add_entry(
                conn,
                user_id=account["id"],
                entry_type="ADMIN_ADJUST",
                amount=delta,
                balance_after=new_balance,
                # A dashboard adjustment is an intentional, repeatable action, so
                # each one gets a fresh key (unlike idempotent worker credits).
                idempotency_key=f"admin-adjust:{secrets.token_hex(10)}",
                meta={"reason": payload.reason, "admin": user.get("telegram_id")},
            )
            if entry_id is None:
                raise HTTPException(status.HTTP_409_CONFLICT, "Duplicate adjustment ignored.")
            await users_repo.adjust_balance(conn, account["id"], delta)
    return {
        "telegram_id": telegram_id,
        "delta": _money(delta),
        "balance": _money(new_balance),
        "reason": payload.reason,
    }


@router.post("/admin/users/{telegram_id}/ban")
async def admin_set_ban(
    telegram_id: int, payload: BanRequest, user=Depends(require_admin)
) -> dict:
    _require_admin(user)
    pool = get_pool()
    async with pool.acquire() as conn:
        account = await users_repo.get_by_telegram_id(conn, telegram_id)
        if account is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
        await users_repo.set_banned(conn, account["id"], payload.banned)
    return {"telegram_id": telegram_id, "is_banned": payload.banned}


@router.post("/admin/users/{telegram_id}/role")
async def admin_set_role(
    telegram_id: int, payload: RoleRequest, user=Depends(require_admin)
) -> dict:
    """Grant or revoke the ``admin`` role for a user.

    IDs listed in ``ADMIN_IDS`` are permanent admins and cannot be changed here.
    """
    _require_admin(user)
    if telegram_id in settings.admin_ids:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "This user is a permanent administrator (listed in ADMIN_IDS).",
        )
    pool = get_pool()
    async with pool.acquire() as conn:
        account = await users_repo.get_by_telegram_id(conn, telegram_id)
        if account is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
        await users_repo.set_role(conn, telegram_id, payload.role)
    return {"telegram_id": telegram_id, "role": payload.role}


@router.get("/admin/provider")
async def admin_provider(user=Depends(require_admin)) -> dict:
    _require_admin(user)
    return await provider_health()


@router.get("/admin/payment")
async def admin_payment(user=Depends(require_admin)) -> dict:
    _require_admin(user)
    return await payment_verification.health()


@router.get("/admin/ledger-reconcile")
async def admin_reconcile(user=Depends(require_admin)) -> dict:
    _require_admin(user)
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await ledger_repo.reconcile(conn)
    return {
        "ok": not rows,
        "discrepancies": [
            {
                "user_id": r["id"],
                "telegram_id": r["telegram_id"],
                "balance": _money(r["balance"]),
                "ledger_sum": _money(r["ledger_sum"]),
            }
            for r in rows
        ],
    }


@router.get("/matches")
async def list_matches(page: int = 0) -> dict:
    cache_key = f"cache:matches:popular:{page}"
    cached = await cache.get_json(cache_key)
    if cached is not None:
        return cached
    pool = get_pool()
    async with pool.acquire() as conn:
        total = await matches_repo.count_upcoming(conn)
        rows = await matches_repo.list_upcoming(
            conn, limit=PAGE_SIZE, offset=page * PAGE_SIZE, popular_first=True
        )
    payload = {
        "total": total,
        "page": page,
        "page_size": PAGE_SIZE,
        "items": [
            {
                "id": r["id"],
                "league": r["league"],
                "home_team": r["home_team"],
                "away_team": r["away_team"],
                "kickoff_at": r["kickoff_at"].isoformat(),
            }
            for r in rows
        ],
    }
    await cache.set_json(cache_key, payload)
    return payload


@router.get("/leagues")
async def list_leagues() -> dict:
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT COALESCE(league, 'Football') AS league, count(*) AS match_count
            FROM matches
            WHERE status = 'UPCOMING' AND kickoff_at > now()
              AND EXISTS (
                  SELECT 1 FROM markets AS mk
                  WHERE mk.match_id = matches.id AND mk.is_open = true
              )
            GROUP BY COALESCE(league, 'Football')
            ORDER BY league
            """
        )
    return {
        "items": [
            {"name": row["league"], "match_count": row["match_count"]}
            for row in rows
        ]
    }


@router.get("/sports")
async def list_sports() -> dict:
    pool = get_pool()
    async with pool.acquire() as conn:
        soccer_count = await conn.fetchval(
            """
            SELECT count(*) FROM matches AS m
            WHERE m.status = 'UPCOMING' AND m.kickoff_at > now()
              AND EXISTS (
                  SELECT 1 FROM markets AS mk
                  WHERE mk.match_id = m.id AND mk.is_open = true
              )
            """
        )
    return {
        "items": [
            {"key": "soccer", "name": "Soccer", "enabled": True, "match_count": soccer_count},
            {"key": "basketball", "name": "Basketball", "enabled": False, "match_count": 0},
            {"key": "american-football", "name": "American Football", "enabled": False, "match_count": 0},
            {"key": "baseball", "name": "Baseball", "enabled": False, "match_count": 0},
            {"key": "boxing", "name": "Boxing", "enabled": False, "match_count": 0},
        ]
    }


@router.get("/matches/{match_id}/markets")
async def match_markets(match_id: int) -> dict:
    pool = get_pool()
    async with pool.acquire() as conn:
        match = await matches_repo.get(conn, match_id)
        if match is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Match not found")
        rows = await markets_repo.list_open_for_match(conn, match_id)
    grouped: dict[str, list[dict]] = {}
    for r in rows:
        grouped.setdefault(r["market_type"], []).append(
            {
                "id": r["id"],
                "selection_key": r["selection_key"],
                "line_value": _money(r["line_value"]) if r["line_value"] is not None else None,
                "odds": _money(r["odds"]),
            }
        )
    return {
        "match": {
            "id": match["id"],
            "league": match["league"],
            "home_team": match["home_team"],
            "away_team": match["away_team"],
            "kickoff_at": match["kickoff_at"].isoformat(),
            "status": match["status"],
        },
        "markets": grouped,
    }


@router.post("/bets")
async def place_bet(payload: BetRequest, user=Depends(current_user)) -> dict:
    pool = get_pool()
    result = await betting.place_bet(
        pool,
        user_id=user["id"],
        market_id=payload.market_id,
        stake=payload.stake,
        displayed_odds=payload.displayed_odds,
    )
    if not result.ok:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail={"code": result.reason, "message": result.message},
        )
    # Return the refreshed balance so the header updates instantly.
    async with pool.acquire() as conn:
        fresh = await conn.fetchval("SELECT balance FROM users WHERE id = $1", user["id"])
    return {
        "bet_id": result.bet_id,
        "stake": _money(result.stake),
        "locked_odds": _money(result.locked_odds),
        "potential_payout": _money(result.potential_payout),
        "balance": _money(fresh),
    }


@router.post("/bets/accumulator")
async def place_accumulator(
    payload: AccumulatorRequest, user=Depends(current_user)
) -> dict:
    pool = get_pool()
    legs = [(leg.market_id, leg.displayed_odds) for leg in payload.legs]
    result = await betting.place_accumulator(
        pool, user_id=user["id"], legs=legs, stake=payload.stake
    )
    if not result.ok:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail={"code": result.reason, "message": result.message},
        )
    async with pool.acquire() as conn:
        fresh = await conn.fetchval("SELECT balance FROM users WHERE id = $1", user["id"])
    return {
        "bet_id": result.bet_id,
        "stake": _money(result.stake),
        "locked_odds": _money(result.locked_odds),
        "potential_payout": _money(result.potential_payout),
        "balance": _money(fresh),
        "legs": len(legs),
    }


async def _pending_cashout_offer(conn, row) -> str | None:
    """Cashout offer (as a money string) for a PENDING ticket, else ``None``."""
    if row["status"] != "PENDING":
        return None
    if row["bet_type"] == "ACCUMULATOR":
        legs = await conn.fetch(
            """
            SELECT bl.leg_status, m.status AS match_status
            FROM bet_legs bl JOIN matches m ON m.id = bl.match_id
            WHERE bl.bet_id = $1
            """,
            row["id"],
        )
        offer = calculate_cashout_offer(
            stake=row["stake"],
            potential_payout=row["potential_payout"],
            leg_statuses=[lg["leg_status"] for lg in legs],
            match_statuses=[lg["match_status"] for lg in legs],
        )
    else:
        offer = calculate_cashout_offer(
            stake=row["stake"],
            potential_payout=row["potential_payout"],
            leg_statuses=["PENDING"],
            match_statuses=[row["match_status"] or "UPCOMING"],
        )
    return _money(offer) if offer is not None else None


@router.get("/bets")
async def my_bets(
    ticket_id: str | None = None, user=Depends(current_user)
) -> dict:
    pool = get_pool()
    bet_id = None
    if ticket_id is not None:
        ticket_value = ticket_id.strip().lstrip("#")
        try:
            bet_id = int(ticket_value)
        except ValueError:
            bet_id = -1
        if not -9_223_372_036_854_775_808 <= bet_id <= 9_223_372_036_854_775_807:
            bet_id = -1
    async with pool.acquire() as conn:
        rows = await bets_repo.list_for_user(
            conn,
            user["id"],
            limit=1 if ticket_id is not None else 30,
            bet_id=bet_id,
        )
        items = []
        for r in rows:
            is_accumulator = r["bet_type"] == "ACCUMULATOR"
            if is_accumulator:
                label = f"{r['leg_count']}-fold accumulator"
                selection = f"{r['leg_count']} selections"
            else:
                label = f"{r['home_team']} vs {r['away_team']}"
                selection = r["selection_key"]

            cashout_offer = await _pending_cashout_offer(conn, r)

            items.append(
                {
                    "id": r["id"],
                    "match": label,
                    "bet_type": r["bet_type"],
                    "legs": r["leg_count"],
                    "selection_key": selection,
                    "locked_odds": _money(r["locked_odds"]),
                    "stake": _money(r["stake"]),
                    "potential_payout": _money(r["potential_payout"]),
                    "bonus_pct": str(r.get("bonus_pct") or "0"),
                    "cashout_offer": cashout_offer,
                    "cashout_amount": _money(r["cashout_amount"]) if r.get("cashout_amount") else None,
                    "status": r["status"],
                    "created_at": r["created_at"].isoformat(),
                }
            )
    return {"items": items}


@router.get("/bets/{bet_id}")
async def bet_details(bet_id: int, user=Depends(current_user)) -> dict:
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await bets_repo.list_for_user(conn, user["id"], limit=1, bet_id=bet_id)
        if not rows:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Ticket not found")
        r = rows[0]
        is_accumulator = r["bet_type"] == "ACCUMULATOR"
        label = (
            f"{r['leg_count']}-fold accumulator"
            if is_accumulator
            else f"{r['home_team']} vs {r['away_team']}"
        )
        selections = []
        if is_accumulator:
            for lg in await bets_repo.get_legs_with_matches(conn, r["id"]):
                selections.append(
                    {
                        "match": f"{lg['home_team']} vs {lg['away_team']}",
                        "selection_key": lg["selection_key"],
                        "market_type": lg["market_type"],
                        "line_value": (
                            str(lg["line_value"]) if lg["line_value"] is not None else None
                        ),
                        "odds": _money(lg["locked_odds"]),
                        "status": lg["leg_status"],
                    }
                )
        cashout_offer = await _pending_cashout_offer(conn, r)

    return {
        "id": r["id"],
        "match": label,
        "bet_type": r["bet_type"],
        "legs": r["leg_count"],
        "locked_odds": _money(r["locked_odds"]),
        "stake": _money(r["stake"]),
        "potential_payout": _money(r["potential_payout"]),
        "bonus_pct": str(r.get("bonus_pct") or "0"),
        "cashout_offer": cashout_offer,
        "cashout_amount": _money(r["cashout_amount"]) if r.get("cashout_amount") else None,
        "status": r["status"],
        "created_at": r["created_at"].isoformat(),
        "selections": selections,
    }


@router.post("/bets/{bet_id}/cashout")
async def cashout_ticket(bet_id: int, user=Depends(current_user)) -> dict:
    pool = get_pool()
    result = await betting.cashout_bet(pool, user_id=user["id"], bet_id=bet_id)
    if not result.ok:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail={"code": result.reason, "message": result.message},
        )
    async with pool.acquire() as conn:
        fresh = await conn.fetchval("SELECT balance FROM users WHERE id = $1", user["id"])
    return {
        "bet_id": result.bet_id,
        "cashout_amount": _money(result.potential_payout),
        "balance": _money(fresh),
    }


@router.get("/profile/stats")
async def profile_stats(user=Depends(current_user)) -> dict:
    pool = get_pool()
    async with pool.acquire() as conn:
        counts = await conn.fetchrow(
            """
            SELECT count(*) AS total,
                   count(*) FILTER (WHERE status = 'WON') AS won,
                   count(*) FILTER (WHERE status = 'LOST') AS lost,
                   count(*) FILTER (WHERE status = 'VOID') AS void,
                   count(*) FILTER (WHERE status = 'PENDING') AS pending
            FROM bets WHERE user_id = $1
            """,
            user["id"],
        )
        money = await conn.fetchrow(
            """
            SELECT COALESCE(-SUM(amount) FILTER (WHERE entry_type = 'BET_STAKE'), 0) AS staked,
                   COALESCE(SUM(amount) FILTER (
                       WHERE entry_type IN ('BET_WIN', 'BET_VOID_REFUND')), 0) AS returned
            FROM ledger_entries WHERE user_id = $1
            """,
            user["id"],
        )
    won, lost = int(counts["won"]), int(counts["lost"])
    settled = won + lost
    staked, returned = to_money(money["staked"]), to_money(money["returned"])
    return {
        "total": int(counts["total"]),
        "won": won,
        "lost": lost,
        "void": int(counts["void"]),
        "pending": int(counts["pending"]),
        "settled": settled,
        "win_rate": round(won / settled * 100, 1) if settled else 0.0,
        "staked": _money(staked),
        "returned": _money(returned),
        "net": _money(returned - staked),
    }


@router.get("/leaderboard")
async def leaderboard() -> dict:
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT u.id, u.first_name, u.username, u.balance,
                   COALESCE((SELECT SUM(amount) FROM ledger_entries le
                             WHERE le.user_id = u.id AND le.entry_type = 'BET_WIN'), 0) AS winnings,
                   COALESCE((SELECT SUM(stake) FROM bets b WHERE b.user_id = u.id), 0) AS staked
            FROM users u
            ORDER BY winnings DESC, u.balance DESC
            LIMIT 10
            """
        )
    return {
        "items": [
            {
                "rank": index + 1,
                "name": row["first_name"] or "Player",
                "username": row["username"],
                "balance": _money(row["balance"]),
                "winnings": _money(row["winnings"]),
                "staked": _money(row["staked"]),
            }
            for index, row in enumerate(rows)
        ]
    }


@router.get("/live")
async def live_matches() -> dict:
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT * FROM matches
            WHERE status = 'LIVE'
            ORDER BY kickoff_at ASC
            LIMIT 50
            """
        )
    return {
        "items": [
            {
                "id": r["id"],
                "league": r["league"],
                "home_team": r["home_team"],
                "away_team": r["away_team"],
                "home_goals": r["home_goals"],
                "away_goals": r["away_goals"],
                "kickoff_at": r["kickoff_at"].isoformat(),
            }
            for r in rows
        ]
    }


@router.get("/ledger")
async def ledger(user=Depends(current_user)) -> dict:
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await ledger_repo.list_for_user(conn, user["id"], limit=30)
    return {
        "items": [
            {
                "entry_type": r["entry_type"],
                "amount": _money(r["amount"]),
                "balance_after": _money(r["balance_after"]),
                "created_at": r["created_at"].isoformat(),
            }
            for r in rows
        ]
    }


@router.post("/booking-codes")
async def create_booking_code(
    payload: BookingCodeCreate, user=Depends(current_user)
) -> dict:
    import json

    code = f"AB-{secrets.randbelow(90000) + 10000}"
    pool = get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO booking_codes (code, market_ids, created_by)
            VALUES ($1, $2::jsonb, $3)
            """,
            code,
            json.dumps(payload.market_ids),
            user["id"],
        )
    return {"code": code, "market_ids": payload.market_ids}


@router.get("/booking-codes/{code}")
async def load_booking_code(code: str) -> dict:
    import json

    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT market_ids FROM booking_codes WHERE code = $1", code.strip().upper()
        )
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Booking code not found.")
        market_ids = json.loads(row["market_ids"]) if isinstance(row["market_ids"], str) else row["market_ids"]
        picks = await conn.fetch(
            """
            SELECT mk.id, mk.market_type, mk.selection_key, mk.odds,
                   m.id AS match_id, m.home_team, m.away_team, m.league
            FROM markets mk
            JOIN matches m ON m.id = mk.match_id
            WHERE mk.id = ANY($1::bigint[]) AND mk.is_open = TRUE
            """,
            market_ids,
        )
    return {
        "code": code.strip().upper(),
        "picks": [
            {
                "id": p["id"],
                "market_type": p["market_type"],
                "selection_key": p["selection_key"],
                "odds": _money(p["odds"]),
                "match": {
                    "id": p["match_id"],
                    "home_team": p["home_team"],
                    "away_team": p["away_team"],
                    "league": p["league"],
                },
            }
            for p in picks
        ],
    }


@router.get("/promotions")
async def promotions() -> dict:
    return {
        "items": [
            {
                "id": "welcome-100",
                "badge": "NEW PLAYER",
                "title": "100% Welcome Bonus",
                "description": "Double your first Telebirr or CBE Birr deposit up to 5,000 ETB.",
                "code": "ABAY100",
            },
            {
                "id": "multi-boost",
                "badge": "ACCUMULATOR",
                "title": "Up to +60% Multi-Bet Win Bonus",
                "description": "Add 3+ selections to your slip to unlock automatic +5% to +60% extra winnings.",
                "code": "AUTO",
            },
            {
                "id": "weekly-cashback",
                "badge": "CASHBACK",
                "title": "10% Weekly Cashback",
                "description": "Get 10% of your weekly net sportsbook losses refunded every Monday.",
                "code": "CASHBACK10",
            },
            {
                "id": "cashout-live",
                "badge": "FEATURE",
                "title": "Instant Early Cashout",
                "description": "Lock in profits or cut losses early on single and multi-bet tickets.",
                "code": "CASHOUT",
            },
        ]
    }


@router.post("/games/aviator/play")
async def api_play_aviator(payload: AviatorPlayRequest, user=Depends(current_user)) -> dict:
    stake = to_money(payload.stake)
    if stake < settings.min_stake or stake > settings.max_stake:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Stake outside allowed limits.")
    crash_at = generate_aviator_crash_point()
    won = crash_at >= payload.cashout_at
    payout = to_money(stake * payload.cashout_at) if won else Decimal("0.00")
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            acc = await users_repo.lock_balance(conn, user["id"])
            if acc["balance"] < stake:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "Insufficient balance.")
            new_bal = await users_repo.adjust_balance(conn, user["id"], payout - stake)
            round_id = await conn.fetchval(
                """
                INSERT INTO game_rounds (user_id, game_type, stake, payout, multiplier, meta)
                VALUES ($1, 'AVIATOR', $2, $3, $4, $5::jsonb)
                RETURNING id
                """,
                user["id"], stake, payout, payload.cashout_at if won else Decimal("0"),
                f'{{"crash_at": "{crash_at}"}}',
            )
            await ledger_repo.add_entry(
                conn, user_id=user["id"], entry_type="GAME_STAKE",
                amount=-stake, balance_after=acc["balance"] - stake,
                idempotency_key=f"aviator:stake:{round_id}",
            )
            if payout > 0:
                await ledger_repo.add_entry(
                    conn, user_id=user["id"], entry_type="GAME_WIN",
                    amount=payout, balance_after=new_bal,
                    idempotency_key=f"aviator:win:{round_id}",
                )
    return {
        "won": won,
        "crash_at": f"{crash_at:.2f}",
        "cashout_at": f"{payload.cashout_at:.2f}",
        "stake": _money(stake),
        "payout": _money(payout),
        "balance": _money(new_bal),
    }


@router.get("/games/virtual/fixtures")
async def api_virtual_fixtures() -> dict:
    return {"items": generate_virtual_fixtures(6)}


@router.post("/games/virtual/play")
async def api_play_virtual(payload: VirtualPlayRequest, user=Depends(current_user)) -> dict:
    stake = to_money(payload.stake)
    if stake < settings.min_stake or stake > settings.max_stake:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Stake outside allowed limits.")
    hg, ag = simulate_virtual_match(payload.home_odds, payload.draw_odds, payload.away_odds)
    sel = payload.selection.upper()
    total_goals = hg + ag
    won = (
        (sel == "HOME" and hg > ag)
        or (sel == "DRAW" and hg == ag)
        or (sel == "AWAY" and ag > hg)
        or (sel == "OVER_2.5" and total_goals >= 3)
        or (sel == "UNDER_2.5" and total_goals <= 2)
        or (sel == "YES" and hg > 0 and ag > 0)
        or (sel == "NO" and (hg == 0 or ag == 0))
    )
    payout = to_money(stake * payload.odds) if won else Decimal("0.00")
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            acc = await users_repo.lock_balance(conn, user["id"])
            if acc["balance"] < stake:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "Insufficient balance.")
            new_bal = await users_repo.adjust_balance(conn, user["id"], payout - stake)
            round_id = await conn.fetchval(
                """
                INSERT INTO game_rounds (user_id, game_type, stake, payout, multiplier, meta)
                VALUES ($1, 'VIRTUAL_FOOTBALL', $2, $3, $4, $5::jsonb)
                RETURNING id
                """,
                user["id"], stake, payout, payload.odds if won else Decimal("0"),
                f'{{"score": "{hg}-{ag}", "selection": "{sel}"}}',
            )
            await ledger_repo.add_entry(
                conn, user_id=user["id"], entry_type="GAME_STAKE",
                amount=-stake, balance_after=acc["balance"] - stake,
                idempotency_key=f"virtual:stake:{round_id}",
            )
            if payout > 0:
                await ledger_repo.add_entry(
                    conn, user_id=user["id"], entry_type="GAME_WIN",
                    amount=payout, balance_after=new_bal,
                    idempotency_key=f"virtual:win:{round_id}",
                )
    return {
        "home_team": payload.home_team,
        "away_team": payload.away_team,
        "home_goals": hg,
        "away_goals": ag,
        "selection": sel,
        "won": won,
        "stake": _money(stake),
        "payout": _money(payout),
        "balance": _money(new_bal),
    }


@router.get("/jackpots")
async def list_jackpots() -> dict:
    pool = get_pool()
    async with pool.acquire() as conn:
        jps = await conn.fetch(
            "SELECT * FROM jackpots WHERE status = 'OPEN' ORDER BY prize_pool DESC"
        )
        items = []
        for jp in jps:
            ms = await conn.fetch(
                "SELECT * FROM jackpot_matches WHERE jackpot_id = $1 ORDER BY match_order ASC",
                jp["id"],
            )
            items.append(
                {
                    "id": jp["id"],
                    "slug": jp["slug"],
                    "title": jp["title"],
                    "prize_pool": _money(jp["prize_pool"]),
                    "ticket_cost": _money(jp["ticket_cost"]),
                    "closes_at": jp["closes_at"].isoformat(),
                    "matches": [
                        {
                            "id": m["id"],
                            "order": m["match_order"],
                            "league": m["league"],
                            "home_team": m["home_team"],
                            "away_team": m["away_team"],
                            "kickoff_at": m["kickoff_at"].isoformat(),
                        }
                        for m in ms
                    ],
                }
            )
    return {"items": items}


@router.post("/jackpots/{jackpot_id}/tickets", status_code=status.HTTP_201_CREATED)
async def buy_jackpot_ticket(
    jackpot_id: int, payload: JackpotTicketRequest, user=Depends(current_user)
) -> dict:
    import json

    if any(p not in {"1", "X", "2"} for p in payload.picks):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Each pick must be 1, X, or 2.")
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            jp = await conn.fetchrow(
                "SELECT * FROM jackpots WHERE id = $1 FOR UPDATE", jackpot_id
            )
            if jp is None or jp["status"] != "OPEN":
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Jackpot is not open.")
            match_count = await conn.fetchval(
                "SELECT count(*) FROM jackpot_matches WHERE jackpot_id = $1", jackpot_id
            )
            if len(payload.picks) != match_count:
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST,
                    f"Please select outcomes for all {match_count} matches.",
                )
            stake = to_money(jp["ticket_cost"])
            acc = await users_repo.lock_balance(conn, user["id"])
            if acc["balance"] < stake:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "Insufficient balance.")
            new_bal = await users_repo.adjust_balance(conn, user["id"], -stake)
            ticket_id = await conn.fetchval(
                """
                INSERT INTO jackpot_tickets (jackpot_id, user_id, picks, stake)
                VALUES ($1, $2, $3::jsonb, $4)
                RETURNING id
                """,
                jackpot_id, user["id"], json.dumps(payload.picks), stake,
            )
            await ledger_repo.add_entry(
                conn, user_id=user["id"], entry_type="JACKPOT_STAKE",
                amount=-stake, balance_after=new_bal,
                idempotency_key=f"jackpot:stake:{ticket_id}",
                meta={"jackpot_id": jackpot_id},
            )
    return {
        "ticket_id": ticket_id,
        "stake": _money(stake),
        "balance": _money(new_bal),
        "message": "Jackpot ticket placed!",
    }
