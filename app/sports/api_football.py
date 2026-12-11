"""API-Football (api-sports.io) REST feed.

Maps the vendor's JSON onto our normalised DTOs. Requires
``SPORTS_PROVIDER=api_football`` and ``API_FOOTBALL_KEY`` to be set.

Vendor status codes are collapsed to our four internal states. Bet-type
labels are matched loosely because providers rename markets over time.
"""
from __future__ import annotations

import ssl
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import httpx

from app.config import settings
from app.sports.provider import FixtureDTO, LiveStatusDTO, MarketQuote
from app.utils.logging import get_logger

log = get_logger(__name__)

_FINISHED = {"FT", "AET", "PEN"}
_VOID = {"PST", "CANC", "ABD", "AWD", "WO", "SUSP", "INT"}


class ApiFootballResponseError(RuntimeError):
    """API-Football returned an application-level error in an HTTP 200 body."""


def _days(now: datetime, cutoff: datetime) -> list[date]:
    """Every UTC calendar day touched by ``[now, cutoff]``."""
    first, last = now.date(), cutoff.date()
    return [first + timedelta(days=offset) for offset in range((last - first).days + 1)]


def _map_status(short: str) -> str:
    if short in _FINISHED:
        return "FINISHED"
    if short in _VOID:
        return "VOID"
    if short in {"NS", "TBD"}:
        return "UPCOMING"
    return "LIVE"


class ApiFootballProvider:
    def __init__(self, key: str | None = None, base_url: str | None = None) -> None:
        self._key = key or settings.api_football_key
        self._base = (base_url or settings.api_football_base_url).rstrip("/")
        self._client = httpx.AsyncClient(
            base_url=self._base,
            headers={"x-apisports-key": self._key},
            timeout=20.0,
            # Use the Windows/OpenSSL system certificate store. The bundled
            # certifi bundle on some Windows Python installs misses locally
            # trusted roots, causing valid API TLS certificates to fail.
            verify=ssl.create_default_context(),
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, params: dict | None = None) -> dict:
        resp = await self._client.get(path, params=params or {})
        resp.raise_for_status()
        data = resp.json()
        errors = data.get("errors")
        if errors:
            details = (
                "; ".join(f"{key}: {value}" for key, value in errors.items())
                if isinstance(errors, dict)
                else str(errors)
            )
            raise ApiFootballResponseError(details or "API-Football returned an error.")
        return data

    async def upcoming_fixtures(self, within_hours: int = 72) -> list[FixtureDTO]:
        now = datetime.now(timezone.utc)
        cutoff = now + timedelta(hours=within_hours)
        # Sweep one request per UTC day instead of using `next`, which is a
        # paid-only parameter. Free plans only expose a narrow window ending
        # today, so the days they reject are skipped rather than failing the
        # whole sync; a paid plan simply returns every day in the window.
        out: list[FixtureDTO] = []
        seen: set[str] = set()
        for day in _days(now, cutoff):
            try:
                data = await self._get("/fixtures", {"date": day.isoformat()})
            except ApiFootballResponseError as exc:
                if "free plans do not have access to this date" in str(exc).lower():
                    log.info(
                        "API-Football plan does not allow fixture lookup beyond %s",
                        day - timedelta(days=1),
                    )
                    break
                log.warning("API-Football skipped %s: %s", day, exc)
                continue
            for item in data.get("response", []):
                fixture, league, teams = item["fixture"], item["league"], item["teams"]
                kickoff_at = datetime.fromisoformat(
                    fixture["date"].replace("Z", "+00:00")
                ).astimezone(timezone.utc)
                if not now <= kickoff_at <= cutoff:
                    continue
                external_id = str(fixture["id"])
                if external_id in seen:
                    continue
                seen.add(external_id)
                country_name = league.get("country") or ""
                league_name = league.get("name", "Unknown")
                full_league = (
                    f"{country_name} - {league_name}"
                    if country_name and country_name.lower() not in league_name.lower()
                    and country_name not in {"World", "Europe", "Africa"}
                    else league_name
                )
                out.append(
                    FixtureDTO(
                        external_fixture_id=external_id,
                        league=full_league,
                        home_team=teams["home"]["name"],
                        away_team=teams["away"]["name"],
                        kickoff_at=kickoff_at,
                    )
                )
        return out

    async def odds_for(self, fixture: FixtureDTO) -> list[MarketQuote]:
        data = await self._get("/odds", {"fixture": fixture.external_fixture_id})
        response = data.get("response") or []
        if not response:
            return []
        bookmakers = response[0].get("bookmakers") or []
        if not bookmakers:
            return []
        quotes: list[MarketQuote] = []
        for bet in bookmakers[0].get("bets", []):
            name = bet.get("name", "").lower()
            for value in bet.get("values", []):
                label = str(value.get("value", ""))
                try:
                    odds = Decimal(str(value.get("odd")))
                except Exception:  # noqa: BLE001 - skip malformed entries
                    continue
                if odds <= 1:
                    continue
                if "match winner" in name or name == "1x2":
                    key = {"home": "HOME", "draw": "DRAW", "away": "AWAY"}.get(
                        label.lower()
                    )
                    if key:
                        quotes.append(MarketQuote("1X2", key, odds))
                elif "both teams" in name and "score" in name:
                    key = label.strip().upper()
                    if key in {"YES", "NO"}:
                        quotes.append(MarketQuote("BTTS", key, odds))
                elif "double chance" in name:
                    normalised = label.strip().upper().replace(" ", "")
                    key = {
                        "1X": "1X", "HOME/DRAW": "1X", "DRAW/HOME": "1X",
                        "12": "12", "HOME/AWAY": "12", "AWAY/HOME": "12",
                        "X2": "X2", "DRAW/AWAY": "X2", "AWAY/DRAW": "X2",
                    }.get(normalised)
                    if key:
                        quotes.append(MarketQuote("DOUBLE_CHANCE", key, odds))
                elif "over/under" in name and "goal" in name:
                    parts = label.split()
                    if len(parts) == 2 and parts[1].replace(".", "", 1).isdigit():
                        side = parts[0].upper()
                        line = parts[1]
                        if side in {"OVER", "UNDER"}:
                            quotes.append(
                                MarketQuote(
                                    "OVER_UNDER", f"{side}_{line}", odds, Decimal(line)
                                )
                            )
                elif "correct score" in name:
                    key = label.replace(":", "-").strip() or "OTHER"
                    quotes.append(MarketQuote("CORRECT_SCORE", key, odds))
        return quotes

    async def live_statuses(
        self, external_fixture_ids: list[str]
    ) -> list[LiveStatusDTO]:
        if not external_fixture_ids:
            return []
        data = await self._get("/fixtures", {"ids": "-".join(external_fixture_ids)})
        out: list[LiveStatusDTO] = []
        for item in data.get("response", []):
            fixture, goals = item["fixture"], item["goals"]
            out.append(
                LiveStatusDTO(
                    external_fixture_id=str(fixture["id"]),
                    status=_map_status(fixture["status"]["short"]),
                    home_goals=goals.get("home"),
                    away_goals=goals.get("away"),
                )
            )
        return out
