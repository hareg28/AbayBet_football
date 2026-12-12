"""Admin control panel.

Every command is restricted to the ``ADMIN_IDS`` allowlist and any balance
change is written to ``ledger_entries`` as an ``ADMIN_ADJUST`` row, so manual
intervention is fully auditable.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardMarkup,
    Message,
)

from app.bot.filters import IsAdmin, is_admin
from app.config import settings
from app.db.pool import get_pool
from app.db.repositories import ledger as ledger_repo
from app.db.repositories import matches as matches_repo
from app.db.repositories import users as users_repo
from app.services import markets as markets_service
from app.services import wallet_review
from app.services.provider_health import provider_health
from app.services.notifications import get_notifier
from app.utils.logging import get_logger
from app.utils.money import fmt, to_money
from app.workers import jobs

log = get_logger(__name__)

router = Router(name="admin")
router.message.filter(IsAdmin())


def _args(command: CommandObject) -> list[str]:
    return (command.args or "").split()


@router.message(Command("void_match"))
async def void_match(message: Message, command: CommandObject) -> None:
    args = _args(command)
    if not args:
        await message.answer("Usage: /void_match <match_id>")
        return
    match_id = int(args[0])
    pool = get_pool()
    closed = await markets_service.void_match(pool, match_id)
    notifier = get_notifier()
    settled = 0
    if notifier is not None:
        settled = await jobs._settle_and_notify(pool, match_id, notifier)
    log.info("admin voided match=%s markets_closed=%s bets=%s", match_id, closed, settled)
    await message.answer(
        f"Match {match_id} voided. {closed} market(s) closed, {settled} bet(s) refunded."
    )


@router.message(Command("settle_manual"))
async def settle_manual(message: Message, command: CommandObject) -> None:
    args = _args(command)
    if len(args) != 3:
        await message.answer("Usage: /settle_manual <match_id> <home_goals> <away_goals>")
        return
    match_id, home, away = int(args[0]), int(args[1]), int(args[2])
    pool = get_pool()
    async with pool.acquire() as conn:
        await matches_repo.set_status(conn, match_id, "FINISHED", home, away)
    notifier = get_notifier()
    settled = 0
    if notifier is not None:
        settled = await jobs._settle_and_notify(pool, match_id, notifier)
    log.info("admin settled match=%s %s-%s bets=%s", match_id, home, away, settled)
    await message.answer(
        f"Match {match_id} settled as {home}-{away}. {settled} bet(s) graded."
    )


@router.message(Command("adjust_balance"))
async def adjust_balance(message: Message, command: CommandObject) -> None:
    args = _args(command)
    if len(args) < 3:
        await message.answer(
            "Usage: /adjust_balance <telegram_id> <amount> <reason>"
        )
        return
    telegram_id, amount_raw = int(args[0]), args[1]
    reason = " ".join(args[2:])
    try:
        delta = to_money(Decimal(amount_raw))
    except (InvalidOperation, ValueError):
        await message.answer("Amount must be a number, e.g. 100 or -50.")
        return

    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            user = await conn.fetchrow(
                "SELECT id, balance FROM users WHERE telegram_id = $1 FOR UPDATE",
                telegram_id,
            )
            if user is None:
                await message.answer("No user with that Telegram id.")
                return
            new_balance = user["balance"] + delta
            if new_balance < 0:
                await message.answer("Adjustment would make the balance negative.")
                return
            entry_id = await ledger_repo.add_entry(
                conn,
                user_id=user["id"],
                entry_type="ADMIN_ADJUST",
                amount=delta,
                balance_after=new_balance,
                idempotency_key=f"adjust:{user['id']}:{int(new_balance * 100)}:{reason[:32]}",
                meta={"reason": reason, "admin_id": message.from_user.id if message.from_user else None},
            )
            if entry_id is None:
                await message.answer("Duplicate adjustment ignored (idempotency key).")
                return
            await users_repo.adjust_balance(conn, user["id"], delta)
    await message.answer(
        f"Adjusted user {telegram_id} by {fmt(delta)} → new balance {fmt(new_balance)}.\n"
        f"Reason: {reason}"
    )


@router.message(Command("freeze_market"))
async def freeze_market(message: Message, command: CommandObject) -> None:
    args = _args(command)
    if not args:
        await message.answer("Usage: /freeze_market <match_id>")
        return
    match_id = int(args[0])
    pool = get_pool()
    closed = await markets_service.freeze_match_markets(pool, match_id)
    await message.answer(f"Froze {closed} market(s) on match {match_id}.")


@router.message(Command("reconcile"))
async def reconcile(message: Message) -> None:
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await ledger_repo.reconcile(conn)
    if not rows:
        await message.answer("✅ Ledger reconciles with all balances.")
        return
    lines = ["⚠️ <b>Ledger discrepancies</b>"]
    for row in rows:
        lines.append(
            f"user {row['id']} ({row['telegram_id']}): balance {row['balance']} "
            f"vs ledger {row['ledger_sum']}"
        )
    await message.answer("\n".join(lines))


@router.message(Command("providerstatus"))
async def provider_status(message: Message) -> None:
    result = await provider_health()
    icon = "✅" if result["status"] == "ok" else "🟡" if result["status"] == "mock" else "⚠️"
    await message.answer(
        f"{icon} <b>Sports odds provider</b>\n"
        f"Provider: <b>{result['provider']}</b>\n"
        f"Odds source: <b>{result.get('odds_source', result['provider'])}</b>\n"
        f"Status: <b>{result['status']}</b>\n"
        f"Fixtures found: <b>{result['fixtures']}</b>\n"
        f"Odds returned: <b>{result['odds_quotes']}</b>\n"
        f"{result['message']}"
    )


@router.callback_query(F.data.startswith(f"{wallet_review.CALLBACK_PREFIX}:"))
async def review_wallet_callback(callback: CallbackQuery) -> None:
    """Approve/reject a wallet request straight from the admin alert.

    The credit/refund runs through the same service the admin console uses, so
    the Telegram button and the web button can never diverge.
    """
    if callback.from_user is None or not await is_admin(callback.from_user.id):
        await callback.answer("Admins only.", show_alert=True)
        return

    try:
        _, raw_id, action = (callback.data or "").split(":", 2)
        request_id = int(raw_id)
    except ValueError:
        await callback.answer("Malformed request.", show_alert=True)
        return

    approve = action == wallet_review.APPROVE
    try:
        result = await wallet_review.review_wallet_request(
            request_id, approve=approve, reviewed_by=callback.from_user.id
        )
    except wallet_review.WalletReviewError as exc:
        await callback.answer(exc.message, show_alert=True)
        return

    verdict = "✅ Approved" if approve else "❌ Rejected"
    lines = [
        f"{verdict} — {result['type'].title()} request #{request_id}",
        f"Player: {result['player']}",
        f"Amount: {result['amount']} {settings.currency_symbol}",
    ]
    if result.get("balance") is not None:
        lines.append(f"New balance: {result['balance']} {settings.currency_symbol}")
    lines.append(f"Reviewed by {callback.from_user.full_name}")

    if callback.message is not None:
        try:
            await callback.message.edit_text(
                "\n".join(lines),
                # An empty keyboard removes the buttons now that the request is
                # decided, so the same alert cannot be actioned twice.
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[]),
            )
        except TelegramBadRequest:
            log.info("wallet request %s alert already updated", request_id)

    await callback.answer(verdict)
