"""/wallet and /mybets views."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from app.bot import callbacks as cb
from app.bot import keyboards
from app.config import settings
from app.db.pool import get_pool
from app.db.repositories import bets as bets_repo
from app.db.repositories import ledger as ledger_repo
from app.db.repositories import users as users_repo
from app.utils.money import fmt

router = Router(name="wallet")

_STATUS_EMOJI = {"PENDING": "⏳", "WON": "✅", "LOST": "❌", "VOID": "↩️"}
_ENTRY_LABEL = {
    "DEPOSIT": "Deposit",
    "WITHDRAWAL": "Withdrawal",
    "BET_STAKE": "Stake",
    "BET_WIN": "Win",
    "BET_VOID_REFUND": "Void refund",
    "ADMIN_ADJUST": "Adjustment",
}


async def _wallet_text(telegram_id: int) -> str:
    pool = get_pool()
    sym = settings.currency_symbol
    async with pool.acquire() as conn:
        user = await users_repo.get_by_telegram_id(conn, telegram_id)
        if user is None:
            return "Please /start to open a wallet."
        entries = await ledger_repo.list_for_user(conn, user["id"], limit=10)
    lines = [f"👛 <b>Wallet</b>\nBalance: <b>{fmt(user['balance'])} {sym}</b>\n", "<b>Recent activity</b>"]
    if not entries:
        lines.append("No transactions yet.")
    for entry in entries:
        label = _ENTRY_LABEL.get(entry["entry_type"], entry["entry_type"])
        lines.append(
            f"• {label}: <b>{'+' if entry['amount'] >= 0 else ''}{fmt(entry['amount'])} {sym}</b> "
            f"→ {fmt(entry['balance_after'])}"
        )
    return "\n".join(lines)


async def _mybets_text(telegram_id: int) -> str:
    pool = get_pool()
    sym = settings.currency_symbol
    async with pool.acquire() as conn:
        user = await users_repo.get_by_telegram_id(conn, telegram_id)
        if user is None:
            return "Please /start to see your bets."
        rows = await bets_repo.list_for_user(conn, user["id"], limit=15)
    if not rows:
        return "🧾 No bets yet. Browse <b>Upcoming Matches</b> to place one."
    lines = ["🧾 <b>My bets</b>"]
    for b in rows:
        emoji = _STATUS_EMOJI.get(b["status"], "")
        if b["bet_type"] == "ACCUMULATOR":
            label, selection = f"{b['leg_count']}-fold accumulator", f"{b['leg_count']} picks"
        else:
            label, selection = f"{b['home_team']} vs {b['away_team']}", b["selection_key"]
        lines.append(
            f"{emoji} #{b['id']} {label}\n"
            f"   {selection} @ {b['locked_odds']} · "
            f"stake {fmt(b['stake'])} {sym} · {b['status']}"
        )
    return "\n".join(lines)


@router.message(Command("wallet"))
async def cmd_wallet(message: Message) -> None:
    if message.from_user is None:
        return
    await message.answer(await _wallet_text(message.from_user.id))


@router.callback_query(F.data == cb.WALLET)
async def cb_wallet(query: CallbackQuery) -> None:
    if query.from_user is None or query.message is None:
        return
    await query.message.edit_text(await _wallet_text(query.from_user.id))
    await query.answer()


@router.message(Command("mybets"))
async def cmd_mybets(message: Message) -> None:
    if message.from_user is None:
        return
    await message.answer(await _mybets_text(message.from_user.id))


@router.callback_query(F.data == cb.MY_BETS)
async def cb_mybets(query: CallbackQuery) -> None:
    if query.from_user is None or query.message is None:
        return
    await query.message.edit_text(await _mybets_text(query.from_user.id))
    await query.answer()
