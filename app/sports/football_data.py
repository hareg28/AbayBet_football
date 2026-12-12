"""football-data.org v4 fixture and score feed.

The provider's free tier supplies fixtures and delayed results, but not odds.
Prices are supplied by the separately configured odds provider.
"""
from __future__ import annotations

import ssl
from datetime import datetime, timedelta, timezone

import httpx

from app.config import settings
from app.sports.provider import FixtureDTO, LiveStatusDTO, MarketQuote

_ID_PREFIX = "football-data:"


def _status(value: str) -> str | None:
    status = value.upper()
    if status in {"SCHEDULED", "TIMED"}:
        return "UPCOMING"
    if status in {"IN_PLAY", "PAUSED", "SUSPENDED"}:
        return "LIVE"
    if status in {"FINISHED", "AWARDED"}:
        return "FINISHED"
    if status in {"POSTPONED", "CANCELLED"}:
        return "VOID"
    return None


def _score(match: dict) -> tuple[int | None, int | None]:
    score = match.get("score") or {}
    for period in ("fullTime", "regularTime", "halfTime"):
        result = score.get(period) or {}
        home, away = result.get("home"), result.get("away")
        if home is not None and away is not None:
            return int(home), int(away)
    return None, None


class FootballDataProvider:
    """Implements the common provider interface using football-data.org v4."""

    def __init__(
        self,
        token: str | None = None,
        base_url: str | None = None,
    ) -> None:
        self._base = (base_url or settings.football_data_base_url).rstrip("/")
        self._client = httpx.AsyncClient(
            base_url=self._base,
            headers={"X-Auth-Token": token or settings.football_data_token},
            timeout=20.0,
            verify=ssl.create_default_context(),
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, params: dict | None = None) -> dict:
        response = await self._client.get(path, params=params or {})
        response.raise_for_status()
        try:
            body = response.json()
        except ValueError as exc:
            raise RuntimeError("football-data.org returned invalid JSON") from exc
        if not isinstance(body, dict):
            raise RuntimeError("football-data.org returned an unexpected response")
        return body

    async def upcoming_fixtures(self, within_hours: int = 72) -> list[FixtureDTO]:
        now = datetime.now(timezone.utc)
        cutoff = now + timedelta(hours=within_hours)
        # football-data.org treats dateTo as exclusive, so include the last UTC
        # calendar day touched by the requested window.
        date_to = cutoff.date() + timedelta(days=1)
        data = await self._get(
            "/matches",
            {
                "dateFrom": now.date().isoformat(),
                "dateTo": date_to.isoformat(),
                "limit": 500,
            },
        )

        fixtures: list[FixtureDTO] = []
        for match in data.get("matches") or []:
            if _status(str(match.get("status") or "")) != "UPCOMING":
                continue
            raw_date = match.get("utcDate")
            home = (match.get("homeTeam") or {}).get("name")
            away = (match.get("awayTeam") or {}).get("name")
            match_id = match.get("id")
            if not (raw_date and home and away and match_id is not None):
                continue
            try:
                kickoff = datetime.fromisoformat(str(raw_date).replace("Z", "+00:00"))
            except ValueError:
                continue
            if kickoff.tzinfo is None:
                kickoff = kickoff.replace(tzinfo=timezone.utc)
            kickoff = kickoff.astimezone(timezone.utc)
            if not now <= kickoff <= cutoff:
                continue
            competition = match.get("competition") or {}
            area = match.get("area") or {}
            competition_name = (
                competition.get("name") or competition.get("code") or "Football"
            )
            country = area.get("name")
            league = (
                f"{country} - {competition_name}"
                if country and country.lower() not in competition_name.lower()
                and country not in {"World", "Europe", "Africa"}
                else competition_name
            )
            fixtures.append(
                FixtureDTO(
                    external_fixture_id=f"{_ID_PREFIX}{match_id}",
                    league=league,
                    home_team=str(home),
                    away_team=str(away),
                    kickoff_at=kickoff,
                )
            )
        return fixtures

    async def odds_for(self, fixture: FixtureDTO) -> list[MarketQuote]:
        # football-data.org's free tier does not provide bookmaker odds.
        return []

    async def live_statuses(
        self, external_fixture_ids: list[str]
    ) -> list[LiveStatusDTO]:
        provider_ids = [
            value.removeprefix(_ID_PREFIX)
            for value in external_fixture_ids
            if value.startswith(_ID_PREFIX)
        ]
        if not provider_ids:
            return []

        data = await self._get("/matches", {"ids": ",".join(provider_ids)})
        statuses: list[LiveStatusDTO] = []
        for match in data.get("matches") or []:
            match_id = match.get("id")
            mapped_status = _status(str(match.get("status") or ""))
            if match_id is None or mapped_status is None:
                continue
            home_goals, away_goals = (
                _score(match) if mapped_status == "FINISHED" else (None, None)
            )
            statuses.append(
                LiveStatusDTO(
                    external_fixture_id=f"{_ID_PREFIX}{match_id}",
                    status=mapped_status,
                    home_goals=home_goals,
                    away_goals=away_goals,
                )
            )
        return statuses
