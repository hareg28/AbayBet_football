"""Dev-only mock API + static server for the Telegram Mini App.

The real process (``app/main.py``) hard-requires PostgreSQL and Redis at boot.
This script lets you run and click through the entire Mini App UI when those
services are not available: it serves the static front-end and implements the
``/api/*`` contract (``app/web/api.py``) against an in-memory store, reusing the
real :class:`MockProvider` so fixtures/odds match the normal offline feed.

This is a development convenience only. It is NOT the production server — there
is no persistence, no ledger integrity, and no Telegram authentication.

Usage:
    python scripts/dev_server.py
    # open http://localhost:8000/ — "/" sends you to the Telegram bot when
    # BOT_USERNAME is set, otherwise straight to the Mini App at /app/.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs

ROOT = Path(__file__).resolve().parents[1]
# Use the dependency bundle that ships with this workspace, then the project root.
sys.path.insert(0, str(ROOT / ".deps"))
sys.path.insert(0, str(ROOT))

# Provide harmless defaults only when no .env file exists (so .env values are never shadowed).
if not (ROOT / ".env").exists():
    os.environ.setdefault("BOT_TOKEN", "0:dev")
    os.environ.setdefault("DATABASE_URL", "postgresql://betting:betting@localhost:5432/betting")
    os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
    os.environ.setdefault("SPORTS_PROVIDER", "mock")
    os.environ.setdefault("ENV", "development")

from fastapi import FastAPI, HTTPException, Request, status  # noqa: E402
from fastapi.responses import FileResponse, RedirectResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

from app.services.abaybet import (  # noqa: E402
    VIRTUAL_TEAMS,
    apply_accumulator_bonus,
    calculate_cashout_offer,
    generate_aviator_crash_point,
    generate_virtual_fixtures,
    simulate_virtual_match,
)
from app.services.provider_health import provider_health  # noqa: E402
from app.config import settings  # noqa: E402
from app.sports import get_odds_provider, get_provider  # noqa: E402
from app.sports.mock_provider import MockProvider  # noqa: E402
from app.sports.provider import FixtureDTO  # noqa: E402

STATIC_DIR = ROOT / "app" / "web" / "static"
CURRENCY = "ETB"
STARTING_BALANCE = Decimal("1000.00")


def _money(value) -> str:
    return f"{Decimal(value):.2f}"


_POPULAR_COUNTRY_NAMES = (
    "ethiopia", "england", "spain", "italy", "germany", "france", "portugal",
    "netherlands", "brazil", "argentina", "belgium", "turkey", "saudi arabia",
    "united states", "usa", "mexico", "japan",
)


def _popular_country_rank(league: str) -> int:
    normalized = (league or "").casefold()
    for rank, country in enumerate(_POPULAR_COUNTRY_NAMES):
        if country in normalized:
            return rank
    if "uefa" in normalized or "europe" in normalized:
        return len(_POPULAR_COUNTRY_NAMES)
    if "caf" in normalized:
        return len(_POPULAR_COUNTRY_NAMES) + 1
    return len(_POPULAR_COUNTRY_NAMES) + 2


# --------------------------------------------------------------------------- #
# In-memory store
# --------------------------------------------------------------------------- #
class Store:
    def __init__(self) -> None:
        self.balance = STARTING_BALANCE
        self.matches: dict[int, dict] = {}
        self.markets: dict[int, dict] = {}
        self.bets: list[dict] = []
        self.ledger: list[dict] = []
        self.requests: list[dict] = []
        self.booking_codes: dict[str, list[int]] = {}
        self.jackpots: list[dict] = []
        self.jackpot_tickets: list[dict] = []
        self.registration_path = ROOT / ".dev_registered_users.json"
        try:
            saved = json.loads(self.registration_path.read_text(encoding="utf-8"))
            self.registered_telegram_ids = {int(user_id) for user_id in saved}
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            self.registered_telegram_ids: set[int] = set()
        self.deposit_refs: set[str] = set()
        self.role = "player"
        self._match_ids = itertools.count(1)
        self._market_ids = itertools.count(1)
        self._bet_ids = itertools.count(1)
        self._request_ids = itertools.count(1)
        self._ticket_ids = itertools.count(1)

    def mark_registered(self, telegram_id: int) -> None:
        self.registered_telegram_ids.add(telegram_id)
        temp_path = self.registration_path.with_suffix(".tmp")
        temp_path.write_text(
            json.dumps(sorted(self.registered_telegram_ids)), encoding="utf-8"
        )
        temp_path.replace(self.registration_path)

    def add_markets(self, match_id: int, quotes) -> None:
        for q in quotes:
            mid = next(self._market_ids)
            self.markets[mid] = {
                "id": mid,
                "match_id": match_id,
                "market_type": q.market_type,
                "selection_key": q.selection_key,
                "line_value": q.line_value,
                "odds": Decimal(q.odds),
            }

    # -- helpers ------------------------------------------------------------
    def upcoming(self) -> list[dict]:
        rows = [
            m for m in self.matches.values()
            if m["status"] == "UPCOMING" and m["kickoff_at"] > datetime.now(timezone.utc)
        ]
        return sorted(
            rows,
            key=lambda m: (_popular_country_rank(m["league"]), m["kickoff_at"]),
        )

    def live(self) -> list[dict]:
        return sorted(
            (m for m in self.matches.values() if m["status"] == "LIVE"),
            key=lambda m: m["kickoff_at"],
        )

    def markets_for(self, match_id: int) -> dict[str, list[dict]]:
        grouped: dict[str, list[dict]] = {}
        for m in sorted(self.markets.values(), key=lambda x: x["id"]):
            if m["match_id"] != match_id:
                continue
            grouped.setdefault(m["market_type"], []).append(
                {
                    "id": m["id"],
                    "selection_key": m["selection_key"],
                    "line_value": _money(m["line_value"]) if m["line_value"] is not None else None,
                    "odds": _money(m["odds"]),
                }
            )
        return grouped


store = Store()


async def seed_store() -> None:
    provider = get_provider()
    try:
        fixtures = await provider.upcoming_fixtures(within_hours=72)
        if not fixtures:
            print("[dev_server] sports provider returned 0 fixtures; using MockProvider fallback")
            provider = MockProvider()
            fixtures = await provider.upcoming_fixtures(within_hours=96)
    except Exception as exc:  # noqa: BLE001
        print(f"[dev_server] sports provider failed ({exc}); falling back to MockProvider")
        provider = MockProvider()
        fixtures = await provider.upcoming_fixtures(within_hours=96)

    live_fixtures = not isinstance(provider, MockProvider)
    odds_provider = get_odds_provider() if live_fixtures else provider
    if live_fixtures:
        print(f"[dev_server] live fixture provider: {settings.sports_provider}; odds provider: {settings.sports_provider if odds_provider is provider else 'sportsgameodds'}")
    else:
        print("[dev_server] displaying mock fixtures and mock odds")

    # Keep dev sync bounded so one startup does not consume an API quota.
    for fx in fixtures[:25]:
        mid = next(store._match_ids)
        store.matches[mid] = {
            "id": mid, "league": fx.league, "home_team": fx.home_team,
            "away_team": fx.away_team, "kickoff_at": fx.kickoff_at,
            "status": "UPCOMING", "home_goals": None, "away_goals": None,
        }
        try:
            quotes = await odds_provider.odds_for(fx)
        except Exception as exc:  # noqa: BLE001
            print(f"[dev_server] odds request failed for {fx.home_team} vs {fx.away_team}: {exc}")
            quotes = []
        if not quotes and odds_provider is not provider:
            try:
                quotes = await provider.odds_for(fx)
            except Exception as exc:  # noqa: BLE001
                print(f"[dev_server] fixture provider odds failed for {fx.home_team} vs {fx.away_team}: {exc}")
        if not quotes and not live_fixtures:
            quotes = await MockProvider().odds_for(fx)
        if quotes:
            store.add_markets(mid, quotes)
        elif live_fixtures:
            print(f"[dev_server] no live odds available for {fx.home_team} vs {fx.away_team}")

    now = datetime.now(timezone.utc)
    for league, home, away, hg, ag, mins in (
        ("Ethiopian Premier League", "Saint George", "Ethiopia Bunna", 2, 1, 64),
        ("Premier League", "Northgate United", "Harbour City", 1, 1, 42),
        ("La Liga", "Summit Town", "Granite Rangers", 0, 0, 28),
        ("Serie A", "Ironclad AFC", "Valley Wolves", 1, 3, 77),
    ):
        fx = FixtureDTO(
            external_fixture_id=f"live-{home}", league=league,
            home_team=home, away_team=away, kickoff_at=now - timedelta(minutes=mins),
        )
        mid = next(store._match_ids)
        store.matches[mid] = {
            "id": mid, "league": league, "home_team": home, "away_team": away,
            "kickoff_at": now - timedelta(minutes=mins), "status": "LIVE",
            "home_goals": hg, "away_goals": ag, "minute": mins,
        }
        store.add_markets(mid, await provider.odds_for(fx))

    # Seed HuluSport Weekly Mega 13 & Daily 8 Jackpots.
    mega_matches = []
    for i in range(13):
        t1 = VIRTUAL_TEAMS[(i * 2) % len(VIRTUAL_TEAMS)][0]
        t2 = VIRTUAL_TEAMS[(i * 2 + 1) % len(VIRTUAL_TEAMS)][0]
        mega_matches.append({
            "id": i + 1, "order": i + 1, "league": "Ethiopian Premier League" if i < 5 else "European Mix",
            "home_team": t1, "away_team": t2,
            "kickoff_at": (now + timedelta(hours=12 + i * 2)).isoformat(),
        })
    daily_matches = mega_matches[:8]
    store.jackpots = [
        {
            "id": 1, "slug": "mega-13", "title": "AbayBet Mega 13 Jackpot",
            "prize_pool": "2500000.00", "ticket_cost": "20.00",
            "closes_at": (now + timedelta(hours=12)).isoformat(),
            "matches": mega_matches,
        },
        {
            "id": 2, "slug": "daily-8", "title": "Daily 8 Mini Jackpot",
            "prize_pool": "250000.00", "ticket_cost": "10.00",
            "closes_at": (now + timedelta(hours=6)).isoformat(),
            "matches": daily_matches,
        },
    ]

    store.ledger.append(
        {
            "entry_type": "DEPOSIT",
            "amount": STARTING_BALANCE,
            "balance_after": STARTING_BALANCE,
            "created_at": now,
        }
    )


# --------------------------------------------------------------------------- #
# Request models
# --------------------------------------------------------------------------- #
class BetRequest(BaseModel):
    market_id: int
    stake: Decimal = Field(gt=0)
    displayed_odds: Decimal | None = None


class AccumulatorLeg(BaseModel):
    market_id: int
    displayed_odds: Decimal | None = None


class AccumulatorRequest(BaseModel):
    legs: list[AccumulatorLeg] = Field(min_length=2, max_length=10)
    stake: Decimal = Field(gt=0)


class DepositRequest(BaseModel):
    amount: Decimal = Field(gt=0)
    payment_method: str = "TELEBIRR"
    account_ref: str | None = None
    payment_ref: str | None = None
    note: str | None = None


class WithdrawalRequest(BaseModel):
    amount: Decimal = Field(gt=0)
    payment_method: str = "TELEBIRR"
    account_ref: str = Field(min_length=4, max_length=64)


class BookingCodeCreate(BaseModel):
    market_ids: list[int] = Field(min_length=1, max_length=20)


class AviatorPlayRequest(BaseModel):
    stake: Decimal = Field(gt=0)
    cashout_at: Decimal = Field(ge=Decimal("1.01"), le=Decimal("100.00"))


class VirtualPlayRequest(BaseModel):
    stake: Decimal = Field(gt=0)
    selection: str
    odds: Decimal = Field(gt=1)
    home_odds: float = 2.10
    draw_odds: float = 3.20
    away_odds: float = 3.10
    home_team: str = "Saint George"
    away_team: str = "Ethiopia Bunna"


class JackpotTicketRequest(BaseModel):
    picks: list[str] = Field(min_length=8, max_length=13)


class WalletRequestReview(BaseModel):
    approve: bool
    note: str | None = Field(default=None, max_length=240)


class DevBalanceAdjust(BaseModel):
    amount: Decimal
    reason: str = Field(min_length=1, max_length=120)


class DevBanRequest(BaseModel):
    banned: bool = True


class DevRoleRequest(BaseModel):
    role: str


class DevSettleRequest(BaseModel):
    home_goals: int = Field(ge=0, le=99)
    away_goals: int = Field(ge=0, le=99)


def _debit(stake: Decimal, entry_type: str, meta: dict) -> None:
    if stake > store.balance:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail={"code": "INSUFFICIENT_FUNDS", "message": "Not enough virtual points."},
        )
    store.balance -= stake
    store.ledger.insert(
        0,
        {
            "entry_type": entry_type,
            "amount": -stake,
            "balance_after": store.balance,
            "created_at": datetime.now(timezone.utc),
            "meta": meta,
        },
    )


# --------------------------------------------------------------------------- #
# App
# --------------------------------------------------------------------------- #
def _build_dev_bot():
    """Start in-memory aiogram polling in dev mode when a real BOT_TOKEN is set."""
    if not settings.bot_token or settings.bot_token == "0:dev":
        return None, None
    from aiogram import Bot, Dispatcher, F, Router
    from aiogram.client.default import DefaultBotProperties
    from aiogram.enums import ParseMode
    from aiogram.filters import Command, CommandStart
    from aiogram.fsm.storage.memory import MemoryStorage
    from aiogram.types import (
        InlineKeyboardButton,
        InlineKeyboardMarkup,
        KeyboardButton,
        Message,
        MenuButtonWebApp,
        ReplyKeyboardMarkup,
        ReplyKeyboardRemove,
        WebAppInfo,
    )

    bot = Bot(settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage())
    r = Router(name="dev_start")

    def _contact_kb() -> ReplyKeyboardMarkup:
        return ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="📱 Share Phone Number to Register", request_contact=True)]],
            resize_keyboard=True,
            one_time_keyboard=True,
        )

    def _miniapp_kb() -> InlineKeyboardMarkup | None:
        if not settings.miniapp_url:
            return None
        return InlineKeyboardMarkup(
            inline_keyboard=[[
                InlineKeyboardButton(
                    text="📱 Open AbayBet Mini App",
                    web_app=WebAppInfo(url=settings.miniapp_url),
                )
            ]]
        )

    @r.message(CommandStart())
    async def dev_start(message: Message) -> None:
        if message.from_user is None:
            return
        registered = message.from_user.id in store.registered_telegram_ids
        name = f", {message.from_user.first_name}" if message.from_user.first_name else ""
        if not registered:
            await message.answer(
                f"👋 Welcome to <b>AbayBet</b>{name}!\n\n"
                "To register and unlock the <b>AbayBet Mini App</b>, please share your phone number using the button below.",
                reply_markup=_contact_kb(),
            )
            return
        await message.answer(
            f"👋 Welcome back to <b>AbayBet</b>{name}!\n"
            f"Balance: <b>{_money(store.balance)} {CURRENCY}</b>",
            reply_markup=_miniapp_kb(),
        )

    @r.message(Command("providerstatus"))
    async def dev_provider_status(message: Message) -> None:
        result = await provider_health()
        icon = "✅" if result["status"] == "ok" else "🟡" if result["status"] == "mock" else "⚠️"
        await message.answer(
            f"{icon} <b>Sports odds provider</b>\n"
            f"Provider: <b>{result['provider']}</b>\n"
            f"Odds source: <b>{result.get('odds_source', result['provider'])}</b>\n"
            f"Status: <b>{result['status']}</b>\n"
            f"Fixtures found: <b>{result['fixtures']}</b>\n"
            f"Odds returned: <b>{result['odds_quotes']}</b>\n"
            f"{result['message']}"
        )

    @r.message(F.contact)
    async def dev_contact(message: Message) -> None:
        if message.from_user is None or message.contact is None:
            return
        if message.contact.user_id != message.from_user.id:
            await message.answer(
                "⚠️ Please share your <b>own</b> phone number using the button below.",
                reply_markup=_contact_kb(),
            )
            return
        store.mark_registered(message.from_user.id)
        await message.answer(
            f"✅ <b>Registration complete!</b> ({message.contact.phone_number})\n"
            f"Balance: <b>{_money(store.balance)} {CURRENCY}</b>",
            reply_markup=ReplyKeyboardRemove(),
        )
        kb = _miniapp_kb()
        if kb:
            await message.answer("👇 Tap below to open <b>AbayBet</b>:", reply_markup=kb)

    dp.include_router(r)
    return bot, dp


def create_app() -> FastAPI:
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        bot, dp = _build_dev_bot()
        polling_task = None
        _app.state.bot_url = settings.telegram_bot_url
        if bot is not None and dp is not None:
            if not _app.state.bot_url:
                try:
                    me = await asyncio.wait_for(bot.get_me(), timeout=10)
                    if me.username:
                        _app.state.bot_url = f"https://t.me/{me.username}"
                except Exception as exc:  # noqa: BLE001 - keep local preview available
                    print(f"  [dev_server] Bot username lookup skipped: {exc}")
            try:
                await asyncio.wait_for(
                    bot.delete_webhook(drop_pending_updates=False), timeout=10
                )
            except Exception as exc:  # noqa: BLE001
                print(f"  [dev_server] Webhook cleanup skipped: {exc}")
            if settings.miniapp_url:
                from aiogram.types import MenuButtonWebApp, WebAppInfo
                try:
                    await asyncio.wait_for(
                        bot.set_chat_menu_button(
                            menu_button=MenuButtonWebApp(
                                text="Open App",
                                web_app=WebAppInfo(url=settings.miniapp_url),
                            )
                        ),
                        timeout=10,
                    )
                except Exception as exc:  # noqa: BLE001
                    print(f"  [dev_server] Mini App menu update skipped: {exc}")
            polling_task = asyncio.create_task(
                dp.start_polling(bot, handle_signals=False), name="dev_bot_polling"
            )
            print("  Telegram Bot polling active → @AbayBetbot")
        async def _auto_refresh_loop() -> None:
            while True:
                await asyncio.sleep(60)
                for m in store.matches.values():
                    if m["status"] == "LIVE":
                        m["minute"] = min(90, int(m.get("minute", 45)) + 1)

        refresh_task = asyncio.create_task(_auto_refresh_loop(), name="dev_refresh")
        try:
            yield
        finally:
            refresh_task.cancel()
            if polling_task is not None and dp is not None:
                await dp.stop_polling()
                polling_task.cancel()
            if bot is not None:
                await bot.session.close()

    api = FastAPI(title="Mini App dev mock API", lifespan=lifespan)

    @api.get("/api/me")
    async def me(request: Request) -> dict:
        # This mock server skips Telegram signature verification, but can still
        # show the current Telegram tester in the Mini App profile.
        raw_user = parse_qs(
            request.headers.get("X-Telegram-Init-Data", "")
        ).get("user", [""])[0]
        try:
            telegram_user = json.loads(raw_user) if raw_user else {}
        except json.JSONDecodeError:
            telegram_user = {}
        return {
            "telegram_id": telegram_user.get("id", 100000001),
            "first_name": telegram_user.get("first_name", "Dev Player"),
            "username": telegram_user.get("username", "dev_player"),
            "balance": _money(store.balance),
            "currency": CURRENCY,
            "is_banned": False,
            "is_admin": (
                telegram_user.get("id", 100000001) in settings.admin_ids
                or store.role == "admin"
            ),
        }

    @api.get("/api/wallet")
    async def wallet() -> dict:
        deposits = sum(
            (e["amount"] for e in store.ledger if e["entry_type"] == "DEPOSIT"), Decimal("0")
        )
        winnings = sum(
            (e["amount"] for e in store.ledger if e["entry_type"] == "BET_WIN"), Decimal("0")
        )
        withdrawable = store.balance - deposits
        if withdrawable < Decimal("0"):
            withdrawable = Decimal("0")
        return {
            "balance": _money(store.balance),
            "currency": CURRENCY,
            "min_withdrawal": _money(settings.min_withdrawal),
            "balances": {
                "available": _money(store.balance),
                "withdrawable": _money(withdrawable),
                "deposits": _money(deposits),
                "winnings": _money(winnings),
                "bonuses": _money(Decimal("0")),
            },
            "requests": [
                {
                    "id": r["id"],
                    "type": r["type"],
                    "amount": _money(r["amount"]),
                    "status": r["status"],
                    "note": r["note"],
                    "created_at": r["created_at"].isoformat(),
                    "reviewed_at": None,
                }
                for r in store.requests
            ],
        }

    @api.get("/api/wallet/deposit-info")
    async def deposit_info() -> dict:
        methods = []
        for method, label in (
            ("TELEBIRR", "Telebirr"),
            ("CBE_BIRR", "CBE / CBE Birr"),
        ):
            account, name = settings.receiver_for(method)
            methods.append(
                {
                    "method": method,
                    "label": label,
                    "account": account,
                    "name": name,
                    "configured": bool(account),
                }
            )
        return {
            "currency": CURRENCY,
            "min_amount": _money(settings.min_deposit),
            "max_amount": _money(settings.max_deposit_request),
            "auto_verify": False,
            "methods": methods,
        }

    @api.post("/api/wallet/deposit-requests", status_code=status.HTTP_201_CREATED)
    async def create_deposit_request(payload: DepositRequest) -> dict:
        rid = next(store._request_ids)
        if payload.amount < settings.min_deposit:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                f"Minimum deposit is {settings.min_deposit} {CURRENCY}.",
            )
        method = payload.payment_method.upper()
        if method not in {"TELEBIRR", "CBE_BIRR"}:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "Only Telebirr and CBE (CBE Birr) are supported.",
            )
        reference = (payload.payment_ref or "").strip()
        if len(reference) < 4:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "Enter the transaction reference from your payment confirmation SMS.",
            )
        if reference.lower() in store.deposit_refs:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "This transaction reference has already been used.",
            )
        # In dev mode, auto-verify and credit instant Telebirr/CBE Birr deposits.
        store.deposit_refs.add(reference.lower())
        store.balance += payload.amount
        store.ledger.insert(
            0,
            {
                "entry_type": "DEPOSIT",
                "amount": payload.amount,
                "balance_after": store.balance,
                "created_at": datetime.now(timezone.utc),
                "meta": {"payment_method": method, "payment_ref": reference},
            },
        )
        store.requests.insert(
            0,
            {
                "id": rid, "type": "DEPOSIT", "amount": payload.amount,
                "status": "APPROVED", "payment_method": method, "payment_ref": reference,
                "note": payload.note or f"{method} {payload.account_ref or ''}".strip(),
                "created_at": datetime.now(timezone.utc),
            },
        )
        return {
            "id": rid,
            "amount": _money(payload.amount),
            "status": "APPROVED",
            "payment_method": method,
            "balance": _money(store.balance),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "message": (
                f"Development simulation credited {_money(payload.amount)} "
                f"{CURRENCY}; no bank receipt was verified."
            ),
        }

    @api.post("/api/wallet/withdrawal-requests", status_code=status.HTTP_201_CREATED)
    async def request_withdrawal(payload: WithdrawalRequest) -> dict:
        if payload.amount < settings.min_withdrawal:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                f"Minimum withdrawal is {settings.min_withdrawal} {CURRENCY}.",
            )
        if payload.amount > store.balance:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "Withdrawal amount exceeds your available balance.",
            )
        deposits = sum(
            (e["amount"] for e in store.ledger if e["entry_type"] == "DEPOSIT"), Decimal("0")
        )
        withdrawable = store.balance - deposits
        if withdrawable < Decimal("0"):
            withdrawable = Decimal("0")
        if withdrawable < payload.amount:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                f"Deposited funds cannot be withdrawn. Withdrawable amount: "
                f"{_money(withdrawable)} {CURRENCY}.",
            )
        method = payload.payment_method.upper()
        if method not in {"TELEBIRR", "CBE_BIRR"}:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "Only Telebirr and CBE (CBE Birr) are supported.",
            )
        _debit(payload.amount, "WITHDRAWAL", {"payment_method": method, "account_ref": payload.account_ref})
        rid = next(store._request_ids)
        store.requests.insert(
            0,
            {
                "id": rid, "type": "WITHDRAWAL", "amount": payload.amount,
                "status": "PENDING", "payment_method": method,
                "note": f"To {method} ({payload.account_ref})",
                "created_at": datetime.now(timezone.utc),
            },
        )
        return {
            "id": rid,
            "amount": _money(payload.amount),
            "status": "PENDING",
            "payment_method": method,
            "balance": _money(store.balance),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "message": f"Withdrawal to {method.replace('_', ' ')} ({payload.account_ref}) submitted!",
        }

    @api.get("/api/matches")
    async def list_matches(page: int = 0) -> dict:
        rows = store.upcoming()
        size = 20
        page_rows = rows[page * size:(page + 1) * size]
        return {
            "total": len(rows),
            "page": page,
            "page_size": size,
            "items": [
                {
                    "id": m["id"],
                    "league": m["league"],
                    "home_team": m["home_team"],
                    "away_team": m["away_team"],
                    "kickoff_at": m["kickoff_at"].isoformat(),
                }
                for m in page_rows
            ],
        }

    @api.get("/api/leagues")
    async def list_leagues() -> dict:
        counts: dict[str, int] = {}
        for m in store.upcoming():
            counts[m["league"] or "Football"] = counts.get(m["league"] or "Football", 0) + 1
        return {
            "items": [
                {"name": name, "match_count": count}
                for name, count in sorted(counts.items())
            ]
        }

    @api.get("/api/sports")
    async def list_sports() -> dict:
        return {
            "items": [
                {"key": "soccer", "name": "Soccer", "enabled": True,
                 "match_count": len(store.upcoming())},
                {"key": "basketball", "name": "Basketball", "enabled": False, "match_count": 0},
                {"key": "american-football", "name": "American Football", "enabled": False, "match_count": 0},
                {"key": "baseball", "name": "Baseball", "enabled": False, "match_count": 0},
                {"key": "boxing", "name": "Boxing", "enabled": False, "match_count": 0},
            ]
        }

    @api.get("/api/matches/{match_id}/markets")
    async def match_markets(match_id: int) -> dict:
        match = store.matches.get(match_id)
        if match is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Match not found")
        return {
            "match": {
                "id": match["id"],
                "league": match["league"],
                "home_team": match["home_team"],
                "away_team": match["away_team"],
                "kickoff_at": match["kickoff_at"].isoformat(),
                "status": match["status"],
            },
            "markets": store.markets_for(match_id),
        }

    def _place_single(payload: BetRequest) -> dict:
        market = store.markets.get(payload.market_id)
        if market is None:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail={"code": "MARKET_CLOSED", "message": "That market is not available."},
            )
        odds = Decimal(payload.displayed_odds) if payload.displayed_odds else market["odds"]
        stake = Decimal(payload.stake)
        _debit(stake, "BET_STAKE", {"market_id": payload.market_id})
        bet_id = next(store._bet_ids)
        single_match = store.matches.get(market["match_id"], {})
        store.bets.insert(
            0,
            {
                "id": bet_id, "bet_type": "SINGLE", "match_id": market["match_id"],
                "selection_key": market["selection_key"], "legs": 1,
                "locked_odds": odds, "stake": stake,
                "potential_payout": stake * odds, "status": "PENDING",
                "created_at": datetime.now(timezone.utc),
                "picks": [{
                    "match": f"{single_match.get('home_team', 'Match')} vs {single_match.get('away_team', '')}",
                    "selection_key": market["selection_key"],
                    "market_type": market["market_type"],
                    "line_value": _money(market["line_value"]) if market["line_value"] is not None else None,
                    "odds": _money(odds),
                    "status": "PENDING",
                }],
            },
        )
        return {
            "bet_id": bet_id,
            "stake": _money(stake),
            "locked_odds": _money(odds),
            "potential_payout": _money((stake * odds).quantize(Decimal("0.01"))),
            "balance": _money(store.balance),
        }

    @api.post("/api/bets")
    async def place_bet(payload: BetRequest) -> dict:
        return _place_single(payload)

    @api.post("/api/bets/accumulator")
    async def place_accumulator(payload: AccumulatorRequest) -> dict:
        stakes = [store.markets.get(leg.market_id) for leg in payload.legs]
        if any(m is None for m in stakes):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail={"code": "MARKET_CLOSED", "message": "A pick is no longer available."},
            )
        match_ids = [m["match_id"] for m in stakes]
        if len(set(match_ids)) != len(match_ids):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail={"code": "SAME_MATCH",
                        "message": "Each pick must come from a different match."},
            )
        combined = Decimal("1.00")
        for leg, market in zip(payload.legs, stakes):
            combined *= Decimal(leg.displayed_odds) if leg.displayed_odds else market["odds"]
        stake = Decimal(payload.stake)
        _, bonus_pct, potential = apply_accumulator_bonus(
            stake, combined, len(payload.legs)
        )
        _debit(stake, "BET_STAKE", {"legs": len(payload.legs)})
        bet_id = next(store._bet_ids)
        picks = []
        for leg, market in zip(payload.legs, stakes):
            match = store.matches.get(market["match_id"], {})
            picks.append({
                "match": f"{match.get('home_team', 'Match')} vs {match.get('away_team', '')}",
                "selection_key": market["selection_key"],
                "market_type": market["market_type"],
                "line_value": _money(market["line_value"]) if market["line_value"] is not None else None,
                "odds": _money(Decimal(leg.displayed_odds) if leg.displayed_odds else market["odds"]),
                "status": "PENDING",
            })
        store.bets.insert(
            0,
            {
                "id": bet_id, "bet_type": "ACCUMULATOR", "match_id": None,
                "selection_key": f"{len(payload.legs)} selections",
                "legs": len(payload.legs), "locked_odds": combined, "stake": stake,
                "potential_payout": potential, "bonus_pct": bonus_pct,
                "status": "PENDING",
                "created_at": datetime.now(timezone.utc),
                "picks": picks,
            },
        )
        return {
            "bet_id": bet_id,
            "stake": _money(stake),
            "locked_odds": _money(combined),
            "potential_payout": _money(potential),
            "bonus_pct": str(bonus_pct),
            "balance": _money(store.balance),
            "legs": len(payload.legs),
        }

    @api.get("/api/bets")
    async def my_bets(ticket_id: str | None = None) -> dict:
        items = []
        if ticket_id is None:
            bets_to_show = store.bets[:30]
        else:
            normalized_id = ticket_id.strip().lstrip("#")
            bets_to_show = [b for b in store.bets if str(b["id"]) == normalized_id]
        for b in bets_to_show:
            if b["bet_type"] == "ACCUMULATOR":
                label = f"{b['legs']}-fold accumulator"
                selection = f"{b['legs']} selections"
            else:
                match = store.matches.get(b["match_id"], {})
                label = f"{match.get('home_team', 'Match')} vs {match.get('away_team', '')}"
                selection = b["selection_key"]
            offer = None
            if b["status"] == "PENDING":
                off = calculate_cashout_offer(
                    stake=b["stake"],
                    potential_payout=b["potential_payout"],
                    leg_statuses=["PENDING"] * b["legs"],
                    match_statuses=["UPCOMING"] * b["legs"],
                )
                if off is not None:
                    offer = _money(off)
            items.append(
                {
                    "id": b["id"], "match": label, "bet_type": b["bet_type"],
                    "legs": b["legs"], "selection_key": selection,
                    "locked_odds": _money(b["locked_odds"]), "stake": _money(b["stake"]),
                    "potential_payout": _money(b["potential_payout"]),
                    "bonus_pct": str(b.get("bonus_pct", "0")),
                    "cashout_offer": offer,
                    "cashout_amount": _money(b["cashout_amount"]) if b.get("cashout_amount") else None,
                    "status": b["status"], "created_at": b["created_at"].isoformat(),
                }
            )
        return {"items": items}

    @api.get("/api/bets/{bet_id}")
    async def bet_details(bet_id: int) -> dict:
        b = next((x for x in store.bets if x["id"] == bet_id), None)
        if b is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Ticket not found.")
        if b["bet_type"] == "ACCUMULATOR":
            label = f"{b['legs']}-fold accumulator"
            selections = b.get("picks", [])
        else:
            match = store.matches.get(b["match_id"], {})
            label = f"{match.get('home_team', 'Match')} vs {match.get('away_team', '')}"
            selections = b.get("picks", [])
        offer = None
        if b["status"] == "PENDING":
            off = calculate_cashout_offer(
                stake=b["stake"],
                potential_payout=b["potential_payout"],
                leg_statuses=["PENDING"] * b["legs"],
                match_statuses=["UPCOMING"] * b["legs"],
            )
            if off is not None:
                offer = _money(off)
        return {
            "id": b["id"], "match": label, "bet_type": b["bet_type"],
            "legs": b["legs"], "locked_odds": _money(b["locked_odds"]),
            "stake": _money(b["stake"]), "potential_payout": _money(b["potential_payout"]),
            "bonus_pct": str(b.get("bonus_pct", "0")), "cashout_offer": offer,
            "cashout_amount": _money(b["cashout_amount"]) if b.get("cashout_amount") else None,
            "status": b["status"], "created_at": b["created_at"].isoformat(),
            "selections": selections,
        }

    @api.post("/api/bets/{bet_id}/cashout")
    async def cashout_bet_endpoint(bet_id: int) -> dict:
        target = next((b for b in store.bets if b["id"] == bet_id), None)
        if target is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Ticket not found.")
        if target["status"] != "PENDING":
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Ticket already settled.")
        offer = calculate_cashout_offer(
            stake=target["stake"],
            potential_payout=target["potential_payout"],
            leg_statuses=["PENDING"] * target["legs"],
            match_statuses=["UPCOMING"] * target["legs"],
        )
        if offer is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Cashout unavailable.")
        target["status"] = "CASHOUT"
        target["cashout_amount"] = offer
        store.balance += offer
        store.ledger.insert(
            0,
            {
                "entry_type": "CASHOUT",
                "amount": offer,
                "balance_after": store.balance,
                "created_at": datetime.now(timezone.utc),
                "meta": {"bet_id": bet_id},
            },
        )
        return {
            "bet_id": bet_id,
            "cashout_amount": _money(offer),
            "balance": _money(store.balance),
        }

    @api.get("/api/profile/stats")
    async def profile_stats() -> dict:
        won = sum(1 for b in store.bets if b["status"] == "WON")
        lost = sum(1 for b in store.bets if b["status"] == "LOST")
        settled = won + lost
        staked = sum(
            (-e["amount"] for e in store.ledger if e["entry_type"] == "BET_STAKE"), Decimal("0")
        )
        returned = sum(
            (e["amount"] for e in store.ledger
             if e["entry_type"] in ("BET_WIN", "BET_VOID_REFUND")), Decimal("0")
        )
        return {
            "total": len(store.bets),
            "won": won, "lost": lost,
            "void": sum(1 for b in store.bets if b["status"] == "VOID"),
            "pending": sum(1 for b in store.bets if b["status"] == "PENDING"),
            "settled": settled,
            "win_rate": round(won / settled * 100, 1) if settled else 0.0,
            "staked": _money(staked),
            "returned": _money(returned),
            "net": _money(returned - staked),
        }

    @api.get("/api/leaderboard")
    async def leaderboard() -> dict:
        players = [
            {"name": "Dev Player", "username": "dev_player", "balance": store.balance,
             "winnings": Decimal("0.00"), "staked": Decimal("0.00")},
            {"name": "Selam T.", "username": "selam", "balance": Decimal("4820.00"),
             "winnings": Decimal("3910.00"), "staked": Decimal("6200.00")},
            {"name": "Marcus R.", "username": "marcus", "balance": Decimal("3110.50"),
             "winnings": Decimal("2745.00"), "staked": Decimal("5100.00")},
            {"name": "Aya K.", "username": "ayak", "balance": Decimal("2050.00"),
             "winnings": Decimal("1980.00"), "staked": Decimal("4300.00")},
            {"name": "Bekele G.", "username": "bekele", "balance": Decimal("1440.00"),
             "winnings": Decimal("1120.00"), "staked": Decimal("3600.00")},
        ]
        players.sort(key=lambda p: p["winnings"], reverse=True)
        return {
            "items": [
                {
                    "rank": i + 1, "name": p["name"], "username": p["username"],
                    "balance": _money(p["balance"]), "winnings": _money(p["winnings"]),
                    "staked": _money(p["staked"]),
                }
                for i, p in enumerate(players)
            ]
        }

    @api.get("/api/live")
    async def live_matches() -> dict:
        return {
            "items": [
                {
                    "id": m["id"], "league": m["league"], "home_team": m["home_team"],
                    "away_team": m["away_team"], "home_goals": m["home_goals"],
                    "away_goals": m["away_goals"], "minute": m.get("minute", 45),
                    "kickoff_at": m["kickoff_at"].isoformat(),
                }
                for m in store.live()
            ]
        }

    @api.get("/api/ledger")
    async def ledger() -> dict:
        return {
            "items": [
                {
                    "entry_type": e["entry_type"], "amount": _money(e["amount"]),
                    "balance_after": _money(e["balance_after"]),
                    "created_at": e["created_at"].isoformat(),
                }
                for e in store.ledger[:30]
            ]
        }

    @api.post("/api/booking-codes")
    async def create_booking_code(payload: BookingCodeCreate) -> dict:
        import secrets
        code = f"AB-{secrets.randbelow(90000) + 10000}"
        store.booking_codes[code] = payload.market_ids
        return {"code": code, "market_ids": payload.market_ids}

    @api.get("/api/booking-codes/{code}")
    async def load_booking_code(code: str) -> dict:
        mids = store.booking_codes.get(code.strip().upper())
        if not mids:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Booking code not found.")
        picks = []
        for mid in mids:
            mk = store.markets.get(mid)
            if not mk:
                continue
            m = store.matches.get(mk["match_id"], {})
            picks.append({
                "id": mk["id"],
                "market_type": mk["market_type"],
                "selection_key": mk["selection_key"],
                "odds": _money(mk["odds"]),
                "match": {
                    "id": m.get("id"),
                    "home_team": m.get("home_team"),
                    "away_team": m.get("away_team"),
                    "league": m.get("league"),
                },
            })
        return {"code": code.strip().upper(), "picks": picks}

    @api.get("/api/promotions")
    async def promotions() -> dict:
        return {
            "items": [
                {
                    "id": "welcome-100", "badge": "NEW PLAYER",
                    "title": "100% Welcome Bonus",
                    "description": "Double your first Telebirr or CBE Birr deposit up to 5,000 ETB.",
                    "code": "ABAY100",
                },
                {
                    "id": "multi-boost", "badge": "ACCUMULATOR",
                    "title": "Up to +60% Multi-Bet Win Bonus",
                    "description": "Add 3+ selections to your slip to unlock automatic +5% to +60% extra winnings.",
                    "code": "AUTO",
                },
                {
                    "id": "weekly-cashback", "badge": "CASHBACK",
                    "title": "10% Weekly Cashback",
                    "description": "Get 10% of your weekly net sportsbook losses refunded every Monday.",
                    "code": "CASHBACK10",
                },
                {
                    "id": "cashout-live", "badge": "FEATURE",
                    "title": "Instant Early Cashout",
                    "description": "Lock in profits or cut losses early on single and multi-bet tickets.",
                    "code": "CASHOUT",
                },
            ]
        }

    @api.get("/api/jackpots")
    async def list_jackpots() -> dict:
        return {"items": store.jackpots}

    @api.post("/api/jackpots/{jackpot_id}/tickets", status_code=status.HTTP_201_CREATED)
    async def buy_jackpot_ticket(jackpot_id: int, payload: JackpotTicketRequest) -> dict:
        jp = next((j for j in store.jackpots if j["id"] == jackpot_id), None)
        if jp is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Jackpot not found.")
        if len(payload.picks) != len(jp["matches"]):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                f"Please pick outcomes for all {len(jp['matches'])} matches.",
            )
        stake = Decimal(jp["ticket_cost"])
        _debit(stake, "JACKPOT_STAKE", {"jackpot_id": jackpot_id})
        tid = next(store._ticket_ids)
        store.jackpot_tickets.insert(0, {
            "id": tid, "jackpot_id": jackpot_id, "picks": payload.picks,
            "stake": stake, "created_at": datetime.now(timezone.utc),
        })
        return {
            "ticket_id": tid, "stake": _money(stake),
            "balance": _money(store.balance),
            "message": f"Jackpot ticket #{tid} placed!",
        }

    @api.post("/api/games/aviator/play")
    async def api_play_aviator(payload: AviatorPlayRequest) -> dict:
        stake = Decimal(payload.stake)
        _debit(stake, "GAME_STAKE", {"game": "AVIATOR"})
        crash_at = generate_aviator_crash_point()
        won = crash_at >= payload.cashout_at
        payout = (stake * payload.cashout_at).quantize(Decimal("0.01")) if won else Decimal("0.00")
        if payout > 0:
            store.balance += payout
            store.ledger.insert(0, {
                "entry_type": "GAME_WIN", "amount": payout,
                "balance_after": store.balance, "created_at": datetime.now(timezone.utc),
                "meta": {"game": "AVIATOR", "crash_at": str(crash_at)},
            })
        return {
            "won": won,
            "crash_at": f"{crash_at:.2f}",
            "cashout_at": f"{payload.cashout_at:.2f}",
            "stake": _money(stake),
            "payout": _money(payout),
            "balance": _money(store.balance),
        }

    @api.get("/api/games/virtual/fixtures")
    async def api_virtual_fixtures() -> dict:
        return {"items": generate_virtual_fixtures(6)}

    @api.post("/api/games/virtual/play")
    async def api_play_virtual(payload: VirtualPlayRequest) -> dict:
        stake = Decimal(payload.stake)
        _debit(stake, "GAME_STAKE", {"game": "VIRTUAL_FOOTBALL"})
        hg, ag = simulate_virtual_match(payload.home_odds, payload.draw_odds, payload.away_odds)
        sel = payload.selection.upper()
        total_goals = hg + ag
        won = (
            (sel == "HOME" and hg > ag)
            or (sel == "DRAW" and hg == ag)
            or (sel == "AWAY" and ag > hg)
            or (sel == "OVER_2.5" and total_goals >= 3)
            or (sel == "UNDER_2.5" and total_goals <= 2)
            or (sel == "YES" and hg > 0 and ag > 0)
            or (sel == "NO" and (hg == 0 or ag == 0))
        )
        payout = (stake * payload.odds).quantize(Decimal("0.01")) if won else Decimal("0.00")
        if payout > 0:
            store.balance += payout
            store.ledger.insert(0, {
                "entry_type": "GAME_WIN", "amount": payout,
                "balance_after": store.balance, "created_at": datetime.now(timezone.utc),
                "meta": {"game": "VIRTUAL_FOOTBALL", "score": f"{hg}-{ag}"},
            })
        return {
            "home_team": payload.home_team,
            "away_team": payload.away_team,
            "home_goals": hg,
            "away_goals": ag,
            "selection": sel,
            "won": won,
            "stake": _money(stake),
            "payout": _money(payout),
            "balance": _money(store.balance),
        }

    # ------------------------------------------------------------------ #
    # Admin console (dev mirror of /api/admin/*)
    # ------------------------------------------------------------------ #
    def _dev_admin(request: Request) -> None:
        """Dev-only admin guard.

        Accepts the configured ``ADMIN_API_TOKEN`` (or any token when none is
        configured) and any Telegram id listed in ``ADMIN_IDS`` parsed from
        ``X-Telegram-Init-Data``. Signature verification is intentionally
        skipped — this mock has no bot secret.
        """
        supplied = request.headers.get("X-Admin-Token")
        if settings.admin_api_token:
            if supplied == settings.admin_api_token:
                return
        elif supplied:
            return
        raw_user = parse_qs(request.headers.get("X-Telegram-Init-Data", "")).get("user", [""])[0]
        try:
            tg_user = json.loads(raw_user) if raw_user else {}
        except json.JSONDecodeError:
            tg_user = {}
        if tg_user.get("id") in settings.admin_ids:
            return
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admin access required")

    def _dev_player(request: Request) -> tuple[int, str]:
        raw_user = parse_qs(request.headers.get("X-Telegram-Init-Data", "")).get("user", [""])[0]
        try:
            tg_user = json.loads(raw_user) if raw_user else {}
        except json.JSONDecodeError:
            tg_user = {}
        return tg_user.get("id", 100000001), tg_user.get("first_name", "Dev Player")

    def _pending(type_filter: str) -> list[dict]:
        return [
            r for r in store.requests
            if r["status"] == "PENDING" and r["type"] == type_filter
        ]

    @api.get("/api/admin/overview")
    async def admin_overview(request: Request) -> dict:
        _dev_admin(request)
        pending_wd = _pending("WITHDRAWAL")
        pending_dep = _pending("DEPOSIT")
        return {
            "users_total": 1,
            "users_banned": 0,
            "player_balance": _money(store.balance),
            "pending_withdrawals": len(pending_wd),
            "pending_withdrawal_amount": _money(sum((r["amount"] for r in pending_wd), Decimal("0"))),
            "pending_deposits": len(pending_dep),
            "bets_total": len(store.bets),
            "bets_pending": sum(1 for b in store.bets if b["status"] == "PENDING"),
            "total_staked": _money(sum((b["stake"] for b in store.bets), Decimal("0"))),
            "open_liability": _money(sum(
                (b["stake"] * b["locked_odds"] for b in store.bets if b["status"] == "PENDING"),
                Decimal("0"),
            )),
            "matches_live": len(store.live()),
            "matches_upcoming": len(store.upcoming()),
            "currency": CURRENCY,
        }

    @api.get("/api/admin/wallet-requests")
    async def admin_wallet_requests(
        request: Request, pending_only: bool = True, request_type: str | None = None
    ) -> dict:
        _dev_admin(request)
        telegram_id, first_name = _dev_player(request)
        type_filter = request_type.upper() if request_type else None
        items = []
        for r in store.requests:
            if pending_only and r["status"] != "PENDING":
                continue
            if type_filter and r["type"] != type_filter:
                continue
            items.append({
                "id": r["id"],
                "type": r["type"],
                "amount": _money(r["amount"]),
                "status": r["status"],
                "note": r.get("note"),
                "payment_method": r.get("payment_method", "TELEBIRR"),
                "account_ref": r.get("account_ref"),
                "payment_ref": r.get("payment_ref"),
                "created_at": r["created_at"].isoformat(),
                "reviewed_at": None,
                "telegram_id": telegram_id,
                "first_name": first_name,
                "username": "dev_player",
            })
        return {"items": items}

    @api.patch("/api/admin/wallet-requests/{request_id}")
    async def admin_review_wallet_request(
        request_id: int, payload: WalletRequestReview, request: Request
    ) -> dict:
        _dev_admin(request)
        record = next((r for r in store.requests if r["id"] == request_id), None)
        if record is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Wallet request not found")
        if record["status"] != "PENDING":
            raise HTTPException(status.HTTP_409_CONFLICT, "Request was already reviewed")
        status_value = "APPROVED" if payload.approve else "REJECTED"
        balance_after = None
        if record["type"] == "DEPOSIT" and payload.approve:
            store.balance += record["amount"]
            balance_after = store.balance
            store.ledger.insert(0, {
                "entry_type": "DEPOSIT", "amount": record["amount"],
                "balance_after": store.balance, "created_at": datetime.now(timezone.utc),
                "meta": {"request_id": request_id},
            })
        elif record["type"] == "WITHDRAWAL" and not payload.approve:
            # Funds were debited when the request was raised — return them.
            store.balance += record["amount"]
            balance_after = store.balance
            store.ledger.insert(0, {
                "entry_type": "ADMIN_ADJUST", "amount": record["amount"],
                "balance_after": store.balance, "created_at": datetime.now(timezone.utc),
                "meta": {"request_id": request_id, "reason": "withdrawal rejected — funds returned"},
            })
        record["status"] = status_value
        if payload.note:
            record["note"] = payload.note
        return {
            "id": request_id,
            "type": record["type"],
            "status": status_value,
            "balance": _money(balance_after) if balance_after is not None else None,
        }

    @api.get("/api/admin/matches")
    async def admin_matches(
        request: Request, status_filter: str | None = None, limit: int = 60
    ) -> dict:
        _dev_admin(request)
        wanted = status_filter.upper() if status_filter else None
        rows = [m for m in store.matches.values() if not wanted or m["status"] == wanted]
        order = {"LIVE": 0, "UPCOMING": 1}
        rows.sort(key=lambda m: (order.get(m["status"], 2), m["kickoff_at"]))
        return {
            "items": [{
                "id": m["id"],
                "league": m["league"],
                "home_team": m["home_team"],
                "away_team": m["away_team"],
                "kickoff_at": m["kickoff_at"].isoformat(),
                "status": m["status"],
                "home_goals": m.get("home_goals"),
                "away_goals": m.get("away_goals"),
            } for m in rows[:limit]]
        }

    @api.post("/api/admin/matches/{match_id}/void")
    async def admin_void_match(match_id: int, request: Request) -> dict:
        _dev_admin(request)
        match = store.matches.get(match_id)
        if match is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Match not found")
        match["status"] = "VOID"
        closed = sum(1 for m in store.markets.values() if m["match_id"] == match_id)
        refunded = 0
        for bet in store.bets:
            if bet["match_id"] == match_id and bet["status"] == "PENDING":
                store.balance += bet["stake"]
                bet["status"] = "VOID"
                store.ledger.insert(0, {
                    "entry_type": "BET_VOID_REFUND", "amount": bet["stake"],
                    "balance_after": store.balance, "created_at": datetime.now(timezone.utc),
                    "meta": {"bet_id": bet["id"]},
                })
                refunded += 1
        return {"match_id": match_id, "markets_closed": closed, "bets_refunded": refunded}

    @api.post("/api/admin/matches/{match_id}/freeze")
    async def admin_freeze_match(match_id: int, request: Request) -> dict:
        _dev_admin(request)
        match = store.matches.get(match_id)
        if match is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Match not found")
        closed = sum(1 for m in store.markets.values() if m["match_id"] == match_id)
        return {"match_id": match_id, "markets_closed": closed}

    @api.post("/api/admin/matches/{match_id}/settle")
    async def admin_settle_match(
        match_id: int, payload: DevSettleRequest, request: Request
    ) -> dict:
        _dev_admin(request)
        match = store.matches.get(match_id)
        if match is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Match not found")
        match["status"] = "FINISHED"
        match["home_goals"] = payload.home_goals
        match["away_goals"] = payload.away_goals
        graded = 0
        for bet in store.bets:
            if bet["match_id"] == match_id and bet["status"] == "PENDING":
                store.balance += bet["stake"]
                bet["status"] = "VOID"
                store.ledger.insert(0, {
                    "entry_type": "BET_VOID_REFUND", "amount": bet["stake"],
                    "balance_after": store.balance, "created_at": datetime.now(timezone.utc),
                    "meta": {"bet_id": bet["id"]},
                })
                graded += 1
        return {
            "match_id": match_id,
            "status": "FINISHED",
            "score": f"{payload.home_goals}-{payload.away_goals}",
            "bets_graded": graded,
        }

    @api.get("/api/admin/users")
    async def admin_users(request: Request, query: str | None = None, limit: int = 50) -> dict:
        _dev_admin(request)
        telegram_id, first_name = _dev_player(request)
        item = {
            "id": 1,
            "telegram_id": telegram_id,
            "username": "dev_player",
            "first_name": first_name,
            "balance": _money(store.balance),
            "is_banned": False,
            "role": store.role,
            "is_super": False,
            "is_admin": telegram_id in settings.admin_ids or store.role == "admin",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        term = (query or "").strip().lower()
        if term and term not in str(telegram_id) and term not in "dev_player" and term not in first_name.lower():
            return {"items": []}
        return {"items": [item]}

    @api.post("/api/admin/users/{telegram_id}/adjust-balance")
    async def admin_adjust_balance(
        telegram_id: int, payload: DevBalanceAdjust, request: Request
    ) -> dict:
        _dev_admin(request)
        delta = Decimal(payload.amount)
        if delta == 0:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Adjustment amount cannot be zero.")
        if store.balance + delta < 0:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "Adjustment would make the balance negative."
            )
        store.balance += delta
        store.ledger.insert(0, {
            "entry_type": "ADMIN_ADJUST", "amount": delta,
            "balance_after": store.balance, "created_at": datetime.now(timezone.utc),
            "meta": {"reason": payload.reason},
        })
        return {
            "telegram_id": telegram_id,
            "delta": _money(delta),
            "balance": _money(store.balance),
            "reason": payload.reason,
        }

    @api.post("/api/admin/users/{telegram_id}/ban")
    async def admin_set_ban(
        telegram_id: int, payload: DevBanRequest, request: Request
    ) -> dict:
        _dev_admin(request)
        return {"telegram_id": telegram_id, "is_banned": payload.banned}

    @api.post("/api/admin/users/{telegram_id}/role")
    async def admin_set_role(
        telegram_id: int, payload: DevRoleRequest, request: Request
    ) -> dict:
        _dev_admin(request)
        if payload.role not in ("admin", "player"):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Unknown role.")
        store.role = payload.role
        return {"telegram_id": telegram_id, "role": store.role}

    @api.get("/api/admin/provider")
    async def admin_provider(request: Request) -> dict:
        _dev_admin(request)
        return await provider_health()

    @api.get("/api/admin/payment")
    async def admin_payment(request: Request) -> dict:
        _dev_admin(request)
        receivers = {
            method: {"account": "", "name": "", "checked": False}
            for method in ("TELEBIRR", "CBE_BIRR")
        }
        return {
            "configured": False,
            "base_url": settings.links_et_base_url,
            "reachable": None,
            "receiver_check": False,
            "receivers": receivers,
            "message": "Dev mode: deposits are simulated; links.et is not called.",
        }

    @api.get("/api/admin/ledger-reconcile")
    async def admin_reconcile(request: Request) -> dict:
        _dev_admin(request)
        return {"ok": True, "discrepancies": []}

    api.mount("/app", StaticFiles(directory=STATIC_DIR, html=True), name="miniapp")

    @api.get("/index.html", include_in_schema=False)
    async def miniapp_index() -> RedirectResponse:
        return RedirectResponse(url="/app/index.html")

    @api.get("/admin", include_in_schema=False)
    async def admin_dashboard() -> FileResponse:
        return FileResponse(STATIC_DIR / "admin.html")

    @api.get("/", include_in_schema=False)
    async def root(request: Request) -> RedirectResponse:
        # Send visitors to the Telegram bot first; the bot then opens the Mini App.
        return RedirectResponse(
            url=getattr(request.app.state, "bot_url", "")
            or settings.telegram_bot_url
            or "/app/"
        )

    @api.get("/health", include_in_schema=False)
    async def health() -> dict:
        return {"status": "ok"}

    return api


app = create_app()


def main() -> None:
    import uvicorn

    asyncio.run(seed_store())
    port = int(os.environ.get("DEV_SERVER_PORT", os.environ.get("PORT", "8000")))
    entry = settings.telegram_bot_url or "/app/ (direct)"
    print(
        f"\n  Mini App dev mock server → http://localhost:{port}/"
        f"\n  Redirecting \"/\" to → {entry}"
        "\n  (set BOT_USERNAME in .env to send visitors to your Telegram bot)\n"
    )
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="info")


if __name__ == "__main__":
    main()
