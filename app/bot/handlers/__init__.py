"""Router registration."""
from __future__ import annotations

from aiogram import Dispatcher

from app.bot.handlers import admin, bets, matches, start, wallet


def register_routers(dp: Dispatcher) -> None:
    dp.include_router(admin.router)
    dp.include_router(start.router)
    dp.include_router(matches.router)
    dp.include_router(bets.router)
    dp.include_router(wallet.router)
