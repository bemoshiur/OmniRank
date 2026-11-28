"""Bing Webmaster Tools (spec 10.4): API-key client over the documented JSON endpoints.

* The key comes ONLY from the ``OMNIRANK_BING_API_KEY`` environment variable and is
  registered with ``redact()`` the moment it is read.
* Bing documents the key only as the ``apikey`` query parameter, so it has to travel in the
  query string. It is added by ``ApiClient`` at send time (never part of a URL OmniRank
  prints or logs), it can only be sent to ``ssl.bing.com`` (host allow-list, redirects not
  followed), and ``redact()`` masks ``apikey=...`` plus the registered value everywhere.
* Reads: sites, crawl stats, query stats, page stats, crawl issues, inbound-link counts,
  URL-submission quota. Writes (submit a sitemap/feed, submit URLs) are built as
  ``WriteAction``s for ``confirm_and_run``: printed first, dry run by default, y/N or
  ``--yes``, logged before sending. URL submission checks the live quota first and refuses
  more than the quota (or more than one 500-URL batch).
* "Import from Google Search Console" exists only in the Bing Webmaster UI; no API method
  was found, so ``gsc_import_guidance()`` prints the steps.
"""
from __future__ import annotations

import os
import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from .confirm import WriteAction
from .constants import (
    BING_API_HOSTS,
    BING_BASE,
    BING_KEY_PARAM,
    BING_MAX_URLS_PER_BATCH,
    BING_SOURCE,
)
from .http import ApiClient
from .secrets import redact, register_secret

ENV_BING_KEY = "OMNIRANK_BING_API_KEY"
MAX_FIELD = 2_000
MAX_LINK_PAGES = 50
_BING_DATE = re.compile(r"^/Date\((-?\d{1,15})(?:[+-]\d{4})?\)/\Z")
CRAWL_FIELDS = ("AllOtherCodes", "BlockedByRobotsTxt", "Code2xx", "Code301", "Code302",
                "Code4xx", "Code5xx", "ContainsMalware", "CrawlErrors", "CrawledPages",
                "InIndex", "InLinks")


_CONTROL = re.compile(r"[\x00-\x20\x7f]")


class BingError(Exception):
    def __init__(self, message: str):
        super().__init__(redact(message))


def api_key_from_env() -> str:
    key = os.environ.get(ENV_BING_KEY, "").strip()
    if not key:
        raise BingError(f"no Bing Webmaster API key: set {ENV_BING_KEY} (Bing Webmaster Tools "
                        "> Settings > API Access > API Key). It is read from the environment "
                        "only and never written anywhere.")
    register_secret(key)
    return key


def make_client(key: str, **kw) -> BingClient:
    register_secret(key)
    return BingClient(ApiClient(None, allowed_hosts=BING_API_HOSTS,
                                query_credential=(BING_KEY_PARAM, lambda: key), **kw))


def validate_site(site: str) -> str:
    try:
        parts = urlsplit(site or "")
        port = parts.port
    except ValueError:
        raise BingError(f"{str(site)[:80]!r} is not a valid site URL") from None
    if (parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc
            or parts.query or parts.fragment or _CONTROL.search(site)
            or len(site) > MAX_FIELD or port not in (None, 443, 80)):
        raise BingError(f"{str(site)[:80]!r} is not a site URL as Bing Webmaster Tools lists "
                        "it (https://example.com/)")
    return site


def in_site(site: str, url: str) -> bool:
    if not isinstance(url, str) or _CONTROL.search(url):
        return False
    try:
        s, u = urlsplit(site), urlsplit(url)
        sp, up = s.port, u.port
    except ValueError:
        return False
    if u.scheme != s.scheme or not u.hostname or "@" in u.netloc:
        return False
    if (u.hostname.casefold(), up) != ((s.hostname or "").casefold(), sp):
        return False
    prefix = s.path if s.path.endswith("/") else (s.path + "/" if s.path else "/")
    path = u.path or "/"
    return path.startswith(prefix) or path == s.path


def _num(value: object) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return value if value >= 0 else None


def _str(value: object) -> str | None:
    return value[:MAX_FIELD] if isinstance(value, str) else None


def parse_bing_date(value: object) -> str | None:
    """``/Date(1316156400000-0700)/`` -> ``2011-09-16`` (the local date Bing meant)."""
    m = _BING_DATE.match(value) if isinstance(value, str) else None
    if not m:
        return None
    try:
        ms = int(m.group(1))
        offset = value[len("/Date(") + len(m.group(1)):-2]
        when = datetime.fromtimestamp(ms / 1000, UTC)
        if offset:
            sign = 1 if offset[0] == "+" else -1
            when = when + sign * timedelta(hours=int(offset[1:3]), minutes=int(offset[3:5]))
        return when.date().isoformat()
    except (ValueError, OverflowError, OSError):
        return None


class BingClient:
    def __init__(self, api: ApiClient):
        self.api = api

    def _get(self, method: str, params: dict | None = None) -> object:
        data = self.api.request("GET", f"{BING_BASE}/{method}", params=params)
        if "d" not in data:
            raise BingError(f"the {method} response has no 'd' envelope ({BING_SOURCE})")
        return data["d"]

    def _list(self, method: str, site: str) -> list[dict]:
        value = self._get(method, {"siteUrl": validate_site(site)})
        if value is None:
            return []
        if not isinstance(value, list):
            raise BingError(f"the {method} response is not a list")
        return [v for v in value if isinstance(v, dict)]

    def sites(self) -> list[dict]:
        value = self._get("GetUserSites")
        if not isinstance(value, list):
            raise BingError("the GetUserSites response is not a list")
        return [{"url": _str(s.get("Url")),
                 "verified": s.get("IsVerified") if isinstance(s.get("IsVerified"), bool)
                 else None}
                for s in value if isinstance(s, dict) and isinstance(s.get("Url"), str)]

    def crawl_stats(self, site: str) -> list[dict]:
        out = []
        for row in self._list("GetCrawlStats", site):
            item = {"date": parse_bing_date(row.get("Date"))}
            item.update({k: _num(row.get(k)) for k in CRAWL_FIELDS})
            out.append(item)
        return out

    def _traffic(self, method: str, site: str) -> list[dict]:
        return [{"key": _str(r.get("Query")), "date": parse_bing_date(r.get("Date")),
                 "impressions": _num(r.get("Impressions")), "clicks": _num(r.get("Clicks")),
                 "avg_impression_position": _num(r.get("AvgImpressionPosition")),
                 "avg_click_position": _num(r.get("AvgClickPosition"))}
                for r in self._list(method, site)]

    def query_stats(self, site: str) -> list[dict]:
        return self._traffic("GetQueryStats", site)

    def page_stats(self, site: str) -> list[dict]:
        # GetPageStats returns the same QueryStats shape with the page URL in "Query"
        # (UNVERIFIED: the method page was not fetched; checked by shape at run time).
        return self._traffic("GetPageStats", site)

    def crawl_issues(self, site: str) -> list[dict]:
        return [{"url": _str(r.get("Url")), "http_code": _num(r.get("HttpCode")),
                 "issues": _num(r.get("Issues")), "in_links": _num(r.get("InLinks"))}
                for r in self._list("GetCrawlIssues", site)]

    def link_counts(self, site: str, *, max_pages: int = 5) -> dict:
        if not 1 <= max_pages <= MAX_LINK_PAGES:
            raise BingError(f"--max-pages must be 1..{MAX_LINK_PAGES}")
        site = validate_site(site)
        links: list[dict] = []
        total = None
        page = 0
        while page < max_pages:
            value = self._get("GetLinkCounts", {"siteUrl": site, "page": page})
            if not isinstance(value, dict) or not isinstance(value.get("Links", []), list):
                raise BingError("the GetLinkCounts response is not a LinkCounts object")
            total = _num(value.get("TotalPages"))
            for link in value.get("Links", []):
                if isinstance(link, dict) and isinstance(link.get("Url"), str):
                    links.append({"url": _str(link["Url"]), "count": _num(link.get("Count"))})
            page += 1
            if total is None or page >= total:
                break
        return {"links": links, "total_pages": total,
                "truncated": total is not None and page < total}

    def url_quota(self, site: str) -> dict:
        value = self._get("GetUrlSubmissionQuota", {"siteUrl": validate_site(site)})
        if not isinstance(value, dict):
            raise BingError("the URL submission quota could not be read; refusing to submit")
        daily, monthly = value.get("DailyQuota"), value.get("MonthlyQuota")
        for v in (daily, monthly):
            if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                raise BingError("the URL submission quota is not a pair of non-negative "
                                "integers; refusing to submit")
        return {"daily": daily, "monthly": monthly}

    def check_quota(self, site: str, n: int) -> dict:
        quota = self.url_quota(site)
        if n > quota["daily"]:
            raise BingError(f"{n} URL(s) exceed today's remaining Bing URL submission quota "
                            f"({quota['daily']}); nothing was sent. Submit the most important "
                            "ones, or use IndexNow / a sitemap for the rest.")
        if n > quota["monthly"]:
            raise BingError(f"{n} URL(s) exceed the remaining monthly Bing URL submission "
                            f"quota ({quota['monthly']}); nothing was sent.")
        return quota

    def execute(self, action: WriteAction) -> dict:
        # Writes are never retried: a 429/5xx is reported, not re-sent (a retried batch
        # could be submitted, and counted against the quota, twice). Reads still retry.
        return self.api.request(action.method, action.url, json_body=action.body,
                                max_retries=0)


KEY_NOTE = f"the API key is added as ?{BING_KEY_PARAM}=… at send time (never printed)"


def submit_feed_action(site: str, feed_url: str) -> WriteAction:
    site = validate_site(site)
    if not in_site(site, feed_url):
        raise BingError(f"the sitemap/feed {feed_url[:200]} is not under {site}")
    return WriteAction(connector="bing", action="SubmitFeed", method="POST",
                       url=f"{BING_BASE}/SubmitFeed",
                       summary=f"Submit the sitemap/feed {feed_url} to Bing for {site} "
                               f"({KEY_NOTE})",
                       body={"siteUrl": site, "feedUrl": feed_url})


def submit_urls_action(site: str, urls: Sequence[str]) -> WriteAction:
    site = validate_site(site)
    unique = list(dict.fromkeys(u for u in urls if u))
    if not unique:
        raise BingError("no URLs to submit")
    outside = [u for u in unique if not in_site(site, u)]
    if outside:
        raise BingError(f"{len(outside)} URL(s) are not under {site} (first: "
                        f"{outside[0][:200]}); nothing was sent")
    if len(unique) > BING_MAX_URLS_PER_BATCH:
        raise BingError(f"{len(unique)} URLs is more than one SubmitUrlBatch request allows "
                        f"({BING_MAX_URLS_PER_BATCH}); submit the most important ones (and "
                        "check the quota with `omnirank connect bing quota`)")
    # The JSON sample on Microsoft's SubmitUrlBatch page uses this exact path spelling.
    return WriteAction(connector="bing", action="SubmitUrlBatch", method="POST",
                       url=f"{BING_BASE}/SubmitUrlbatch",
                       summary=f"Submit {len(unique)} URL(s) to Bing for {site} ({KEY_NOTE})",
                       body={"siteUrl": site, "urlList": unique})


GSC_IMPORT_SOURCE = ("https://blogs.bing.com/webmaster/september-2019/"
                     "Import-sites-from-Search-Console-to-Bing-Webmaster-Tools")


def gsc_import_guidance() -> str:
    return (
        "Import sites from Google Search Console into Bing Webmaster Tools (guided; no Bing "
        "API method does this, so OmniRank sends nothing):\n"
        "  1. Sign in at https://www.bing.com/webmasters and open My Sites > Import.\n"
        "  2. Sign in with the Google account that owns the Search Console properties and "
        "allow access to the list of verified sites and sitemaps.\n"
        "  3. Pick the sites. Bing imports the verified sites and their sitemaps without a "
        "separate Bing verification (at most 100 sites per import).\n"
        "  4. Bing re-checks ownership through Search Console from time to time: if you "
        "revoke that access, verify the sites another way (meta tag, DNS).\n"
        "  5. Then create an API key (Settings > API Access) and set OMNIRANK_BING_API_KEY to "
        "use `omnirank connect bing ...`.\n"
        f"Source: {GSC_IMPORT_SOURCE} (checked 2026-11-29). Menu names may have changed; "
        "OmniRank cannot check the Bing UI.")
