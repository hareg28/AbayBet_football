"""Stake entry, confirmation slip and atomic bet placement."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.bot import callbacks as cb
from app.bot import keyboards
from app.bot.states import BetFlow
from app.config import settings
from app.db.pool import get_pool
from app.db.repositories import markets as markets_repo
from app.services import betting
from app.utils.money import fmt, to_money

router = Router(name="bets")


def _slip_text(
    home: str,
    away: str,
    label: str,
    stake: Decimal,
    odds: Decimal,
    potential: Decimal,
) -> str:
    sym = settings.currency_symbol
    return (
        f"<b>Bet slip</b>\n\n"
        f"Match: {home} vs {away}\n"
        f"Pick: <b>{label}</b>\n"
        f"Locked odds: <b>{odds}</b>\n"
        f"Stake: <b>{fmt(stake)} {sym}</b>\n"
        f"Potential return: <b>{fmt(potential)} {sym}</b>\n\n"
        "Confirm to place this bet."
    )


async def _show_slip(
    target: CallbackQuery | Message,
    state: FSMContext,
    market_id: int,
    stake: Decimal,
) -> None:
    pool = get_pool()
    async with pool.acquire() as conn:
        market = await markets_repo.get_with_match(conn, market_id)
    if market is None:
        text = "This market is no longer available."
        if isinstance(target, CallbackQuery) and target.message:
            await target.message.edit_text(text)
        else:
            await target.answer(text)
        return
    label = keyboards._selection_label(
        market["market_type"], market["selection_key"], float(market["odds"])
    )
    potential = to_money(stake * market["odds"])
    text = _slip_text(
        market["home_team"], market["away_team"], label, stake, market["odds"], potential
    )
    markup = keyboards.confirm_keyboard(market_id, str(stake))
    if isinstance(target, CallbackQuery) and target.message:
        await target.message.edit_text(text, reply_markup=markup)
    else:
        await target.answer(text, reply_markup=markup)


@router.callback_query(F.data.startswith(cb.STAKE + ":"))
async def quick_stake(query: CallbackQuery, state: FSMContext) -> None:
    _, parts = cb.parse(query.data)
    market_id, stake = int(parts[0]), to_money(parts[1])
    await _show_slip(query, state, market_id, stake)
    await query.answer()


@router.callback_query(F.data.startswith(cb.CUSTOM_STAKE + ":"))
async def custom_stake(query: CallbackQuery, state: FSMContext) -> None:
    if query.message is None:
        return
    _, parts = cb.parse(query.data)
    await state.set_state(BetFlow.choosing_stake)
    await state.update_data(market_id=int(parts[0]))
    await query.message.edit_text(
        "✏️ Type your stake amount as a number "
        f"(min {fmt(settings.min_stake)}, max {fmt(settings.max_stake)} {settings.currency_symbol}):",
        reply_markup=keyboards.stake_keyboard(int(parts[0])),
    )
    await query.answer()


@router.message(BetFlow.choosing_stake, F.text)
async def typed_stake(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    market_id = data.get("market_id")
    if market_id is None:
        await message.answer("Session expired — please start again.", reply_markup=keyboards.main_menu())
        await state.clear()
        return
    try:
        stake = to_money(Decimal(message.text.strip()))
    except (InvalidOperation, ValueError):
        await message.answer("Please enter a valid number, e.g. 25.")
        return
    if stake <= 0:
        await message.answer("Stake must be greater than zero.")
        return
    await _show_slip(message, state, int(market_id), stake)


@router.callback_query(F.data.startswith(cb.CONFIRM + ":"))
async def confirm_bet(query: CallbackQuery, state: FSMContext) -> None:
    if query.message is None or query.from_user is None:
        return
    _, parts = cb.parse(query.data)
    market_id, stake = int(parts[0]), to_money(parts[1])

    data = await state.get_data()
    displayed = Decimal(data["displayed_odds"]) if data.get("displayed_odds") else None

    pool = get_pool()
    async with pool.acquire() as conn:
        from app.db.repositories import users as users_repo

        user = await users_repo.get_by_telegram_id(conn, query.from_user.id)
    if user is None:
        await query.answer("Please /start first.", show_alert=True)
        return

    result = await betting.place_bet(
        pool,
        user_id=user["id"],
        market_id=market_id,
        stake=stake,
        displayed_odds=displayed,
    )

    if result.ok:
        await state.clear()
        sym = settings.currency_symbol
        await query.message.edit_text(
            f"✅ <b>Bet placed</b> #{result.bet_id}\n\n"
            f"Stake: <b>{fmt(result.stake)} {sym}</b>\n"
            f"Locked odds: <b>{result.locked_odds}</b>\n"
            f"Potential return: <b>{fmt(result.potential_payout)} {sym}</b>\n\n"
            "You'll be notified when it settles.",
            reply_markup=keyboards.main_menu(),
        )
        await query.answer("Bet placed!")
        return

    await query.answer(result.message or "Bet rejected.", show_alert=True)
    # If the slip is stale (odds moved / market closed) send the user back.
    if result.reason in {"MARKET_CLOSED", "MATCH_STARTED", "ODDS_CHANGED"}:
        await state.clear()
        await query.message.edit_text(
            f"⚠️ {result.message}\n\nSee <b>Upcoming Matches</b> for open markets.",
            reply_markup=keyboards.main_menu(),
        )


@router.callback_query(F.data == cb.CANCEL)
async def cancel_bet(query: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if query.message:
        await query.message.edit_text(
            "Cancelled. Choose an option below.",
            reply_markup=keyboards.main_menu(),
        )
    await query.answer()
