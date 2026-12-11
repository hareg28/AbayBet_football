"""Telegram WebApp ``initData`` verification.

Telegram signs the payload handed to a Mini App with a key derived from the
bot token. We recompute the HMAC and reject anything that does not match so
``/api/*`` can never be called with a forged identity.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl

from fastapi import Header, HTTPException, status

from app.config import settings
from app.db.pool import get_pool
from app.db.repositories import users as users_repo

MAX_AGE_SECONDS = 24 * 60 * 60


def verify_init_data(init_data: str) -> dict:
    try:
        pairs = dict(parse_qsl(init_data, strict_parsing=True))
    except ValueError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Malformed initData") from exc

    received_hash = pairs.pop("hash", None)
    if not received_hash:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing initData hash")

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret_key = hmac.new(b"WebAppData", settings.bot_token.encode(), hashlib.sha256).digest()
    computed = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(computed, received_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid initData signature")

    auth_date = int(pairs.get("auth_date", "0"))
    if time.time() - auth_date > MAX_AGE_SECONDS:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "initData expired")

    user_raw = pairs.get("user")
    if not user_raw:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "initData has no user")
    return json.loads(user_raw)


async def current_user(
    x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
):
    """FastAPI dependency: resolve (and lazily create) the caller's account."""
    if not x_telegram_init_data:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing X-Telegram-Init-Data")
    tg_user = verify_init_data(x_telegram_init_data)
    pool = get_pool()
    async with pool.acquire() as conn:
        user = await users_repo.get_or_create(
            conn,
            telegram_id=int(tg_user["id"]),
            username=tg_user.get("username"),
            first_name=tg_user.get("first_name"),
            starting_balance=settings.starting_balance,
        )
    return user
