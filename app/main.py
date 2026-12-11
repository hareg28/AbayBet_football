"""Process entry point.

Boots a single asyncio process that runs:
  * the FastAPI server (Telegram webhook + Mini App API + static front-end),
  * the aiogram dispatcher (webhook or long-polling depending on config),
  * the APScheduler ingestion/settlement workers,
  * the throttled Telegram notification drain.
"""
from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.types import BotCommand, MenuButtonWebApp, Update, WebAppInfo
from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.bot.handlers import register_routers
from app.config import settings
from app.db.migrate import run_migrations
from app.db.pool import close_pool, init_pool
from app.db.redis import close_redis, init_redis
from app.services.monitoring import alert_admins
from app.services.notifications import NotificationService, set_notifier
from app.utils.logging import get_logger, setup_logging
from app.web.api import router as api_router
from app.workers import jobs
from app.workers.scheduler import build_scheduler

log = get_logger(__name__)

STATIC_DIR = Path(__file__).parent / "web" / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    log.info("starting (env=%s, provider=%s)", settings.env, settings.sports_provider)

    pool = await init_pool()
    await run_migrations(pool)
    await init_redis()

    storage = RedisStorage.from_url(settings.redis_url)
    bot = Bot(
        settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=storage)
    register_routers(dp)

    notifier = NotificationService(bot)
    set_notifier(notifier)

    app.state.bot = bot
    app.state.dp = dp
    app.state.notifier = notifier

    # Resolve the bot's t.me deep link so that "/" sends web visitors to the
    # bot, which then opens the Mini App through its menu button. Prefer the
    # configured BOT_USERNAME and fall back to asking Telegram (getMe).
    bot_url = settings.telegram_bot_url
    if not bot_url:
        try:
            me = await bot.get_me()
            if me.username:
                bot_url = f"https://t.me/{me.username}"
        except Exception:  # noqa: BLE001 - offline/fake token must not block boot
            log.warning("could not resolve bot username for the entry redirect", exc_info=True)
    app.state.bot_url = bot_url
    log.info("entry redirect target: %s", bot_url or "/app/")

    # Register the standard user command menu (equivalent to /setcommands).
    try:
        await bot.set_my_commands(
            [
                BotCommand(command="start", description="Register & open the menu"),
                BotCommand(command="matches", description="Browse fixtures"),
                BotCommand(command="mybets", description="Active & settled tickets"),
                BotCommand(command="wallet", description="Balance & ledger history"),
                BotCommand(command="rules", description="Settlement terms"),
            ]
        )
    except Exception:  # noqa: BLE001 - non-fatal if Telegram is unreachable at boot
        log.warning("could not register bot commands", exc_info=True)

    if settings.miniapp_link:
        try:
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(
                    text="Open App",
                    web_app=WebAppInfo(url=settings.miniapp_link),
                )
            )
        except Exception:  # noqa: BLE001 - non-fatal if Telegram is unreachable at boot
            log.warning("could not update the Mini App menu button", exc_info=True)

    # Start the notification drain and seed fixtures/odds once at boot.
    notifier_task = asyncio.create_task(notifier.run(), name="notifier")
    try:
        await jobs.sync_fixtures(pool)
    except Exception:  # noqa: BLE001 - a failed seed must not block startup
        log.exception("initial fixture sync failed")

    scheduler = build_scheduler(pool, notifier)
    scheduler.start()

    polling_task: asyncio.Task | None = None
    if settings.use_webhook:
        try:
            await bot.set_webhook(
                settings.webhook_url(),
                secret_token=settings.webhook_secret or None,
                drop_pending_updates=True,
            )
            log.info("webhook set to %s", settings.webhook_url())
        except Exception:  # noqa: BLE001 - a registration failure must not kill the web server
            log.exception(
                "failed to register webhook at %s — falling back to long polling",
                settings.webhook_url(),
            )
            # getUpdates refuses to run while a webhook is still registered, so
            # clear any previously-set webhook first. This also recovers from a
            # stale/incorrect webhook URL left by an earlier deployment.
            try:
                await bot.delete_webhook(drop_pending_updates=False)
            except Exception:  # noqa: BLE001 - best effort; polling will surface the real error
                log.warning("could not clear the existing webhook", exc_info=True)
            polling_task = asyncio.create_task(
                dp.start_polling(bot, handle_signals=False), name="polling"
            )
    else:
        log.info("WEBHOOK_BASE_URL not set — falling back to long polling")
        polling_task = asyncio.create_task(
            dp.start_polling(bot, handle_signals=False), name="polling"
        )

    try:
        yield
    finally:
        log.info("shutting down")
        scheduler.shutdown(wait=False)
        if polling_task is not None:
            await dp.stop_polling()
            polling_task.cancel()
        elif settings.use_webhook:
            await bot.delete_webhook(drop_pending_updates=False)
        notifier_task.cancel()
        await bot.session.close()
        await storage.close()
        await close_redis()
        await close_pool()


def create_app() -> FastAPI:
    app = FastAPI(title="AbayBet — Football Betting Platform", lifespan=lifespan)
    app.include_router(api_router)
    app.mount("/app", StaticFiles(directory=STATIC_DIR, html=True), name="miniapp")

    @app.get("/", include_in_schema=False)
    async def root(request: Request) -> RedirectResponse:
        # Send visitors to the Telegram bot first; the bot then opens the Mini App.
        return RedirectResponse(url=getattr(request.app.state, "bot_url", "") or "/app/")

    @app.get("/health", include_in_schema=False)
    async def health() -> dict:
        return {"status": "ok"}

    @app.get("/admin", include_in_schema=False)
    async def admin_dashboard() -> FileResponse:
        # Standalone operator console. It authenticates with either the
        # ADMIN_API_TOKEN shared secret or a Telegram Mini App session whose
        # owner is in ADMIN_IDS.
        return FileResponse(STATIC_DIR / "admin.html")

    @app.post(settings.webhook_path, include_in_schema=False)
    async def telegram_webhook(request: Request) -> Response:
        # Verify Telegram's secret token header if one is configured.
        if settings.webhook_secret:
            token = request.headers.get("X-Telegram-Bot-Api-Secret-Token")
            if token != settings.webhook_secret:
                return Response(status_code=403)
        bot: Bot = request.app.state.bot
        dp: Dispatcher = request.app.state.dp
        try:
            update = Update.model_validate(await request.json(), context={"bot": bot})
            await dp.feed_update(bot, update)
        except Exception as exc:  # noqa: BLE001 - never drop updates silently
            log.exception("error while handling update")
            await alert_admins(f"⚠️ <b>Webhook error</b>\n<pre>{str(exc)[:400]}</pre>")
        # Always 200 so Telegram does not storm us with retries.
        return Response(status_code=200)

    return app


app = create_app()


def main() -> None:
    # Render (and most PaaS) inject the port to bind via $PORT; default to 8000
    # for local/docker-compose runs.
    port = int(os.getenv("PORT", "8000"))
    uvicorn.run(app, host="0.0.0.0", port=port, log_level=settings.log_level.lower())


if __name__ == "__main__":
    main()
