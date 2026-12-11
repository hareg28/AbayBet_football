"""Match browser, market-type and outcome selection."""
from __future__ import annotations

import math

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.bot import callbacks as cb
from app.bot import formatting, keyboards
from app.bot.states import BetFlow
from app.db.pool import get_pool
from app.db.repositories import markets as markets_repo
from app.db.repositories import matches as matches_repo

router = Router(name="matches")

PAGE_SIZE = 6

_POPULAR_LEAGUES = (
    "ethiopian premier league", "uefa champions league", "england - premier league",
    "premier league", "spain - la liga", "la liga", "italy - serie a", "serie a",
    "germany - bundesliga", "bundesliga", "france - ligue 1", "ligue 1",
)


def _order_popular_leagues(leagues):
    """Put familiar competitions first while keeping all available leagues."""
    def rank(row):
        name = str(row["league"]).lower()
        popularity = next(
            (i for i, key in enumerate(_POPULAR_LEAGUES) if key in name),
            len(_POPULAR_LEAGUES),
        )
        return popularity, name

    return sorted(leagues, key=rank)


async def _render_upcoming(message: Message, page: int) -> None:
    pool = get_pool()
    async with pool.acquire() as conn:
        total = await matches_repo.count_upcoming(conn)
        rows = await matches_repo.list_upcoming(conn, limit=PAGE_SIZE, offset=page * PAGE_SIZE)
    if not rows:
        await message.edit_text(
            "No upcoming matches right now. Check back soon.",
            reply_markup=keyboards.main_menu(),
        )
        return
    total_pages = max(1, math.ceil(total / PAGE_SIZE))
    lines = ["<b>Upcoming matches</b>", formatting.pager_footer(page, total_pages), ""]
    for row in rows:
        lines.append(
            f"• <b>{row['home_team']} vs {row['away_team']}</b>\n"
            f"   {row['league']} · {formatting.kickoff_str(row['kickoff_at'])}"
        )
    await message.edit_text(
        "\n".join(lines),
        reply_markup=keyboards.matches_keyboard(rows, page, total_pages),
    )


@router.message(Command("matches"))
async def cmd_matches(message: Message) -> None:
    sent = await message.answer("⏳ Loading fixtures…")
    await _render_upcoming(sent, 0)


@router.callback_query(F.data.startswith(cb.UPCOMING + ":"))
async def page_upcoming(query: CallbackQuery) -> None:
    if query.message is None:
        return
    _, parts = cb.parse(query.data)
    await _render_upcoming(query.message, int(parts[0]))
    await query.answer()


@router.callback_query(F.data.startswith(cb.MATCH + ":"))
async def choose_market_type(query: CallbackQuery) -> None:
    if query.message is None:
        return
    _, parts = cb.parse(query.data)
    match_id = int(parts[0])
    pool = get_pool()
    async with pool.acquire() as conn:
        match = await matches_repo.get(conn, match_id)
    if match is None:
        await query.answer("Match not found.", show_alert=True)
        return
    await query.message.edit_text(
        f"<b>{match['home_team']} vs {match['away_team']}</b>\n"
        f"{match['league']} · {formatting.kickoff_str(match['kickoff_at'])}\n\n"
        "Select a market:",
        reply_markup=keyboards.market_types_keyboard(match_id),
    )
    await query.answer()


@router.callback_query(F.data.startswith(cb.MARKET_TYPE + ":"))
async def show_outcomes(query: CallbackQuery) -> None:
    if query.message is None:
        return
    _, parts = cb.parse(query.data)
    match_id = int(parts[0])
    market_type = cb.CODE_TO_MARKET_TYPE.get(parts[1])
    if market_type is None:
        await query.answer("Unknown market.", show_alert=True)
        return
    pool = get_pool()
    async with pool.acquire() as conn:
        markets = [
            m
            for m in await markets_repo.list_open_for_match(conn, match_id)
            if m["market_type"] == market_type
        ]
    if not markets:
        await query.answer("No open outcomes for this market.", show_alert=True)
        return
    await query.message.edit_text(
        f"<b>{market_type.replace('_', ' ').title()}</b>\nChoose an outcome:",
        reply_markup=keyboards.outcomes_keyboard(markets),
    )
    await query.answer()


@router.callback_query(F.data.startswith(cb.MARKET + ":"))
async def choose_outcome(query: CallbackQuery, state: FSMContext) -> None:
    if query.message is None:
        return
    _, parts = cb.parse(query.data)
    market_id = int(parts[0])
    pool = get_pool()
    async with pool.acquire() as conn:
        market = await markets_repo.get_with_match(conn, market_id)
    if market is None or not market["is_open"]:
        await query.answer("This market is closed.", show_alert=True)
        return

    # Remember the odds the user is looking at so Confirm can detect drift.
    await state.set_state(BetFlow.choosing_stake)
    await state.update_data(market_id=market_id, displayed_odds=str(market["odds"]))

    label = keyboards._selection_label(
        market["market_type"], market["selection_key"], float(market["odds"])
    )
    await query.message.edit_text(
        f"<b>{market['home_team']} vs {market['away_team']}</b>\n"
        f"Pick: <b>{label}</b>\n\n"
        "Enter a stake (tap a quick amount or type a custom number):",
        reply_markup=keyboards.stake_keyboard(market_id),
    )
    await query.answer()


async def render_leagues(message: Message, *, edit: bool = True) -> None:
    """Show the known football leagues with their upcoming match counts.

    ``edit=True`` updates an inline-menu message in place; ``edit=False`` sends a
    fresh message (used right after registration).
    """
    pool = get_pool()
    async with pool.acquire() as conn:
        leagues = _order_popular_leagues(await matches_repo.list_leagues(conn))
    if not leagues:
        text = "No leagues with upcoming matches right now. Check back soon."
        markup = keyboards.main_menu()
    else:
        text = (
            "<b>⚽ Football leagues</b>\n\n"
            "Tap a league to browse its upcoming fixtures:"
        )
        markup = keyboards.leagues_keyboard(leagues)
    if edit:
        await message.edit_text(text, reply_markup=markup)
    else:
        await message.answer(text, reply_markup=markup)


@router.callback_query(F.data == cb.LEAGUES)
async def show_leagues(query: CallbackQuery) -> None:
    if query.message is None:
        return
    await render_leagues(query.message)
    await query.answer()


@router.callback_query(F.data.startswith(cb.LEAGUE + ":"))
async def show_league_matches(query: CallbackQuery) -> None:
    if query.message is None:
        return
    _, parts = cb.parse(query.data)
    idx = int(parts[0])
    page = int(parts[1]) if len(parts) > 1 else 0
    pool = get_pool()
    async with pool.acquire() as conn:
        leagues = _order_popular_leagues(await matches_repo.list_leagues(conn))
        if not 0 <= idx < len(leagues):
            await query.answer("That league is no longer available.", show_alert=True)
            return
        league = leagues[idx]["league"]
        total = await matches_repo.count_in_league(conn, league)
        rows = await matches_repo.list_upcoming_in_league(
            conn, league, limit=PAGE_SIZE, offset=page * PAGE_SIZE
        )
    if not rows:
        await query.answer("No upcoming matches in this league.", show_alert=True)
        return
    total_pages = max(1, math.ceil(total / PAGE_SIZE))
    lines = [f"<b>{league}</b>", formatting.pager_footer(page, total_pages), ""]
    for row in rows:
        lines.append(
            f"• <b>{row['home_team']} vs {row['away_team']}</b>\n"
            f"   {formatting.kickoff_str(row['kickoff_at'])}"
        )
    await query.message.edit_text(
        "\n".join(lines),
        reply_markup=keyboards.league_matches_keyboard(rows, idx, page, total_pages),
    )
    await query.answer()
