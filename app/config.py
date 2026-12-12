"""Centralised, typed application configuration.

All tunables (secrets, datastore URLs, risk limits, worker intervals) are read
once from the environment / ``.env`` file and exposed through a single
``settings`` singleton so no module has to touch ``os.environ`` directly.
"""
from __future__ import annotations

from decimal import Decimal
from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Telegram ---
    bot_token: str = Field(..., alias="BOT_TOKEN")
    admin_ids: list[int] | int | str = Field(default_factory=list, alias="ADMIN_IDS")
    # Shared secret that unlocks the standalone browser admin dashboard at
    # ``/admin``. Leave blank to disable token login (admin IDs via Telegram
    # Mini App initData still work).
    admin_api_token: str = Field("", alias="ADMIN_API_TOKEN")
    webhook_base_url: str = Field("", alias="WEBHOOK_BASE_URL")
    webhook_path: str = Field("/telegram/webhook", alias="WEBHOOK_PATH")
    webhook_secret: str = Field("", alias="WEBHOOK_SECRET")
    miniapp_url: str = Field("", alias="MINIAPP_URL")
    bot_username: str = Field("", alias="BOT_USERNAME")

    # --- Datastores ---
    database_url: str = Field(..., alias="DATABASE_URL")
    redis_url: str = Field("redis://localhost:6379/0", alias="REDIS_URL")

    # --- Money / risk (virtual points) ---
    currency_name: str = Field("Points", alias="CURRENCY_NAME")
    currency_symbol: str = Field("PTS", alias="CURRENCY_SYMBOL")
    min_stake: Decimal = Field(Decimal("10"), alias="MIN_STAKE")
    max_stake: Decimal = Field(Decimal("5000"), alias="MAX_STAKE")
    max_payout_per_bet: Decimal = Field(Decimal("50000"), alias="MAX_PAYOUT_PER_BET")
    max_deposit_request: Decimal = Field(Decimal("50000"), alias="MAX_DEPOSIT_REQUEST")
    min_deposit: Decimal = Field(Decimal("10"), alias="MIN_DEPOSIT")
    # Minimum withdrawal (Birr). Deposited funds are never withdrawable — only
    # winnings/profit above the cumulative deposited total can be cashed out.
    min_withdrawal: Decimal = Field(Decimal("50"), alias="MIN_WITHDRAWAL")
    # When true, deposits carrying a valid transaction reference are verified and
    # credited instantly instead of waiting for an admin to approve them.
    auto_verify_deposits: bool = Field(True, alias="AUTO_VERIFY_DEPOSITS")
    starting_balance: Decimal = Field(Decimal("1000"), alias="STARTING_BALANCE")

    # --- Deposit receipt verification (links.et) ---
    # links.et (https://links.et) fetches an Ethiopian payment receipt from the
    # bank's own record and returns it as JSON. Auto-credit requires a confirmed
    # receipt, exact amount, and a configured receiver account. Missing
    # verification config sends deposits to admin review. The key is a
    # server-side secret (prefix ``vk_live_``) and must never reach the browser.
    links_et_api_key: str = Field("", alias="LINKS_ET_API_KEY")
    links_et_base_url: str = Field("https://links.et", alias="LINKS_ET_BASE_URL")
    # Milliseconds links.et may block before it hands back a queued request id.
    links_et_wait_ms: int = Field(8000, alias="LINKS_ET_WAIT_MS")
    # When links.et answers "still running", keep polling the queued request for
    # this many seconds before parking the deposit for admin review. Only spent
    # on an uncached receipt, which is exactly the slow case.
    links_et_poll_seconds: float = Field(60.0, alias="LINKS_ET_POLL_SECONDS")
    # The accounts the money must have reached for a deposit to be
    # auto-credited (links.et ``expect`` -> ``receiverCheck``). One account per
    # provider: Telebirr and CBE (CBE Birr). Without an account, that provider's
    # deposits remain pending for admin review; the receiver name is optional.
    links_et_receiver_telebirr_account: str = Field(
        "", alias="LINKS_ET_RECEIVER_TELEBIRR_ACCOUNT"
    )
    links_et_receiver_telebirr_name: str = Field(
        "", alias="LINKS_ET_RECEIVER_TELEBIRR_NAME"
    )
    links_et_receiver_cbe_account: str = Field(
        "", alias="LINKS_ET_RECEIVER_CBE_ACCOUNT"
    )
    links_et_receiver_cbe_name: str = Field("", alias="LINKS_ET_RECEIVER_CBE_NAME")
    # Network timeout (seconds) for a single links.et call.
    links_et_timeout: float = Field(20.0, alias="LINKS_ET_TIMEOUT")

    @property
    def deposit_verification_enabled(self) -> bool:
        return bool(self.links_et_api_key)

    def receiver_for(self, payment_method: str) -> tuple[str, str]:
        """The ``(account, name)`` a deposit must have reached for a provider."""
        if (payment_method or "").upper() == "CBE_BIRR":
            return (
                self.links_et_receiver_cbe_account,
                self.links_et_receiver_cbe_name,
            )
        return (
            self.links_et_receiver_telebirr_account,
            self.links_et_receiver_telebirr_name,
        )

    # --- Sports feed ---
    sports_provider: str = Field("mock", alias="SPORTS_PROVIDER")
    api_football_key: str = Field("", alias="API_FOOTBALL_KEY")
    api_football_base_url: str = Field(
        "https://v3.football.api-sports.io", alias="API_FOOTBALL_BASE_URL"
    )
    football_data_token: str = Field("", alias="FOOTBALL_DATA_TOKEN")
    football_data_base_url: str = Field(
        "https://api.football-data.org/v4", alias="FOOTBALL_DATA_BASE_URL"
    )
    # Separate odds feed (SportsGameOdds, https://sportsgameodds.com). While
    # ODDS_API_KEY is set, odds are pulled from this service even when another
    # provider supplies the fixtures; set SPORTS_PROVIDER=sportsgameodds to use
    # it for fixtures, odds and live scores together.
    odds_api_key: str = Field("", alias="ODDS_API_KEY")
    odds_api_base_url: str = Field(
        "https://api.sportsgameodds.com/v2", alias="ODDS_API_BASE_URL"
    )

    # --- Workers ---
    fixture_sync_interval: int = Field(21600, alias="FIXTURE_SYNC_INTERVAL")
    odds_sync_interval: int = Field(420, alias="ODDS_SYNC_INTERVAL")
    market_lock_interval: int = Field(30, alias="MARKET_LOCK_INTERVAL")
    live_poll_interval: int = Field(60, alias="LIVE_POLL_INTERVAL")
    monitor_interval: int = Field(300, alias="MONITOR_INTERVAL")

    # --- Rate limiting (Redis, per user) ---
    bet_rate_limit: int = Field(10, alias="BET_RATE_LIMIT")
    bet_rate_window: int = Field(10, alias="BET_RATE_WINDOW")
    fixture_cache_ttl: int = Field(20, alias="FIXTURE_CACHE_TTL")

    # --- Misc ---
    env: str = Field("development", alias="ENV")
    log_level: str = Field("INFO", alias="LOG_LEVEL")

    @field_validator("admin_ids", mode="before")
    @classmethod
    def _parse_admin_ids(cls, value: object) -> object:
        """Accept ``"1,2,3"`` or a single int from the environment as well as a list."""
        if isinstance(value, int):
            return [value]
        if isinstance(value, str):
            return [
                int(part.strip())
                for part in value.split(",")
                if part.strip() and part.strip().lstrip("-").isdigit()
            ]
        return value

    @field_validator("webhook_path")
    @classmethod
    def _leading_slash(cls, value: str) -> str:
        return value if value.startswith("/") else f"/{value}"

    @property
    def use_webhook(self) -> bool:
        return bool(self.webhook_base_url)

    def webhook_url(self) -> str:
        return f"{self.webhook_base_url.rstrip('/')}{self.webhook_path}"

    @property
    def telegram_bot_url(self) -> str:
        """Deep link (``https://t.me/<username>``) for the bot, or ``""``.

        Used as the web entry point: visitors are sent to the bot, which then
        opens the Mini App through its menu button.
        """
        username = self.bot_username.strip().lstrip("@")
        return f"https://t.me/{username}" if username else ""

    @property
    def miniapp_link(self) -> str:
        """Mini App URL for the bot button, falling back to the webhook base."""
        if self.miniapp_url:
            return self.miniapp_url
        if self.webhook_base_url:
            return f"{self.webhook_base_url.rstrip('/')}/app/"
        return ""


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]


settings = get_settings()
