"""Admin allowlist check."""
from __future__ import annotations

from aiogram.filters import BaseFilter
from aiogram.types import CallbackQuery, Message

from app.config import settings
from app.db.pool import get_pool


async def is_admin(user_id: int | None) -> bool:
    """True when the Telegram ID is in ``ADMIN_IDS`` or has the DB admin role."""
    if user_id is None:
        return False
    if user_id in settings.admin_ids:
        return True
    pool = get_pool()
    async with pool.acquire() as conn:
        role = await conn.fetchval(
            "SELECT role FROM users WHERE telegram_id = $1", user_id
        )
    return role == "admin"


class IsAdmin(BaseFilter):
    async def __call__(self, event: Message | CallbackQuery) -> bool:
        return await is_admin(event.from_user.id if event.from_user else None)
