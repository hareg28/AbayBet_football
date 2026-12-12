"""On-demand fixture and odds feed check for administrators."""
from __future__ import annotations

import httpx

from app.config import settings
from app.sports import get_odds_provider, get_provider
from app.sports.api_football import ApiFootballResponseError
from app.sports.sportsgameodds import SportsGameOddsResponseError

# Providers that call a real, keyed API (as opposed to the offline mock feed).
_KEYED_PROVIDERS = {
    "api_football": "api_football_key",
    "football_data": "football_data_token",
    "sportsgameodds": "odds_api_key",
}

_ODDS_SAMPLE_SIZE = 12


async def provider_health() -> dict[str, str | int | None]:
    """Check the configured provider without exposing credentials.

    For a keyed provider, probe a few upcoming fixtures because prices may not
    yet be published for the next single event. Mock mode is reported
    distinctly.
    """
    provider_name = settings.sports_provider
    is_live = provider_name in _KEYED_PROVIDERS
    if is_live and not getattr(settings, _KEYED_PROVIDERS[provider_name]):
        return {
            "provider": provider_name,
            "status": "missing_key",
            "fixtures": 0,
            "odds_quotes": 0,
            "message": f"{_KEYED_PROVIDERS[provider_name].upper()} is not configured.",
        }

    provider = get_provider()
    odds_provider = get_odds_provider()
    try:
        fixtures = await provider.upcoming_fixtures(within_hours=168)
        fixture_source = provider_name
        if not fixtures and odds_provider is not provider:
            # Report the working alternate feed rather than saying odds were
            # unchecked when the primary fixture account is down.
            fixtures = await odds_provider.upcoming_fixtures(within_hours=168)
            if fixtures:
                fixture_source = "sportsgameodds"
        if not fixtures:
            return {
                "provider": provider_name,
                "status": "no_fixtures",
                "fixtures": 0,
                "odds_quotes": 0,
                "message": (
                    "Provider request succeeded, but no fixtures were returned; "
                    "odds could not be checked."
                ),
            }

        if provider_name == "football_data" and not settings.odds_api_key:
            return {
                "provider": provider_name,
                "fixture_source": fixture_source,
                "odds_source": None,
                "status": "no_odds_provider",
                "fixtures": len(fixtures),
                "odds_quotes": 0,
                "fixtures_checked_for_odds": 0,
                "message": (
                    "football-data.org provides fixtures and scores, not bookmaker odds. "
                    "Set ODDS_API_KEY for a supported odds feed to publish bettable matches."
                ),
            }

        checked_quotes = 0
        checked_fixtures = 0
        fixtures_with_odds = 0
        last_odds_source = None
        for fixture in fixtures[:_ODDS_SAMPLE_SIZE]:
            checked_fixtures += 1
            quotes = await odds_provider.odds_for(fixture)
            checked_quotes += len(quotes)
            source = provider_name if odds_provider is provider else "sportsgameodds"
            if not quotes and odds_provider is not provider:
                quotes = await provider.odds_for(fixture)
                checked_quotes += len(quotes)
                source = provider_name
            if quotes:
                fixtures_with_odds += 1
                last_odds_source = source

        if fixtures_with_odds:
            return {
                "provider": provider_name,
                "odds_source": last_odds_source,
                "fixture_source": fixture_source,
                "status": (
                    "fallback_ok"
                    if fixture_source != provider_name
                    else "ok" if is_live else "mock"
                ),
                "fixtures": len(fixtures),
                "odds_quotes": checked_quotes,
                "fixtures_checked_for_odds": checked_fixtures,
                "fixtures_with_odds": fixtures_with_odds,
                "message": (
                    "Primary fixture feed returned no events; the alternate fixture and odds feed is working."
                    if fixture_source != provider_name
                    else f"Live odds found for {fixtures_with_odds} of {checked_fixtures} checked fixtures."
                    if is_live
                    else "Mock fixtures and odds are active; live API is not being used."
                ),
            }

        return {
            "provider": provider_name,
            "status": "no_odds" if is_live else "mock_no_odds",
            "fixtures": len(fixtures),
            "odds_quotes": checked_quotes,
            "fixtures_checked_for_odds": checked_fixtures,
            "message": (
                f"Fixture request succeeded, but no odds were found for the "
                f"{checked_fixtures} fixtures checked. The odds provider may not "
                "cover these leagues or event names."
                if is_live
                else "Mock provider returned no odds for the fixtures checked."
            ),
        }
    except (ApiFootballResponseError, SportsGameOddsResponseError) as exc:
        return {
            "provider": provider_name,
            "status": "error",
            "fixtures": 0,
            "odds_quotes": 0,
            "message": f"Provider rejected the request: {exc}.",
        }
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        if code in {401, 403}:
            detail = f"Provider rejected the API key or plan (HTTP {code})."
        elif code == 429:
            detail = "Provider request limit reached (HTTP 429)."
        else:
            detail = f"Provider returned HTTP {code}."
        return {
            "provider": provider_name,
            "status": "error",
            "fixtures": 0,
            "odds_quotes": 0,
            "message": detail,
        }
    except httpx.RequestError as exc:
        message = str(exc).lower()
        detail = (
            "Secure TLS certificate verification failed on this computer."
            if "certificate verify failed" in message
            else "Could not connect to the configured provider."
        )
        return {
            "provider": provider_name,
            "status": "connection_error",
            "fixtures": 0,
            "odds_quotes": 0,
            "message": detail,
        }
    except Exception as exc:  # noqa: BLE001 - report a safe diagnostic to admins
        return {
            "provider": provider_name,
            "status": "error",
            "fixtures": 0,
            "odds_quotes": 0,
            "message": f"Provider check failed ({type(exc).__name__}).",
        }
