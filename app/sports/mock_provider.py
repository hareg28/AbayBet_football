"""Deterministic offline sports feed.

Used for local development and beta testing (``SPORTS_PROVIDER=mock``). It
needs no API key and produces stable fixtures/odds so the full bet → settle
lifecycle can be exercised end-to-end.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

from app.sports.provider import FixtureDTO, LiveStatusDTO, MarketQuote

MATCH_DURATION_MIN = 105  # 90' + injury/HT buffer, per house rules

_LEAGUE_TEAMS: dict[str, list[str]] = {
    "Ethiopian Premier League": [
        "Saint George", "Ethiopia Bunna", "Fasil Kenema", "Hawassa City",
        "Bahir Dar Kenema", "Adama City", "Defence Force", "Sidama Coffee",
    ],
    "England - Premier League": [
        "Arsenal", "Liverpool", "Manchester City", "Chelsea",
        "Manchester United", "Tottenham", "Newcastle", "Aston Villa",
    ],
    "Spain - La Liga": [
        "Real Madrid", "Barcelona", "Atletico Madrid", "Real Sociedad",
        "Athletic Bilbao", "Villarreal", "Sevilla", "Real Betis",
    ],
    "Italy - Serie A": [
        "Inter Milan", "AC Milan", "Juventus", "Napoli",
        "AS Roma", "Atalanta", "Lazio", "Fiorentina",
    ],
    "Germany - Bundesliga": [
        "Bayern Munich", "Borussia Dortmund", "RB Leipzig", "Bayer Leverkusen",
        "Eintracht Frankfurt", "VfB Stuttgart",
    ],
    "France - Ligue 1": [
        "Paris Saint-Germain", "Marseille", "Monaco", "Lyon", "Lille", "Nice",
    ],
    "Portugal - Primeira Liga": [
        "Benfica", "Porto", "Sporting CP", "Braga",
    ],
    "Netherlands - Eredivisie": [
        "Ajax", "PSV Eindhoven", "Feyenoord", "AZ Alkmaar",
    ],
    "Turkey - Super Lig": [
        "Galatasaray", "Fenerbahce", "Besiktas", "Trabzonspor",
    ],
    "Brazil - Serie A": [
        "Flamengo", "Palmeiras", "Atletico Mineiro", "Sao Paulo",
    ],
    "Argentina - Liga Profesional": [
        "River Plate", "Boca Juniors", "Racing Club", "Independiente",
    ],
    "Saudi Arabia - Pro League": [
        "Al Hilal", "Al Nassr", "Al Ittihad", "Al Ahli",
    ],
    "USA - MLS": [
        "Inter Miami", "LAFC", "LA Galaxy", "Columbus Crew",
    ],
    "UEFA Champions League": [
        "Real Madrid", "Manchester City", "Bayern Munich", "Arsenal",
        "Inter Milan", "Barcelona", "Paris Saint-Germain", "Liverpool",
    ],
    "CAF Champions League": [
        "Al Ahly", "Mamelodi Sundowns", "Esperance Tunis",
        "Wydad AC", "TP Mazembe", "Young Africans",
    ],
    # --- Additional national leagues so every country in the picker has fixtures. ---
    "Scotland - Premiership": [
        "Celtic", "Rangers", "Aberdeen", "Hearts",
    ],
    "Belgium - Pro League": [
        "Club Brugge", "Anderlecht", "Gent", "Genk",
    ],
    "Greece - Super League": [
        "Olympiacos", "Panathinaikos", "AEK Athens", "PAOK",
    ],
    "Austria - Bundesliga": [
        "RB Salzburg", "Sturm Graz", "LASK", "Rapid Wien",
    ],
    "Switzerland - Super League": [
        "Young Boys", "Basel", "Zurich", "Servette",
    ],
    "Denmark - Superliga": [
        "Copenhagen", "Midtjylland", "Brondby", "Nordsjaelland",
    ],
    "Poland - Ekstraklasa": [
        "Legia Warsaw", "Lech Poznan", "Rakow Czestochowa", "Gornik Zabrze",
    ],
    "Croatia - HNL": [
        "Dinamo Zagreb", "Hajduk Split", "Rijeka", "Osijek",
    ],
    "Serbia - SuperLiga": [
        "Red Star Belgrade", "Partizan", "Vojvodina", "Cukaricki",
    ],
    "Egypt - Premier League": [
        "Al Ahly", "Zamalek", "Pyramids FC", "Ismaily",
    ],
    "Morocco - Botola Pro": [
        "Raja Casablanca", "Wydad AC", "FAR Rabat", "RS Berkane",
    ],
    "Tunisia - Ligue 1": [
        "Esperance Tunis", "Club Africain", "CS Sfaxien", "Etoile Sahel",
    ],
    "Algeria - Ligue 1": [
        "CR Belouizdad", "MC Alger", "JS Kabylie", "ES Setif",
    ],
    "Nigeria - NPFL": [
        "Enyimba", "Kano Pillars", "Enugu Rangers", "Rivers United",
    ],
    "Ghana - Premier League": [
        "Hearts of Oak", "Asante Kotoko", "Aduana Stars", "Medeama",
    ],
    "Kenya - Premier League": [
        "Gor Mahia", "Tusker", "Bandari", "Sofapaka",
    ],
    "Tanzania - Ligi Kuu Bara": [
        "Simba SC", "Young Africans", "Azam FC", "Namungo",
    ],
    "Uganda - Premier League": [
        "Vipers SC", "KCCA", "Express FC", "URA",
    ],
    "South Africa - Premier Division": [
        "Mamelodi Sundowns", "Kaizer Chiefs", "Orlando Pirates", "SuperSport United",
    ],
    "Ivory Coast - Ligue 1": [
        "ASEC Mimosas", "Africa Sports", "FC San Pedro", "SOA",
    ],
    "Senegal - Ligue 1": [
        "Generation Foot", "Jaraaf", "Casa Sports", "Teungueth",
    ],
    "Japan - J1 League": [
        "Urawa Reds", "Yokohama F. Marinos", "Vissel Kobe", "Kashima Antlers",
    ],
    "South Korea - K League 1": [
        "Ulsan HD", "Jeonbuk Motors", "FC Seoul", "Pohang Steelers",
    ],
    "Mexico - Liga MX": [
        "Club America", "Tigres UANL", "Monterrey", "Guadalajara",
    ],
    "Colombia - Primera A": [
        "Atletico Nacional", "Junior", "Millonarios", "Deportivo Cali",
    ],
    "Chile - Primera Division": [
        "Colo-Colo", "Universidad de Chile", "Universidad Catolica", "Cobresal",
    ],
    "Qatar - Stars League": [
        "Al Sadd", "Al Duhail", "Al Rayyan", "Al Gharafa",
    ],
    "Iran - Persian Gulf Pro League": [
        "Persepolis", "Esteghlal", "Sepahan", "Tractor",
    ],
    "India - Indian Super League": [
        "Mohun Bagan", "Mumbai City", "Bengaluru FC", "Kerala Blasters",
    ],
}
_LEAGUES = list(_LEAGUE_TEAMS.keys())
_SCORES = [(h, a) for h in range(5) for a in range(5)]


def _h(*parts: object) -> int:
    """Stable integer hash of the given parts."""
    raw = "|".join(str(p) for p in parts).encode()
    return int.from_bytes(hashlib.sha256(raw).digest()[:8], "big")


def _fixed_odds(seed: int, lo: float, hi: float) -> Decimal:
    """Deterministic decimal odds in ``[lo, hi]`` to 2 dp."""
    span = hi - lo
    value = lo + (seed % 10000) / 10000.0 * span
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class MockProvider:
    """Implements :class:`app.sports.provider.SportsProvider`."""

    async def upcoming_fixtures(self, within_hours: int = 72) -> list[FixtureDTO]:
        now = datetime.now(timezone.utc)
        fixtures: list[FixtureDTO] = []
        days = max(1, within_hours // 24)
        for day in range(days):
            for slot, hour in enumerate((13, 15, 17, 19, 21)):
                kickoff = (now + timedelta(days=day)).replace(
                    hour=hour, minute=0, second=0, microsecond=0
                )
                if kickoff <= now + timedelta(minutes=5):
                    continue
                for l_idx in range(4):
                    # Rotate through *every* league so no country-linked league
                    # is left without fixtures.
                    league = _LEAGUES[((day * 5 + slot) * 4 + l_idx) % len(_LEAGUES)]
                    teams = _LEAGUE_TEAMS[league]
                    ext_id = f"mock-{kickoff.date().isoformat()}-{slot}-{l_idx}"
                    seed = _h(ext_id)
                    home = teams[seed % len(teams)]
                    away = teams[(seed // 7 + 1) % len(teams)]
                    if away == home:
                        away = teams[(seed // 7 + 2) % len(teams)]
                    fixtures.append(
                        FixtureDTO(
                            external_fixture_id=ext_id,
                            league=league,
                            home_team=home,
                            away_team=away,
                            kickoff_at=kickoff,
                        )
                    )
        return fixtures

    async def odds_for(self, fixture: FixtureDTO) -> list[MarketQuote]:
        seed = _h(fixture.external_fixture_id, "odds")
        quotes: list[MarketQuote] = []

        # --- 1X2: bias toward a favourite by seeding home/draw/away prices. ---
        home_odds = _fixed_odds(seed, 1.40, 3.20)
        draw_odds = _fixed_odds(seed + 1, 2.90, 4.20)
        away_odds = _fixed_odds(seed + 2, 1.60, 5.50)
        quotes += [
            MarketQuote("1X2", "HOME", home_odds),
            MarketQuote("1X2", "DRAW", draw_odds),
            MarketQuote("1X2", "AWAY", away_odds),
        ]

        # --- Double Chance: two-outcome cover of the 1X2 result. ---
        quotes += [
            MarketQuote("DOUBLE_CHANCE", "1X", _fixed_odds(seed + 30, 1.10, 1.45)),
            MarketQuote("DOUBLE_CHANCE", "12", _fixed_odds(seed + 31, 1.15, 1.50)),
            MarketQuote("DOUBLE_CHANCE", "X2", _fixed_odds(seed + 32, 1.12, 1.48)),
        ]

        # --- Both Teams To Score. ---
        quotes += [
            MarketQuote("BTTS", "YES", _fixed_odds(seed + 40, 1.55, 2.05)),
            MarketQuote("BTTS", "NO", _fixed_odds(seed + 41, 1.65, 2.25)),
        ]

        # --- Asian Handicap (-1.5 / +1.5) & Odd/Even goals. ---
        quotes += [
            MarketQuote("HANDICAP", "HOME_-1.5", _fixed_odds(seed + 50, 2.10, 4.20), Decimal("-1.5")),
            MarketQuote("HANDICAP", "AWAY_+1.5", _fixed_odds(seed + 51, 1.25, 1.85), Decimal("1.5")),
            MarketQuote("ODD_EVEN", "ODD", _fixed_odds(seed + 52, 1.85, 1.98)),
            MarketQuote("ODD_EVEN", "EVEN", _fixed_odds(seed + 53, 1.82, 1.95)),
        ]

        # --- Over/Under on 1.5, 2.5 and 3.5 goal lines. ---
        for i, line in enumerate(("1.5", "2.5", "3.5")):
            over = _fixed_odds(seed + 10 + i, 1.35, 2.60)
            under = _fixed_odds(seed + 20 + i, 1.35, 2.60)
            quotes.append(MarketQuote("OVER_UNDER", f"OVER_{line}", over, Decimal(line)))
            quotes.append(
                MarketQuote("OVER_UNDER", f"UNDER_{line}", under, Decimal(line))
            )

        # --- Correct Score: 0-0..4-4 plus OTHER, high-odds longshots. ---
        for h, a in _SCORES:
            key = f"{h}-{a}"
            base = Decimal("5.00") + Decimal(h + a) * Decimal("2.50")
            jitter = Decimal((seed + _h(key)) % 500) / Decimal("100")
            quotes.append(
                MarketQuote("CORRECT_SCORE", key, (base + jitter).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP))
            )
        quotes.append(MarketQuote("CORRECT_SCORE", "OTHER", Decimal("26.00")))
        return quotes

    async def live_statuses(
        self, external_fixture_ids: list[str]
    ) -> list[LiveStatusDTO]:
        now = datetime.now(timezone.utc)
        out: list[LiveStatusDTO] = []
        for ext_id in external_fixture_ids:
            # Reconstruct the kickoff from the deterministic fixture id
            # (format: "mock-YYYY-MM-DD-<slot>").
            try:
                prefix, slot_str = ext_id.rsplit("-", 1)
                day = datetime.fromisoformat(prefix.removeprefix("mock-")).replace(
                    tzinfo=timezone.utc
                )
                kickoff = day.replace(hour=(13, 15, 17, 19)[int(slot_str)])
            except (ValueError, IndexError):
                continue
            final_home, final_away = _SCORES[_h(ext_id, "final") % len(_SCORES)]
            elapsed = (now - kickoff).total_seconds() / 60
            if elapsed < 0:
                out.append(LiveStatusDTO(ext_id, "UPCOMING", None, None))
            elif elapsed >= MATCH_DURATION_MIN:
                out.append(LiveStatusDTO(ext_id, "FINISHED", final_home, final_away))
            else:
                progress = elapsed / MATCH_DURATION_MIN
                out.append(
                    LiveStatusDTO(
                        ext_id,
                        "LIVE",
                        int(final_home * progress),
                        int(final_away * progress),
                    )
                )
        return out
