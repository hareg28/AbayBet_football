"""FSM states for the conversational bet flow."""
from __future__ import annotations

from aiogram.fsm.state import State, StatesGroup


class BetFlow(StatesGroup):
    choosing_stake = State()  # awaiting a quick-pick or custom stake amount
