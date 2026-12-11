"""SportsGameOdds (sportsgameodds.com) REST feed.

Maps the vendor's event/odds JSON onto our normalised DTOs. The vendor quotes
American odds; each outcome is collapsed to a single consensus price
(``bookOdds``, falling back to ``fairOdds``, then the median of the bookmakers
still pricing the market) and converted to decimal.

Authentication uses ``ODDS_API_KEY`` (sent as the ``x-api-key`` header) and the
base defaults to ``https://api.sportsgameodds.com/v2``. Setting ``ODDS_API_KEY``
pulls odds from this feed while another provider supplies the fixtures; setting
``SPORTS_PROVIDER=sportsgameodds`` uses it for fixtures, odds and live scores.

Entry subscription tiers reject sport-wide queries and demand a ``leagueID``, so
the provider first reads ``/leagues`` for the leagues the key unlocks and then
sweeps those, skipping any the tier refuses.

Because a fixture's ``external_fixture_id`` is only an event identifier when
this feed also supplied the fixtures, ``match_by_name`` switches ``odds_for`` to
locate the matching event by kickoff window and team names instead.
"""
from __future__ import annotations

import ssl
import statistics
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import httpx

from app.config import settings
from app.sports.provider import FixtureDTO, LiveStatusDTO, MarketQuote
from app.utils.logging import get_logger

log = get_logger(__name__)

_FULL_GAME = "game"
_ONE_X2 = {"home": "HOME", "draw": "DRAW", "away": "AWAY"}
_TWO_WAY = {"home": "HOME", "away": "AWAY"}
_OVER_UNDER = {"over": "OVER", "under": "UNDER"}
_YES_NO = {"yes": "YES", "no": "NO"}
# Minimum team-name similarity for a name-based event match to be trusted.
_MATCH_THRESHOLD = 0.6
# Minimum league-name similarity for a fixture's league to be matched against
# one of the leagues the key unlocks.
_LEAGUE_THRESHOLD = 0.6


class SportsGameOddsResponseError(RuntimeError):
    """SportsGameOdds answered 200 with ``success: false`` in the body."""


def american_to_decimal(american: object) -> Decimal | None:
    """Convert American odds (e.g. ``-110`` / ``+150``) to decimal odds."""
    try:
        value = Decimal(str(american))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if value == 0:
        return None
    if value > 0:
        decimal = Decimal(1) + value / Decimal(100)
    else:
        decimal = Decimal(1) + Decimal(100) / value.copy_abs()
    decimal = decimal.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    return decimal if decimal > Decimal("1") else None


def _to_decimal(value: object) -> Decimal | None:
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None


def _consensus_price(odd: dict) -> Decimal | None:
    """One decimal price for an outcome: bookOdds, then fairOdds, then median."""
    for field in ("bookOdds", "fairOdds"):
        price = american_to_decimal(odd.get(field))
        if price is not None:
            return price
    prices = [
        price
        for book in (odd.get("byBookmaker") or {}).values()
        if isinstance(book, dict) and book.get("available", True)
        for price in [american_to_decimal(book.get("odds"))]
        if price is not None
    ]
    if not prices:
        return None
    return Decimal(str(statistics.median(prices)))


def _is_btts(odd: dict) -> bool:
    haystack = " ".join(
        str(odd.get(field) or "").lower()
        for field in ("marketName", "statID")
    )
    return "both teams" in haystack or "btts" in haystack


def map_event_odds(event: dict) -> list[MarketQuote]:
    """Collapse a full-game event's odds tree into our market quotes."""
    quotes: dict[tuple[str, str], MarketQuote] = {}
    for odd in (event.get("odds") or {}).values():
        if not isinstance(odd, dict) or odd.get("periodID") != _FULL_GAME:
            continue
        price = _consensus_price(odd)
        if price is None:
            continue
        bet, side = odd.get("betTypeID"), odd.get("sideID")
        if bet == "ml3way":
            key = _ONE_X2.get(side)
            quote = MarketQuote("1X2", key, price) if key else None
        elif bet == "ml":
            key = _TWO_WAY.get(side)
            quote = MarketQuote("1X2", key, price) if key else None
        elif bet == "ou" and odd.get("statEntityID") == "all":
            line = _to_decimal(odd.get("bookOverUnder") or odd.get("overUnder"))
            key = _OVER_UNDER.get(side)
            quote = (
                MarketQuote("OVER_UNDER", f"{key}_{line}", price, line)
                if key and line is not None
                else None
            )
        elif bet == "yn" and _is_btts(odd):
            key = _YES_NO.get(side)
            quote = MarketQuote("BTTS", key, price) if key else None
        else:
            quote = None
        if quote is not None:
            quotes.setdefault((quote.market_type, quote.selection_key), quote)
    return list(quotes.values())


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _team_name(event: dict, side: str) -> str | None:
    team = ((event.get("teams") or {}).get(side)) or {}
    names = team.get("names") or {}
    return names.get("long") or names.get("medium") or names.get("short")


def _kickoff(event: dict) -> datetime | None:
    raw = (event.get("status") or {}).get("startsAt")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).astimezone(
            timezone.utc
        )
    except ValueError:
        return None


def _normalise_name(name: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch.isspace() else " " for ch in name.lower())
    tokens = [t for t in cleaned.split() if t not in {"fc", "cf", "sc", "afc", "ac", "club"}]
    return " ".join(tokens)


def _similarity(left: str, right: str) -> float:
    """Token-overlap similarity in ``[0, 1]`` between two normalised names."""
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    a, b = set(left.split()), set(right.split())
    overlap = len(a & b) / len(a | b)
    return max(overlap, len(a & b) / min(len(a), len(b)) * 0.9)


class SportsGameOddsProvider:
    """Implements :class:`app.sports.provider.SportsProvider`."""

    def __init__(
        self,
        key: str | None = None,
        base_url: str | None = None,
        match_by_name: bool = False,
    ) -> None:
        self._base = (base_url or settings.odds_api_base_url).rstrip("/")
        self._match_by_name = match_by_name
        self._league_cache: list[dict] | None = None
        self._client = httpx.AsyncClient(
            base_url=self._base,
            headers={"x-api-key": key or settings.odds_api_key},
            timeout=20.0,
            verify=ssl.create_default_context(),
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, params: dict | None = None) -> list[dict]:
        resp = await self._client.get(path, params=params or {})
        try:
            body = resp.json()
        except ValueError:
            resp.raise_for_status()
            raise
        # Subscription-tier rejections arrive as 4xx bodies that still carry the
        # explanatory text, so read the body before falling back to the status.
        if not body.get("success", False):
            raise SportsGameOddsResponseError(
                str(body.get("error") or f"SportsGameOdds returned HTTP {resp.status_code}.")
            )
        resp.raise_for_status()
        return body.get("data") or []

    async def _leagues(self) -> list[dict]:
        """The SOCCER leagues this key may query (free tiers unlock a subset)."""
        if self._league_cache is None:
            self._league_cache = await self._get("/leagues", {"sportID": "SOCCER"})
        return self._league_cache

    async def upcoming_fixtures(self, within_hours: int = 72) -> list[FixtureDTO]:
        now = datetime.now(timezone.utc)
        cutoff = now + timedelta(hours=within_hours)
        # Every query needs a `leagueID` at the entry tiers, so sweep the
        # leagues this key unlocks and skip the ones the tier rejects.
        out: list[FixtureDTO] = []
        seen: set[str] = set()
        for league in await self._leagues():
            league_id = league.get("leagueID")
            if not league_id:
                continue
            try:
                events = await self._get(
                    "/events",
                    {
                        "leagueID": league_id,
                        "oddsAvailable": "true",
                        "startsAfter": _iso(now),
                        "startsBefore": _iso(cutoff),
                        "limit": 100,
                    },
                )
            except SportsGameOddsResponseError as exc:
                log.warning("SportsGameOdds skipped %s: %s", league_id, exc)
                continue
            for event in events:
                kickoff = _kickoff(event)
                home, away = _team_name(event, "home"), _team_name(event, "away")
                if kickoff is None or not home or not away:
                    continue
                if not now <= kickoff <= cutoff:
                    continue
                external_id = str(event["eventID"])
                if external_id in seen:
                    continue
                seen.add(external_id)
                out.append(
                    FixtureDTO(
                        external_fixture_id=external_id,
                        league=str(event.get("leagueID") or "Soccer"),
                        home_team=home,
                        away_team=away,
                        kickoff_at=kickoff,
                    )
                )
        return out

    async def odds_for(self, fixture: FixtureDTO) -> list[MarketQuote]:
        if self._match_by_name:
            event = await self._match_event(fixture)
        else:
            events = await self._get(
                "/events", {"eventIDs": fixture.external_fixture_id, "oddsAvailable": "true"}
            )
            event = events[0] if events else None
        return map_event_odds(event) if event else []

    async def _match_event(self, fixture: FixtureDTO) -> dict | None:
        start = fixture.kickoff_at
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        # Only the leagues the key unlocks can be queried, and only those whose
        # name matches the fixture's league are worth searching.
        want_league = _normalise_name(fixture.league)
        league_ids = [
            league["leagueID"]
            for league in await self._leagues()
            if league.get("leagueID")
            and _similarity(want_league, _normalise_name(str(league.get("name") or "")))
            >= _LEAGUE_THRESHOLD
        ]
        if not league_ids:
            return None
        want_home = _normalise_name(fixture.home_team)
        want_away = _normalise_name(fixture.away_team)
        best: dict | None = None
        best_score = 0.0
        for league_id in league_ids:
            try:
                events = await self._get(
                    "/events",
                    {
                        "leagueID": league_id,
                        "oddsAvailable": "true",
                        "startsAfter": _iso(start - timedelta(hours=3)),
                        "startsBefore": _iso(start + timedelta(hours=3)),
                        "limit": 50,
                    },
                )
            except SportsGameOddsResponseError as exc:
                log.warning("SportsGameOdds skipped %s: %s", league_id, exc)
                continue
            for event in events:
                home = _normalise_name(_team_name(event, "home") or "")
                away = _normalise_name(_team_name(event, "away") or "")
                score = min(_similarity(want_home, home), _similarity(want_away, away))
                if score > best_score:
                    best, best_score = event, score
        return best if best is not None and best_score >= _MATCH_THRESHOLD else None

    async def live_statuses(
        self, external_fixture_ids: list[str]
    ) -> list[LiveStatusDTO]:
        if not external_fixture_ids:
            return []
        events = await self._get(
            "/events", {"eventIDs": ",".join(external_fixture_ids)}
        )
        out: list[LiveStatusDTO] = []
        for event in events:
            status = event.get("status") or {}
            if status.get("cancelled"):
                state = "VOID"
            elif status.get("ended") or status.get("finalized"):
                state = "FINISHED"
            elif status.get("started"):
                state = "LIVE"
            else:
                state = "UPCOMING"
            scores = event.get("scores") or {}
            teams = event.get("teams") or {}
            home = scores.get("home", (teams.get("home") or {}).get("score"))
            away = scores.get("away", (teams.get("away") or {}).get("score"))
            out.append(
                LiveStatusDTO(
                    external_fixture_id=str(event["eventID"]),
                    status=state,
                    home_goals=_as_int(home),
                    away_goals=_as_int(away),
                )
            )
        return out


def _as_int(value: object) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
