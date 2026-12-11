"""/start, /help, /rules and main-menu navigation."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, Message, ReplyKeyboardRemove

from app.bot import callbacks as cb
from app.bot import keyboards
from app.bot.filters import is_admin
from app.bot.handlers import matches
from app.config import settings
from app.db.pool import get_pool
from app.db.repositories import users as users_repo
from app.utils.money import fmt

router = Router(name="start")

RULES_TEXT = (
    "<b>House rules</b>\n\n"
    "• All markets settle on <b>90 minutes + injury time</b> (full time), "
    "excluding extra time and penalty shootouts.\n"
    "• <b>Match Winner (1X2)</b>: Home / Draw / Away on the full-time score.\n"
    "• <b>Over / Under</b>: wins if total goals are above/below the line. "
    "A whole-number line landing exactly is a <b>push</b> and the stake is refunded.\n"
    "• <b>Correct Score</b>: exact full-time score. If offered, <b>OTHER</b> wins on "
    "any unlisted scoreline.\n"
    "• Postponed or abandoned fixtures (not completed within 90') are "
    "<b>void</b> and all stakes are refunded.\n"
    "• Odds are locked at the moment you confirm; later line movement does not "
    "change an accepted ticket.\n"
    "• Bets are only accepted while the market is open (closes 1 minute before kickoff)."
)


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    if message.from_user is None:
        return
    pool = get_pool()
    async with pool.acquire() as conn:
        user = await users_repo.get_or_create(
            conn,
            telegram_id=message.from_user.id,
            username=message.from_user.username,
            first_name=message.from_user.first_name,
            starting_balance=settings.starting_balance,
        )
    if not user["phone_number"]:
        await message.answer(
            f"👋 Welcome to <b>AbayBet</b>{', ' + user['first_name'] if user['first_name'] else ''}!\n\n"
            "To register and unlock the <b>AbayBet Mini App</b>, please share your phone number using the button below.",
            reply_markup=keyboards.contact_registration_keyboard(),
        )
        return

    await message.answer(
        f"👋 Welcome back to <b>AbayBet</b>{', ' + user['first_name'] if user['first_name'] else ''}!\n\n"
        f"Balance: <b>{fmt(user['balance'])} {settings.currency_symbol}</b>\n"
        "Pick a market or open the AbayBet Mini App below.",
        reply_markup=keyboards.main_menu(await is_admin(message.from_user.id)),
    )


@router.message(F.contact)
async def handle_contact(message: Message) -> None:
    if message.from_user is None or message.contact is None:
        return
    if message.contact.user_id != message.from_user.id:
        await message.answer(
            "⚠️ Please share your <b>own</b> phone number using the button below.",
            reply_markup=keyboards.contact_registration_keyboard(),
        )
        return

    pool = get_pool()
    async with pool.acquire() as conn:
        user = await users_repo.get_or_create(
            conn,
            telegram_id=message.from_user.id,
            username=message.from_user.username,
            first_name=message.from_user.first_name,
            starting_balance=settings.starting_balance,
        )
        await users_repo.set_phone_number(
            conn, message.from_user.id, message.contact.phone_number
        )

    await message.answer(
        f"✅ <b>Registration complete!</b> ({message.contact.phone_number})\n"
        f"Balance: <b>{fmt(user['balance'])} {settings.currency_symbol}</b>",
        reply_markup=ReplyKeyboardRemove(),
    )
    await message.answer(
        "👇 Tap <b>Open AbayBet Mini App</b> to start betting:",
        reply_markup=keyboards.main_menu(await is_admin(message.from_user.id)),
    )
    # Show the known football leagues so the user can browse straight away.
    await matches.render_leagues(message, edit=False)


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(
        "Commands:\n"
        "/start — register & open the menu\n"
        "/matches — browse fixtures\n"
        "/mybets — your tickets\n"
        "/wallet — balance & ledger\n"
        "/rules — settlement terms",
        reply_markup=keyboards.main_menu(await is_admin(message.from_user.id)),
    )


@router.message(Command("rules"))
async def cmd_rules(message: Message) -> None:
    await message.answer(RULES_TEXT)


@router.callback_query(F.data == cb.MENU)
async def back_to_menu(query: CallbackQuery) -> None:
    if query.from_user is None or query.message is None:
        return
    await query.message.edit_text(
        "Main menu — choose an option below.",
        reply_markup=keyboards.main_menu(await is_admin(query.from_user.id)),
    )
    await query.answer()


@router.callback_query(F.data == cb.RULES)
async def show_rules(query: CallbackQuery) -> None:
    if query.message is None:
        return
    await query.message.edit_text(RULES_TEXT)
    await query.answer()
