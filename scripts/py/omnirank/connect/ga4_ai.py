"""`omnirank connect ga4 ai-referrals` (spec 13.4 B4): sessions, engaged sessions and key
events from AI-assistant referrers next to the Organic Search trend, over the last N days.

Two read-only Data API ``runReport`` calls through the existing ``Ga4Client`` (nothing new is
sent to Google; the same documented dimension/metric names):

1. ``date`` x ``sessionSource`` filtered to the session sources in ``data/ai_referrers.json``;
2. ``date`` filtered to the channel group ``Organic Search``.

The AI numbers are a LOWER BOUND (``ga4.LOWER_BOUND_CAVEAT``). The window ends YESTERDAY
(today's data is incomplete). Only aggregate numbers are read: no user-level data, no PII.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

from .. import clock
from . import ga4

MAX_DAYS = 365
MAX_ROWS = 100_000
_SINCE = re.compile(r"([1-9][0-9]{0,2})[dD]")
_GA4_DATE = re.compile(r"[0-9]{8}")
_METRICS = ("sessions", "engagedSessions", "keyEvents")


def parse_since(value: str) -> int:
    m = _SINCE.fullmatch(value or "")
    days = int(m.group(1)) if m else 0
    if not 1 <= days <= MAX_DAYS:
        raise ga4.Ga4Error(f"--since {str(value)[:20]!r} must be a number of days like 28d "
                           f"(1d..{MAX_DAYS}d)")
    return days


def window(days: int) -> tuple[str, str]:
    end = clock.today() - timedelta(days=1)
    start = end - timedelta(days=days - 1)
    return start.isoformat(), end.isoformat()


def _day(value: str, start: date, end: date) -> date | None:
    if not _GA4_DATE.fullmatch(value):
        return None
    try:
        d = date(int(value[:4]), int(value[4:6]), int(value[6:]))
    except ValueError:
        return None
    return d if start <= d <= end else None


def _zero() -> dict:
    return {m: 0 for m in _METRICS}


def _add(cell: dict, metrics: dict) -> None:
    for m in _METRICS:
        cell[m] += metrics.get(m, 0)


def ai_vs_organic(client: ga4.Ga4Client, property_id: str, days: int, referrers: dict
                  ) -> dict:
    prop = ga4.validate_property_id(property_id)
    start, end = window(days)
    d_start, d_end = date.fromisoformat(start), date.fromisoformat(end)
    _, _, ai_filter = ga4.preset("ai-referrals", referrers)
    _, _, organic_filter = ga4.preset("organic-landing")
    ai_res = client.run_report(prop, start, end, ["date", "sessionSource"], list(_METRICS),
                               dimension_filter=ai_filter, max_rows=MAX_ROWS)
    org_res = client.run_report(prop, start, end, ["date"], list(_METRICS),
                                dimension_filter=organic_filter, max_rows=MAX_ROWS)
    known = {s for e in referrers["entries"] for s in e["session_sources"]}
    daily = {(d_start + timedelta(days=i)).isoformat(): {"ai": _zero(), "organic": _zero()}
             for i in range(days)}
    skipped = 0
    ai_rows = []
    for row in ai_res.rows:
        day = _day(row["dimensions"].get("date", ""), d_start, d_end)
        source = row["dimensions"].get("sessionSource", "").lower()
        if day is None or source not in known:
            skipped += 1
            continue
        _add(daily[day.isoformat()]["ai"], row["metrics"])
        ai_rows.append(row)
    for row in org_res.rows:
        day = _day(row["dimensions"].get("date", ""), d_start, d_end)
        if day is None:
            skipped += 1
            continue
        _add(daily[day.isoformat()]["organic"], row["metrics"])
    ai_tot, org_tot = _zero(), _zero()
    for cell in daily.values():
        _add(ai_tot, cell["ai"])
        _add(org_tot, cell["organic"])
    summary = ga4.ai_referral_summary(ai_rows, referrers)
    trend = None
    if days >= 2:
        keys = list(daily)
        half = days // 2

        def part(ks: list[str]) -> dict:
            return {"start": ks[0], "end": ks[-1],
                    "ai_sessions": sum(daily[k]["ai"]["sessions"] for k in ks),
                    "organic_sessions": sum(daily[k]["organic"]["sessions"] for k in ks)}
        trend = {"first_half": part(keys[:half]), "second_half": part(keys[half:])}
    ratio = (round(ai_tot["sessions"] * 100 / org_tot["sessions"], 2)
             if org_tot["sessions"] else None)
    return {
        "property": prop, "report": "ai-referrals", "startDate": start, "endDate": end,
        "days": days, "lower_bound": True, "caveat": ga4.LOWER_BOUND_CAVEAT,
        "list_checked_on": referrers["checked_on"],
        "ai": {"totals": ai_tot, "by_assistant": summary["by_assistant"]},
        "organic": {"channel_group": "Organic Search", "totals": org_tot},
        "ai_sessions_per_100_organic": ratio,
        "trend": trend,
        "daily": [{"date": k, "ai_sessions": v["ai"]["sessions"],
                   "organic_sessions": v["organic"]["sessions"]} for k, v in daily.items()],
        "skipped_rows": skipped + ai_res.skipped + org_res.skipped,
        "truncated": ai_res.truncated or org_res.truncated,
        "thresholded": bool(ai_res.thresholded or org_res.thresholded),
        "requests": ai_res.requests + org_res.requests,
    }
