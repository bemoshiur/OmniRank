"""Per-bot aggregation of parsed log records into the `omnirank logs` report.

Definitions (docs/logs.md):

* hits -- requests whose user-agent CLAIMS to be that crawler (``claimed_by_user_agent``);
* unique URLs -- distinct shown paths (query dropped unless ``--keep-query``);
* crawl frequency -- hits per UTC day, active days and the mean per active day;
* wasted crawl -- hits that got a redirect (301, 302, 303, 307, 308), a 4xx, a 5xx, or asked
  for a URL with a query string ("parameter URL"); a hit is counted once in ``total`` even
  when several apply. ``304 Not Modified`` is not waste.

Memory is bounded: at most MAX_TRACKED_PATHS distinct paths are tracked per bot. After that,
hits on paths already tracked are still counted, and hits on NEW paths are counted only in
``untracked_path_hits``; ``unique_urls`` is then a lower bound (``unique_urls_capped``), and
``top_paths`` ranks the tracked paths only.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from . import bots, privacy
from .ipranges import IpRanges
from .parse import FileStats, Record

REDIRECTS = frozenset({301, 302, 303, 307, 308})
MAX_TRACKED_PATHS = 100_000
VERIFICATION = ("verified", "mismatch", "unverifiable", "not_checked")


@dataclass
class _BotStats:
    bot: bots.Bot
    hits: int = 0
    paths: Counter = field(default_factory=Counter)
    statuses: Counter = field(default_factory=Counter)
    days: Counter = field(default_factory=Counter)
    verification: Counter = field(default_factory=Counter)
    wasted: Counter = field(default_factory=Counter)
    untracked_path_hits: int = 0


class Aggregator:
    def __init__(self, *, ranges: IpRanges | None = None, keep_query: bool = False,
                 top: int = 10, max_paths: int | None = None):
        self.ranges = ranges
        self.keep_query = keep_query
        self.top = top
        self.max_paths = MAX_TRACKED_PATHS if max_paths is None else max_paths
        self.other_hits = 0
        self._bots: dict[str, _BotStats] = {}

    def add(self, rec: Record) -> None:
        bot = bots.classify(rec.ua)
        if bot is None:
            self.other_hits += 1
            return
        st = self._bots.get(bot.token)
        if st is None:
            st = self._bots[bot.token] = _BotStats(bot)
        st.hits += 1
        shown, had_query = privacy.clean_target(rec.target, keep_query=self.keep_query)
        if shown in st.paths or len(st.paths) < self.max_paths:
            st.paths[shown] += 1
        else:
            st.untracked_path_hits += 1
        st.statuses[rec.status] += 1
        st.days[rec.day.isoformat()] += 1
        st.verification[self.ranges.check(bot.token, rec.ip) if self.ranges
                        else "not_checked"] += 1
        kinds = []
        if rec.status in REDIRECTS:
            kinds.append("redirect")
        if 400 <= rec.status <= 499:
            kinds.append("client_error")
        if 500 <= rec.status <= 599:
            kinds.append("server_error")
        if had_query:
            kinds.append("parameter")
        for kind in kinds:
            st.wasted[kind] += 1
        if kinds:
            st.wasted["total"] += 1

    @staticmethod
    def _bot_report(st: _BotStats, top: int) -> dict:
        days = dict(sorted(st.days.items()))
        classes: Counter = Counter()
        for code, n in st.statuses.items():
            classes[f"{code // 100}xx"] += n
        top_paths = sorted(st.paths.items(), key=lambda kv: (-kv[1], kv[0]))[:top]
        wasted = {k: st.wasted[k] for k in ("redirect", "client_error", "server_error",
                                            "parameter", "total")}
        wasted["share"] = round(wasted["total"] / st.hits, 4)
        return {
            "token": st.bot.token, "vendor": st.bot.vendor, "purpose": st.bot.purpose,
            "source": st.bot.source,
            "hits": st.hits, "claimed_by_user_agent": st.hits,
            "ip_verification": {k: st.verification[k] for k in VERIFICATION},
            "unique_urls": len(st.paths),
            "unique_urls_capped": st.untracked_path_hits > 0,
            "untracked_path_hits": st.untracked_path_hits,
            "status_codes": {str(k): v for k, v in sorted(st.statuses.items())},
            "status_classes": dict(sorted(classes.items())),
            "per_day": days, "active_days": len(days),
            "avg_hits_per_active_day": round(st.hits / len(days), 2),
            "first_day": next(iter(days)), "last_day": next(reversed(days)),
            "top_paths": [{"path": p, "hits": n} for p, n in top_paths],
            "wasted": wasted,
        }

    def report(self, files: list[FileStats]) -> dict:
        ordered = sorted(self._bots.values(), key=lambda s: (-s.hits, s.bot.token))
        by_purpose = {p: 0 for p in bots.PURPOSES}
        for st in ordered:
            by_purpose[st.bot.purpose] += st.hits
        ai_hits = sum(s.hits for s in ordered)
        totals = {"lines": sum(f.lines for f in files),
                  "records": ai_hits + self.other_hits,
                  "ai_hits": ai_hits, "other_hits": self.other_hits,
                  "malformed": sum(sum(f.malformed.values()) for f in files),
                  "non_request": sum(f.non_request for f in files)}
        method = ("user-agent + operator IP ranges for " + ", ".join(self.ranges.tokens())
                  if self.ranges and self.ranges.tokens() else "user-agent only")
        return {"totals": totals, "by_purpose": by_purpose,
                "verification": {"method": method, "reverse_dns": "not built"},
                "bots": [self._bot_report(s, self.top) for s in ordered]}
