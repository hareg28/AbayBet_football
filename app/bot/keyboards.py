"""Inline keyboard builders.

Everything is tap-driven: no free-typing required except an optional custom
stake amount.
"""
from __future__ import annotations

import asyncpg
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    WebAppInfo,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.bot import callbacks as cb
from app.config import settings


def contact_registration_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(
                    text="📱 Share Phone Number to Register",
                    request_contact=True,
                )
            ]
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def _webapp_button() -> InlineKeyboardButton | None:
    link = settings.miniapp_link
    if link:
        return InlineKeyboardButton(
            text="📱 Open AbayBet Mini App", web_app=WebAppInfo(url=link)
        )
    return None


def main_menu(is_admin: bool = False) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="⚽ Bet / ውርርድ", callback_data=cb.encode(cb.UPCOMING, 0))
    builder.button(text="🏆 Leagues", callback_data=cb.LEAGUES)
    builder.button(text="🧾 My Bets", callback_data=cb.MY_BETS)
    builder.button(text="👛 Wallet", callback_data=cb.WALLET)
    builder.button(text="📜 Rules", callback_data=cb.RULES)
    webapp = _webapp_button()
    if webapp:
        builder.row(webapp)
    builder.adjust(2, 2, 2)
    return builder.as_markup()


def matches_keyboard(
    rows: list[asyncpg.Record], page: int, total_pages: int
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for row in rows:
        builder.row(
            InlineKeyboardButton(
                text=f"{row['home_team']} vs {row['away_team']}",
                callback_data=cb.encode(cb.MATCH, row["id"]),
            )
        )
    nav = []
    if page > 0:
        nav.append(
            InlineKeyboardButton(
                text="⬅️ Prev", callback_data=cb.encode(cb.UPCOMING, page - 1)
            )
        )
    if page + 1 < total_pages:
        nav.append(
            InlineKeyboardButton(
                text="Next ➡️", callback_data=cb.encode(cb.UPCOMING, page + 1)
            )
        )
    if nav:
        builder.row(*nav)
    builder.row(InlineKeyboardButton(text="🏠 Menu", callback_data=cb.MENU))
    return builder.as_markup()


def leagues_keyboard(leagues: list[asyncpg.Record]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for idx, row in enumerate(leagues):
        builder.row(
            InlineKeyboardButton(
                text=f"{row['league']} ({row['match_count']})",
                callback_data=cb.encode(cb.LEAGUE, idx, 0),
            )
        )
    builder.row(InlineKeyboardButton(text="🏠 Menu", callback_data=cb.MENU))
    return builder.as_markup()


def league_matches_keyboard(
    rows: list[asyncpg.Record], league_idx: int, page: int, total_pages: int
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for row in rows:
        builder.row(
            InlineKeyboardButton(
                text=f"{row['home_team']} vs {row['away_team']}",
                callback_data=cb.encode(cb.MATCH, row["id"]),
            )
        )
    nav = []
    if page > 0:
        nav.append(
            InlineKeyboardButton(
                text="⬅️ Prev",
                callback_data=cb.encode(cb.LEAGUE, league_idx, page - 1),
            )
        )
    if page + 1 < total_pages:
        nav.append(
            InlineKeyboardButton(
                text="Next ➡️",
                callback_data=cb.encode(cb.LEAGUE, league_idx, page + 1),
            )
        )
    if nav:
        builder.row(*nav)
    builder.row(
        InlineKeyboardButton(text="⬅️ Leagues", callback_data=cb.LEAGUES),
        InlineKeyboardButton(text="🏠 Menu", callback_data=cb.MENU),
    )
    return builder.as_markup()


def market_types_keyboard(match_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(
            text="Match Winner (1X2)",
            callback_data=cb.encode(
                cb.MARKET_TYPE, match_id, cb.MARKET_TYPE_CODES["1X2"]
            ),
        )
    )
    builder.row(
        InlineKeyboardButton(
            text="Over / Under Goals",
            callback_data=cb.encode(
                cb.MARKET_TYPE, match_id, cb.MARKET_TYPE_CODES["OVER_UNDER"]
            ),
        )
    )
    builder.row(
        InlineKeyboardButton(
            text="Correct Score",
            callback_data=cb.encode(
                cb.MARKET_TYPE, match_id, cb.MARKET_TYPE_CODES["CORRECT_SCORE"]
            ),
        )
    )
    builder.row(
        InlineKeyboardButton(
            text="⬅️ Matches", callback_data=cb.encode(cb.UPCOMING, 0)
        ),
        InlineKeyboardButton(text="🏠 Menu", callback_data=cb.MENU),
    )
    return builder.as_markup()


def _selection_label(market_type: str, selection_key: str, odds: float) -> str:
    if market_type == "1X2":
        pretty = {"HOME": "Home", "DRAW": "Draw", "AWAY": "Away"}.get(
            selection_key, selection_key
        )
        return f"{pretty} {odds:.2f}"
    if market_type == "OVER_UNDER":
        side, _, line = selection_key.partition("_")
        return f"{side.title()} {line} · {odds:.2f}"
    return f"{selection_key} · {odds:.2f}"


def _market_button(m: asyncpg.Record) -> InlineKeyboardButton:
    return InlineKeyboardButton(
        text=_selection_label(m["market_type"], m["selection_key"], float(m["odds"])),
        callback_data=cb.encode(cb.MARKET, m["id"]),
    )


def outcomes_keyboard(markets: list[asyncpg.Record]) -> InlineKeyboardMarkup:
    """Explicit row layout: 1X2 in a row, O/U two-per-row, Correct Score in a
    3-column grid."""
    by_type: dict[str, list[asyncpg.Record]] = {}
    for m in markets:
        by_type.setdefault(m["market_type"], []).append(m)

    rows: list[list[InlineKeyboardButton]] = []

    one_x_two = by_type.get("1X2", [])
    if one_x_two:
        rows.append([_market_button(m) for m in one_x_two])

    for i in range(0, len(by_type.get("OVER_UNDER", [])), 2):
        rows.append([_market_button(m) for m in by_type["OVER_UNDER"][i : i + 2]])

    for i in range(0, len(by_type.get("CORRECT_SCORE", [])), 3):
        rows.append([_market_button(m) for m in by_type["CORRECT_SCORE"][i : i + 3]])

    rows.append([InlineKeyboardButton(text="🏠 Menu", callback_data=cb.MENU)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def stake_keyboard(market_id: int, quick: tuple[int, ...] = (10, 25, 50, 100)) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for amount in quick:
        builder.button(
            text=str(amount),
            callback_data=cb.encode(cb.STAKE, market_id, amount),
        )
    builder.adjust(4)
    builder.row(
        InlineKeyboardButton(
            text="✏️ Custom amount", callback_data=cb.encode(cb.CUSTOM_STAKE, market_id)
        )
    )
    builder.row(InlineKeyboardButton(text="❌ Cancel", callback_data=cb.CANCEL))
    return builder.as_markup()


def confirm_keyboard(market_id: int, stake: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="✅ Confirm Bet", callback_data=cb.encode(cb.CONFIRM, market_id, stake)
    )
    builder.button(text="❌ Cancel", callback_data=cb.CANCEL)
    builder.adjust(1)
    return builder.as_markup()
