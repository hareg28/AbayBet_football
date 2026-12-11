"""Shared AbayBet domain engines.

Pure, deterministic-friendly helpers for:
  * Multi-bet accumulator win bonus tiers
  * Early Cashout valuation
  * Aviator crash multiplier generator & settlement
  * Virtual Football match simulation
"""
from __future__ import annotations

import secrets
from decimal import Decimal, ROUND_HALF_UP

from app.utils.money import to_money

_RNG = secrets.SystemRandom()

# Multi-bet bonus tiers: (min_legs, bonus_percentage)
ACCUMULATOR_BONUS_TIERS: tuple[tuple[int, Decimal], ...] = (
    (15, Decimal("60")),
    (10, Decimal("35")),
    (7, Decimal("20")),
    (5, Decimal("10")),
    (3, Decimal("5")),
)

VIRTUAL_TEAMS: list[tuple[str, str]] = [
    ("Saint George", "ETH"),
    ("Ethiopia Bunna", "ETH"),
    ("Fasil Kenema", "ETH"),
    ("Hawassa City", "ETH"),
    ("Bahir Dar Kenema", "ETH"),
    ("Adama City", "ETH"),
    ("Defence Force", "ETH"),
    ("Sidama Coffee", "ETH"),
    ("Wolaita Dicha", "ETH"),
    ("Dire Dawa City", "ETH"),
    ("Arba Minch", "ETH"),
    ("Hadiya Hossana", "ETH"),
]


def accumulator_bonus_pct(leg_count: int) -> Decimal:
    """Return the HuluSport multi-bet bonus % for ``leg_count`` selections."""
    for threshold, pct in ACCUMULATOR_BONUS_TIERS:
        if leg_count >= threshold:
            return pct
    return Decimal("0")


def apply_accumulator_bonus(
    stake: Decimal, combined_odds: Decimal, leg_count: int
) -> tuple[Decimal, Decimal, Decimal]:
    """Return ``(base_payout, bonus_pct, total_payout)`` for an accumulator."""
    base_payout = to_money(stake * combined_odds)
    bonus_pct = accumulator_bonus_pct(leg_count)
    if bonus_pct <= 0:
        return base_payout, Decimal("0"), base_payout
    profit = base_payout - stake
    bonus_amount = to_money(max(Decimal("0"), profit) * bonus_pct / Decimal("100"))
    return base_payout, bonus_pct, to_money(base_payout + bonus_amount)


def calculate_cashout_offer(
    *,
    stake: Decimal,
    potential_payout: Decimal,
    leg_statuses: list[str] | None = None,
    match_statuses: list[str] | None = None,
) -> Decimal | None:
    """Compute a real-time early cashout offer for a PENDING ticket.

    Returns ``None`` if any leg has already lost or if no legs remain pending.
    """
    statuses = leg_statuses or ["PENDING"]
    m_statuses = match_statuses or ["UPCOMING"]
    if any(s == "LOST" for s in statuses):
        return None

    won_count = sum(1 for s in statuses if s == "WON")
    pending_count = sum(1 for s in statuses if s == "PENDING")
    if pending_count == 0:
        return None

    total = len(statuses)
    if won_count == 0:
        # Pre-match or live with no settled winning legs yet: ~88-90% of stake.
        live_count = sum(1 for ms in m_statuses if ms == "LIVE")
        factor = Decimal("0.85") if live_count > 0 else Decimal("0.90")
        return to_money(stake * factor)

    # Accumulator with >=1 WON leg: interpolate between stake and potential_payout.
    progress = Decimal(won_count) / Decimal(total)
    fair_value = stake + (potential_payout - stake) * (progress ** Decimal("1.35"))
    offer = to_money(fair_value * Decimal("0.88"))
    return max(to_money(stake * Decimal("0.50")), min(offer, to_money(potential_payout * Decimal("0.95"))))


def generate_aviator_crash_point() -> Decimal:
    """Sample a heavy-tailed Aviator crash multiplier (>= 1.00)."""
    # ~4% instant crash at 1.00x, otherwise inverse-uniform with 96% RTP.
    u = _RNG.random()
    if u < 0.04:
        return Decimal("1.00")
    raw = min(100.0, 0.96 / (1.0 - u))
    return Decimal(str(raw)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def generate_virtual_fixtures(count: int = 6) -> list[dict]:
    """Generate a round of Virtual Ethiopian Premier League fixtures."""
    pool = list(VIRTUAL_TEAMS)
    _RNG.shuffle(pool)
    fixtures = []
    for idx in range(min(count, len(pool) // 2)):
        home_name, _ = pool[idx * 2]
        away_name, _ = pool[idx * 2 + 1]
        h_odds = Decimal(str(round(_RNG.uniform(1.55, 3.20), 2)))
        d_odds = Decimal(str(round(_RNG.uniform(2.90, 3.80), 2)))
        a_odds = Decimal(str(round(_RNG.uniform(1.75, 4.40), 2)))
        o25 = Decimal(str(round(_RNG.uniform(1.65, 2.25), 2)))
        u25 = Decimal(str(round(_RNG.uniform(1.60, 2.20), 2)))
        btts_y = Decimal(str(round(_RNG.uniform(1.65, 2.10), 2)))
        btts_n = Decimal(str(round(_RNG.uniform(1.70, 2.15), 2)))
        fixtures.append({
            "id": idx + 1,
            "league": "Virtual Ethiopian Premier League",
            "home_team": home_name,
            "away_team": away_name,
            "markets": {
                "1X2": [
                    {"key": "HOME", "label": "1", "odds": f"{h_odds:.2f}"},
                    {"key": "DRAW", "label": "X", "odds": f"{d_odds:.2f}"},
                    {"key": "AWAY", "label": "2", "odds": f"{a_odds:.2f}"},
                ],
                "OVER_UNDER": [
                    {"key": "OVER_2.5", "label": "Over 2.5", "odds": f"{o25:.2f}"},
                    {"key": "UNDER_2.5", "label": "Under 2.5", "odds": f"{u25:.2f}"},
                ],
                "BTTS": [
                    {"key": "YES", "label": "GG", "odds": f"{btts_y:.2f}"},
                    {"key": "NO", "label": "NG", "odds": f"{btts_n:.2f}"},
                ],
            },
        })
    return fixtures


def simulate_virtual_match(home_odds: float, draw_odds: float, away_odds: float) -> tuple[int, int]:
    """Simulate a virtual football scoreline weighted by implied 1X2 probabilities."""
    inv_h = 1.0 / max(home_odds, 1.05)
    inv_d = 1.0 / max(draw_odds, 1.05)
    inv_a = 1.0 / max(away_odds, 1.05)
    total = inv_h + inv_d + inv_a
    r = _RNG.random() * total
    if r < inv_h:
        # Home win
        hg = _RNG.choices([1, 2, 3, 4], weights=[40, 35, 18, 7])[0]
        ag = _RNG.randrange(0, hg)
    elif r < inv_h + inv_d:
        # Draw
        hg = _RNG.choices([0, 1, 2, 3], weights=[30, 45, 20, 5])[0]
        ag = hg
    else:
        # Away win
        ag = _RNG.choices([1, 2, 3, 4], weights=[40, 35, 18, 7])[0]
        hg = _RNG.randrange(0, ag)
    return hg, ag
