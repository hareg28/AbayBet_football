"""Compact ``callback_data`` encoding.

Telegram limits callback payloads to 64 bytes, so we use a terse
colon-delimited format rather than JSON, e.g. ``mk:4821`` or ``cf:4821:100``.
"""
from __future__ import annotations

SEP = ":"
MAX_BYTES = 64

# Action codes
MENU = "menu"
UPCOMING = "up"      # up:<page>
MATCH = "m"          # m:<match_id>
MARKET_TYPE = "mt"   # mt:<match_id>:<1X2|OU|CS>
MARKET = "mk"        # mk:<market_id>
STAKE = "st"         # st:<market_id>:<stake>
CUSTOM_STAKE = "cst" # cst:<market_id>
CONFIRM = "cf"       # cf:<market_id>:<stake>
CANCEL = "cx"
MY_BETS = "mybets"
WALLET = "wal"
RULES = "rules"
LEAGUES = "lg"       # lg                -> list football leagues
LEAGUE = "lgm"       # lgm:<idx>:<page>  -> matches in one league
# "wr" (wr:<request_id>:approve|reject) is reserved by
# app.services.wallet_review for the admin wallet-request buttons.

MARKET_TYPE_CODES = {"1X2": "1X2", "OVER_UNDER": "OU", "CORRECT_SCORE": "CS"}
CODE_TO_MARKET_TYPE = {v: k for k, v in MARKET_TYPE_CODES.items()}


def encode(action: str, *parts: object) -> str:
    data = SEP.join([action, *(str(p) for p in parts)])
    if len(data.encode()) > MAX_BYTES:  # pragma: no cover - guard
        raise ValueError(f"callback_data too long: {data!r}")
    return data


def parse(data: str) -> tuple[str, list[str]]:
    chunks = data.split(SEP)
    return chunks[0], chunks[1:]
