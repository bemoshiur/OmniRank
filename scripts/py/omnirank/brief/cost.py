"""Cost estimate for the one paid SERP call a brief makes, printed BEFORE anything is sent
(the pattern of ``omnirank.track.cost``: dated, sourced, UNVERIFIED when not read on an
official page; an unknown price is refused, never guessed)."""
from __future__ import annotations

import math
import re

from . import constants as C

_USD = re.compile(r"\d{1,6}(?:\.\d{1,6})?")


class CostError(Exception):
    pass


def parse_usd(text: str, flag: str) -> float:
    if not isinstance(text, str) or not _USD.fullmatch(text.strip()):
        raise CostError(f"{flag} must be a US dollar amount like 0.002")
    value = float(text)
    if not (math.isfinite(value) and 0 < value <= C.MAX_COST_HARD_LIMIT_USD):
        raise CostError(f"{flag} must be more than 0 and at most {C.MAX_COST_HARD_LIMIT_USD:g}")
    return value


def estimate(provider: str, *, top: int, price_per_query: float | None) -> dict:
    if provider == "serper":
        credits = 2 if top > 10 else 1
        if price_per_query is not None:
            usd, source, verified = price_per_query, "your --price-per-query", True
        else:
            usd = credits * C.SERPER_USD_PER_CREDIT
            source, verified = C.SERPER_PRICE_SOURCE, False
        return {"provider": provider, "queries": 1, "credits": credits, "usd": usd,
                "source": source, "verified": verified,
                "checked_on": C.PROVIDER_FACTS_CHECKED_ON, "endpoint": C.SERPER_URL}
    if provider == "dataforseo":
        known = price_per_query is not None
        return {"provider": provider, "queries": 1, "credits": None,
                "usd": price_per_query if known else None,
                "source": "your --price-per-query" if known else C.DATAFORSEO_PRICE_NOTE,
                "verified": known, "checked_on": C.PROVIDER_FACTS_CHECKED_ON,
                "endpoint": C.DATAFORSEO_URL}
    raise CostError(f"no paid call for provider {provider!r}")


def format_estimate(est: dict) -> str:
    usd = "unknown" if est["usd"] is None else f"~${est['usd']:.4f}"
    flag = "" if est["verified"] else "  UNVERIFIED price"
    head = (f"Cost estimate (before anything is sent): 1 paid SERP query to "
            f"{est['provider']} ({est['endpoint']}): {usd}{flag}")
    lines = [head]
    if est["credits"]:
        lines.append(f"  {est['credits']} credit(s) for this query (more than 10 results "
                     "is said to cost 2 credits).")
    lines.append(f"  Price source: {est['source']}; checked {est['checked_on']}.")
    if est["provider"] == "serper":
        lines.append(f"  Endpoint: {C.SERPER_AUTH_NOTE}.")
    lines.append("  Fetching the result pages afterwards is free (plain HTTP GETs, robots.txt "
                 "respected). Check current prices on the provider's own page.")
    return "\n".join(lines)
