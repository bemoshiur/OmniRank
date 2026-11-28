"""Google Search Console REST client (spec 10.1). Read-only unless a write is confirmed.

Endpoints, scopes and the URL Inspection quota live in ``constants.py`` with the page they
were read from. Every response is validated field by field: a missing key, a wrong type or
a malformed row is skipped and counted (or is an error when the whole response is
unusable), never guessed. The Indexing API is refused for anything but JobPosting and
BroadcastEvent pages.
"""
from __future__ import annotations

import json
import math
import os
import re
import secrets
import time
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

from .. import clock

try:
    import fcntl
except ImportError:          # Windows: no flock; the replace is still atomic
    fcntl = None
from .confirm import ConfirmError, WriteAction, state_dir
from .constants import (
    INDEXING_API_ALLOWED_TYPES,
    INDEXING_API_SOURCE,
    QUOTA_SOURCE,
    QUOTA_TIMEZONE,
    SCOPE_GSC_WRITE,
    SEARCH_ANALYTICS_DIMENSIONS,
    SEARCH_ANALYTICS_MAX_ROW_LIMIT,
    SEARCH_ANALYTICS_TYPES,
    SITE_VERIFICATION_TOKEN_ENDPOINT,
    URL_INSPECTION_DAILY_LIMIT_PER_SITE,
    URL_INSPECTION_ENDPOINT,
    URL_INSPECTION_PER_MINUTE_LIMIT_PER_SITE,
    WEBMASTERS_BASE,
)
from .http import ApiClient, ApiError
from .secrets import redact

MAX_PROPERTY = 2048
MAX_KEY = 4096
MAX_FIELD = 500
QUOTA_FILE = "connect-quota.json"
QUOTA_LOCK = "connect-quota.lock"
MAX_ROWS_HARD = 1_000_000          # hard cap on --max-rows (40 full pages)
_DOMAIN = re.compile(r"^[^\s/:@?#\\]{1,253}\Z")
_FILE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,199}\Z")
_VALUE_TOKEN = re.compile(r"^[A-Za-z0-9_\-]{1,200}\Z")
_META_TAG = re.compile(r'^<meta name="google-site-verification" content="([A-Za-z0-9_\-]{1,200})"'
                       r"\s{0,3}/?>\Z")
DNS_PREFIX = "google-site-verification="


class GscError(Exception):
    def __init__(self, message: str):
        super().__init__(redact(message))


class IndexingApiRefused(GscError):
    pass


# --- rules --------------------------------------------------------------------------------------

def validate_property(site: str) -> str:
    """A Search Console property: ``https://host/path/`` (URL-prefix) or ``sc-domain:host``."""
    if not isinstance(site, str) or not site:
        raise GscError("a Search Console property is required (https://host/ or "
                       "sc-domain:host)")
    if len(site) > MAX_PROPERTY:
        raise GscError(f"the property is too long ({len(site)} characters)")
    if site.startswith("sc-domain:"):
        domain = site[len("sc-domain:"):]
        if not domain or not _DOMAIN.match(domain) or "." not in domain:
            raise GscError(f"{site!r}: sc-domain: needs a bare domain name such as "
                           "sc-domain:example.com")
        return site
    if any(c.isspace() for c in site):
        raise GscError(f"{site!r} is not a valid Search Console property")
    try:
        parts = urlsplit(site)
        parts.port                                   # noqa: B018 - raises on a bad port
    except ValueError:
        raise GscError(f"{site!r} is not a valid Search Console property") from None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise GscError(f"{site!r} is not a valid Search Console property: use a URL-prefix "
                       "property such as https://example.com/ or a Domain property such as "
                       "sc-domain:example.com")
    if not parts.path.endswith("/") or parts.query or parts.fragment:
        raise GscError(f"{site!r}: URL-prefix properties need a trailing slash and no query "
                       f"(for example {parts.scheme}://{parts.netloc}/); OmniRank does not "
                       "add it for you, because a different string is a different property")
    return site


def in_property(site: str, url: str) -> bool:
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    host = parts.hostname.casefold()
    if site.startswith("sc-domain:"):
        domain = site[len("sc-domain:"):].casefold()
        return host == domain or host.endswith("." + domain)
    sp = urlsplit(site)
    if (sp.scheme, (sp.hostname or "").casefold(), sp.port) != (parts.scheme, host, port):
        return False
    return (parts.path or "/").startswith(sp.path)


def assert_indexing_api_allowed(content_type: object) -> None:
    """The Indexing API is ONLY for JobPosting and BroadcastEvent-in-VideoObject pages."""
    value = content_type.strip() if isinstance(content_type, str) else ""
    allowed = {t.casefold(): t for t in INDEXING_API_ALLOWED_TYPES}
    if value.casefold() in allowed:
        return
    raise IndexingApiRefused(
        f"refusing to use the Google Indexing API for {str(content_type)[:60]!r}: Google "
        "allows it only for pages with JobPosting or BroadcastEvent (embedded in a "
        f"VideoObject) structured data ({INDEXING_API_SOURCE}). For every other page, submit "
        "a sitemap (`omnirank connect gsc sitemaps submit`) and let Google crawl it.")


def _enc(value: str) -> str:
    return quote(value, safe="")


def _str(value: object, limit: int = MAX_FIELD) -> str | None:
    return value[:limit] if isinstance(value, str) else None


def _num(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    value = float(value)
    return value if math.isfinite(value) and value >= 0 else None


# --- Search Analytics rows -------------------------------------------------------------------------

@dataclass(frozen=True)
class GscRow:
    dims: dict
    clicks: float
    impressions: float
    ctr: float
    position: float


def normalize_rows(raw: Iterable, dimensions: Sequence[str]) -> tuple[list[GscRow], int]:
    """Validated rows and the number skipped. Never repairs a row."""
    good: list[GscRow] = []
    bad = 0
    for item in raw:
        if not isinstance(item, dict):
            bad += 1
            continue
        keys = item.get("keys", [])
        if not isinstance(keys, list) or len(keys) != len(dimensions) or not all(
                isinstance(k, str) and len(k) <= MAX_KEY for k in keys):
            bad += 1
            continue
        clicks, imp, ctr, pos = (_num(item.get(k)) for k in ("clicks", "impressions", "ctr",
                                                             "position"))
        if None in (clicks, imp, ctr, pos) or ctr > 1.0:
            bad += 1
            continue
        good.append(GscRow(dict(zip(dimensions, keys, strict=True)), clicks, imp, ctr, pos))
    return good, bad


@dataclass
class QueryResult:
    rows: list[GscRow]
    skipped: int = 0
    truncated: bool = False
    requests: int = 0


def _iso(value: str, name: str) -> date:
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value or ""):
            raise ValueError
        return date.fromisoformat(value)
    except ValueError:
        raise GscError(f"{name} {str(value)[:20]!r} is not a YYYY-MM-DD date") from None


# --- client -------------------------------------------------------------------------------------

class GscClient:
    def __init__(self, api: ApiClient):
        self.api = api

    def _site_url(self, site: str) -> str:
        return f"{WEBMASTERS_BASE}/sites/{_enc(validate_property(site))}"

    def list_sites(self) -> list[dict]:
        data = self.api.request("GET", f"{WEBMASTERS_BASE}/sites")
        entries = data.get("siteEntry", [])
        if not isinstance(entries, list):
            raise GscError("the sites response has a 'siteEntry' that is not a list")
        out = []
        for e in entries:
            if isinstance(e, dict) and isinstance(e.get("siteUrl"), str):
                out.append({"siteUrl": e["siteUrl"][:MAX_PROPERTY],
                            "permissionLevel": _str(e.get("permissionLevel"), 60)})
        return out

    def get_site(self, site: str) -> dict:
        data = self.api.request("GET", self._site_url(site))
        return {"siteUrl": _str(data.get("siteUrl"), MAX_PROPERTY),
                "permissionLevel": _str(data.get("permissionLevel"), 60)}

    @staticmethod
    def _sitemap(e: dict) -> dict | None:
        if not isinstance(e, dict) or not isinstance(e.get("path"), str):
            return None
        contents = []
        raw = e.get("contents")
        for c in raw if isinstance(raw, list) else []:
            if isinstance(c, dict):
                contents.append({k: _str(c.get(k), 40) for k in ("type", "submitted",
                                                                 "indexed")})
        return {"path": e["path"][:MAX_PROPERTY],
                "lastSubmitted": _str(e.get("lastSubmitted"), 40),
                "lastDownloaded": _str(e.get("lastDownloaded"), 40),
                "isPending": e.get("isPending") if isinstance(e.get("isPending"), bool) else None,
                "errors": _str(e.get("errors"), 20), "warnings": _str(e.get("warnings"), 20),
                "contents": contents}

    def list_sitemaps(self, site: str) -> list[dict]:
        data = self.api.request("GET", f"{self._site_url(site)}/sitemaps")
        entries = data.get("sitemap", [])
        if not isinstance(entries, list):
            raise GscError("the sitemaps response has a 'sitemap' that is not a list")
        return [s for s in (self._sitemap(e) for e in entries) if s is not None]

    def get_sitemap(self, site: str, feedpath: str) -> dict:
        self._check_feed(site, feedpath)
        data = self.api.request("GET", f"{self._site_url(site)}/sitemaps/{_enc(feedpath)}")
        got = self._sitemap(data)
        if got is None:
            raise GscError("the sitemap response has no 'path'")
        return got

    @staticmethod
    def _check_feed(site: str, feedpath: str) -> None:
        validate_property(site)
        if not isinstance(feedpath, str) or len(feedpath) > MAX_PROPERTY or \
                not in_property(site, feedpath):
            raise GscError(f"the sitemap {str(feedpath)[:200]!r} is not under the property "
                           f"{site}; give its full URL on the same site")

    def sitemap_action(self, site: str, feedpath: str, kind: str) -> WriteAction:
        self._check_feed(site, feedpath)
        method = {"submit": "PUT", "delete": "DELETE"}[kind]
        verb = "Submit" if kind == "submit" else "Delete (remove from Search Console)"
        return WriteAction(
            connector="gsc", action=f"sitemaps.{kind}", method=method,
            url=f"{self._site_url(site)}/sitemaps/{_enc(feedpath)}",
            summary=f"{verb} sitemap {feedpath} for property {site}",
            body=None, scopes=(SCOPE_GSC_WRITE,))

    def execute(self, action: WriteAction) -> dict:
        return self.api.request(action.method, action.url, json_body=action.body)

    def query(self, site: str, start: str, end: str, dimensions: Sequence[str], *,
              search_type: str = "web", row_limit: int = SEARCH_ANALYTICS_MAX_ROW_LIMIT,
              max_rows: int = 100_000, data_state: str | None = None) -> QueryResult:
        url = f"{self._site_url(site)}/searchAnalytics/query"
        d_start, d_end = _iso(start, "--start"), _iso(end, "--end")
        if d_start > d_end:
            raise GscError(f"--end {end} is before --start {start}; the end must be on or "
                           "after the start")
        if d_end > clock.today():
            raise GscError(f"--end {end} is in the future (today is {clock.today()})")
        dims = list(dimensions)
        for dim in dims:
            if dim not in SEARCH_ANALYTICS_DIMENSIONS:
                raise GscError(f"unknown dimension {str(dim)[:40]!r}; use "
                               f"{', '.join(SEARCH_ANALYTICS_DIMENSIONS)}")
        if len(set(dims)) != len(dims):
            raise GscError("a dimension cannot be grouped by twice")
        if search_type not in SEARCH_ANALYTICS_TYPES:
            raise GscError(f"unknown search type {str(search_type)[:40]!r}; use "
                           f"{', '.join(SEARCH_ANALYTICS_TYPES)}")
        if isinstance(row_limit, bool) or not 1 <= row_limit <= SEARCH_ANALYTICS_MAX_ROW_LIMIT:
            raise GscError(f"row limit must be 1..{SEARCH_ANALYTICS_MAX_ROW_LIMIT}")
        if isinstance(max_rows, bool) or not 1 <= max_rows <= MAX_ROWS_HARD:
            raise GscError(f"max_rows must be 1..{MAX_ROWS_HARD}")
        if data_state not in (None, "final", "all"):
            raise GscError("data state must be 'final' or 'all'")
        body: dict = {"startDate": start, "endDate": end, "dimensions": dims,
                      "type": search_type}
        if data_state:
            body["dataState"] = data_state
        result = QueryResult(rows=[])
        start_row = 0
        while True:
            want = min(row_limit, max_rows - start_row)
            data = self.api.request("POST", url,
                                    json_body={**body, "startRow": start_row, "rowLimit": want})
            result.requests += 1
            raw = data.get("rows", [])
            if not isinstance(raw, list):
                raise GscError("the Search Analytics response has 'rows' that is not a list")
            raw = raw[:want]
            good, bad = normalize_rows(raw, dims)
            result.rows.extend(good)
            result.skipped += bad
            start_row += len(raw)
            if len(raw) < want:
                return result
            if start_row >= max_rows:
                result.truncated = True
                return result

    def inspect(self, site: str, url: str, language: str | None = None) -> dict:
        validate_property(site)
        if not in_property(site, url):
            raise GscError(f"{url[:200]!r} is not under the property {site}")
        body = {"inspectionUrl": url, "siteUrl": site}
        if language:
            body["languageCode"] = language
        # max_retries=0: a retried inspection would spend Google's daily quota without the
        # local count seeing it; a 429 or 5xx stops or records the URL instead.
        data = self.api.request("POST", URL_INSPECTION_ENDPOINT, json_body=body, max_retries=0)
        res = data.get("inspectionResult")
        if not isinstance(res, dict):
            raise GscError("the URL Inspection response has no 'inspectionResult' object")
        idx = res.get("indexStatusResult")
        idx = idx if isinstance(idx, dict) else {}
        rich = res.get("richResultsResult")
        rich = rich if isinstance(rich, dict) else {}
        mobile = res.get("mobileUsabilityResult")
        mobile = mobile if isinstance(mobile, dict) else {}
        items = rich.get("detectedItems")
        types = [i["richResultType"][:80] for i in (items if isinstance(items, list) else [])
                 if isinstance(i, dict) and isinstance(i.get("richResultType"), str)]
        summary = {k: _str(idx.get(k)) for k in (
            "verdict", "coverageState", "robotsTxtState", "indexingState", "lastCrawlTime",
            "pageFetchState", "googleCanonical", "userCanonical")}
        summary.update({"richResultsVerdict": _str(rich.get("verdict"), 40),
                        "richResultTypes": types,
                        # Google marks mobileUsabilityResult deprecated (checked 2026-11-29)
                        "mobileUsabilityVerdict": _str(mobile.get("verdict"), 40),
                        "inspectionResultLink": _str(res.get("inspectionResultLink"), 1000)})
        return summary

    def verification_token(self, site: str, method: str) -> str:
        validate_property(site)
        method = (method or "").upper()
        if site.startswith("sc-domain:"):
            if method != "DNS_TXT":
                raise GscError("a Domain property (sc-domain:) can only be verified with the "
                               "DNS_TXT method")
            payload_site = {"type": "INET_DOMAIN", "identifier": site[len("sc-domain:"):]}
        else:
            if method not in ("FILE", "META"):
                raise GscError("a URL-prefix property is verified here with the FILE or META "
                               "method (DNS_TXT is for sc-domain: properties)")
            payload_site = {"type": "SITE", "identifier": site}
        data = self.api.request("POST", SITE_VERIFICATION_TOKEN_ENDPOINT,
                                json_body={"site": payload_site, "verificationMethod": method})
        token = data.get("token")
        if not isinstance(token, str) or not token:
            raise GscError("the Site Verification API returned no token")
        return token[:1000]


# --- verification instructions ---------------------------------------------------------------------

def verification_instructions(site: str, method: str, token: str) -> str:
    validate_property(site)
    method = (method or "").upper()
    tail = ("NOT VERIFIED YET. Google confirms ownership only when you press Verify in Search "
            "Console (https://search.google.com/search-console) after the token is live; "
            "OmniRank does not call the verify endpoint and never reports a property as "
            "verified. Once verified, `omnirank connect gsc sites` lists it with its "
            "permission level. Keep the token in place: Google re-checks it, and removing it "
            "loses verification.")
    if method == "FILE":
        if not _FILE_TOKEN.match(token or "") or ".." in token:
            raise GscError("unexpected FILE token shape from the API (refusing to build a path "
                           "from it)")
        return "\n".join([
            f"Method: HTML file, property {site}",
            f"  Create a file named {token} so that it is served at {site}{token}",
            ("  Google's API page does not state the file's content. The safest route is to "
             "download the file from Search Console's 'HTML file' method and upload it "
             "unchanged. (Commonly observed content, UNVERIFIED: the single line "
             f"`google-site-verification: {token}`.)"),
            "  " + tail])
    if method == "META":
        m = _META_TAG.match(token or "")
        content = m.group(1) if m else (token if _VALUE_TOKEN.match(token or "") else None)
        if content is None:
            raise GscError("unexpected META token shape from the API (refusing to build a tag "
                           "from it)")
        tag = f'<meta name="google-site-verification" content="{content}" />'
        return "\n".join([f"Method: HTML meta tag, property {site}",
                          f"  Add this inside <head> of the home page ({site}):",
                          f"    {tag}", "  " + tail])
    if method == "DNS_TXT":
        value = token[len(DNS_PREFIX):] if (token or "").startswith(DNS_PREFIX) else token
        if not _VALUE_TOKEN.match(value or ""):
            raise GscError("unexpected DNS_TXT token shape from the API")
        domain = site[len("sc-domain:"):] if site.startswith("sc-domain:") else \
            urlsplit(site).hostname
        return "\n".join([f"Method: DNS TXT record, domain {domain}",
                          "  At your DNS provider add a TXT record:",
                          "    host/name: @ (or leave blank)",
                          f"    value:     {DNS_PREFIX}{value}",
                          "  DNS changes can take time to propagate.", "  " + tail])
    raise GscError(f"unknown verification method {method[:20]!r}; use FILE, META or DNS_TXT")


GUIDANCE_SOURCE = "https://support.google.com/webmasters/answer/9008080"


def verification_guidance(site: str, method: str) -> str:
    """GA / GTM verification: printed guidance only. No token exists for these methods, and
    OmniRank cannot see your Analytics or Tag Manager account, so it cannot confirm them."""
    validate_property(site)
    method = (method or "").upper()
    if site.startswith("sc-domain:"):
        raise GscError("Google Analytics and Google Tag Manager verification are not available "
                       "for Domain properties (sc-domain:); use DNS_TXT")
    tail = ("NOT VERIFIED YET. This is guidance only: OmniRank cannot confirm it, because it "
            "cannot see your Analytics or Tag Manager account. Choose this method in Search "
            "Console (https://search.google.com/search-console) and press Verify there. "
            f"Requirements as Google's help page states them ({GUIDANCE_SOURCE}, checked "
            "2026-11-29).")
    if method == "ANALYTICS":
        return "\n".join([
            f"Method: Google Analytics tracking code (guidance), property {site}",
            "  - The non-logged-in home page must contain the analytics.js or gtag.js snippet.",
            "  - The snippet must be in the <head> section, not <body>.",
            "  - You need \"edit\" rights on the Google Analytics account used by that page.",
            "  " + tail])
    if method == "TAG_MANAGER":
        return "\n".join([
            f"Method: Google Tag Manager container snippet (guidance), property {site}",
            "  - Use the Tag Manager container snippet exactly as provided; do not modify it.",
            "  - The <noscript> part goes immediately after the opening <body> tag (only HTML",
            "    comments may sit between them).",
            "  - You need Publish or Admin permission on that container.",
            "  " + tail])
    raise GscError(f"unknown guidance method {method[:20]!r}; use ANALYTICS or TAG_MANAGER")


# --- URL Inspection quota --------------------------------------------------------------------------

def quota_day() -> str:
    """The quota day. OMNIRANK_AS_OF pins it (tests); otherwise the Pacific-time date."""
    if os.environ.get(clock.ENV_VAR, "").strip():
        return clock.today().isoformat()
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(QUOTA_TIMEZONE)
    except Exception:  # noqa: BLE001 - no tz database: fixed UTC-8 (the earlier reset)
        tz = timezone(timedelta(hours=-8))
    return datetime.now(UTC).astimezone(tz).date().isoformat()


class InspectionQuota:
    """A local, per-property, per-day count of URL Inspection requests.

    It counts only requests made by OmniRank from this project directory; other tools using
    the same property share Google's quota without appearing here, so Google may still
    answer 429 first -- which also stops the batch.
    """

    def __init__(self, root: str | Path, limit: int = URL_INSPECTION_DAILY_LIMIT_PER_SITE):
        self.root = Path(root)
        self.limit = limit

    @property
    def path(self) -> Path:
        return self.root / ".omnirank" / QUOTA_FILE

    def _load(self) -> dict:
        try:
            d = state_dir(self.root, create=False)
        except ConfirmError as exc:
            raise GscError(f"quota file: {exc}") from None
        path = d / QUOTA_FILE
        if path.is_symlink():
            raise GscError(f"the quota file {path} is a symlink; refusing")
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            raise GscError(f"the local quota file {path} is unreadable, so today's URL "
                           "Inspection count is unknown; refusing to inspect. Delete it only "
                           "if you know no inspections ran today.") from None
        table = data.get("url-inspection") if isinstance(data, dict) else None
        if not isinstance(table, dict) or not all(
                isinstance(v, dict) and isinstance(v.get("date"), str) and
                isinstance(v.get("count"), int) and not isinstance(v.get("count"), bool) and
                v["count"] >= 0 for v in table.values()):
            raise GscError(f"the local quota file {path} is malformed, so today's URL "
                           "Inspection count is unknown; refusing to inspect")
        return data

    def used(self, site: str) -> int:
        entry = self._load().get("url-inspection", {}).get(site)
        return entry["count"] if entry and entry["date"] == quota_day() else 0

    def remaining(self, site: str) -> int:
        return max(0, self.limit - self.used(site))

    def consume(self, site: str) -> None:
        """Count one request. Read-modify-write runs under an exclusive lock (POSIX
        ``flock``; no lock on platforms without ``fcntl``), and the new file is written to a
        fresh O_EXCL temp file and moved into place with ``os.replace`` (atomic; never
        through a symlink)."""
        try:
            d = state_dir(self.root)
        except ConfirmError as exc:
            raise GscError(f"quota file: {exc}") from None
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        try:
            lock = os.open(d / QUOTA_LOCK, os.O_RDWR | os.O_CREAT | nofollow, 0o600)
        except OSError as exc:
            raise GscError(f"cannot open the quota lock in {d}: {exc.strerror or exc}") from None
        try:
            if fcntl is not None:
                fcntl.flock(lock, fcntl.LOCK_EX)
            data = self._load() or {"url-inspection": {}}
            table = data.setdefault("url-inspection", {})
            today = quota_day()
            entry = table.get(site)
            count = entry["count"] if entry and entry["date"] == today else 0
            table[site] = {"date": today, "count": count + 1}
            tmp = d / f".{QUOTA_FILE}.{secrets.token_hex(8)}.tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow, 0o600)
            try:
                os.write(fd, json.dumps(data, indent=2, sort_keys=True).encode("utf-8"))
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(tmp, d / QUOTA_FILE)
        finally:
            if fcntl is not None:
                fcntl.flock(lock, fcntl.LOCK_UN)
            os.close(lock)


class MinuteLimiter:
    def __init__(self, max_calls: int = URL_INSPECTION_PER_MINUTE_LIMIT_PER_SITE, *,
                 now: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep, window: float = 60.0):
        self.max_calls, self.window = max_calls, window
        self._now, self._sleep = now, sleep
        self._calls: deque[float] = deque()

    def wait(self) -> None:
        t = self._now()
        while self._calls and self._calls[0] <= t - self.window:
            self._calls.popleft()
        if len(self._calls) >= self.max_calls:
            self._sleep(self._calls[0] + self.window - t)
            t = self._now()
            while self._calls and self._calls[0] <= t - self.window:
                self._calls.popleft()
        self._calls.append(t)


@dataclass
class BatchResult:
    results: list[dict] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)
    not_inspected: list[str] = field(default_factory=list)
    outside_property: list[str] = field(default_factory=list)
    stopped_reason: str = ""


STOP_STATUSES = frozenset({401, 403, 429})


def inspect_batch(client: GscClient, site: str, urls: Sequence[str], *,
                  quota: InspectionQuota, max_urls: int,
                  limiter: MinuteLimiter | None = None) -> BatchResult:
    """Inspect URLs in the given (priority) order; stop at --max, the quota or a 401/403/429."""
    validate_property(site)
    limiter = limiter or MinuteLimiter()
    res = BatchResult()
    candidates: list[str] = []
    for url in dict.fromkeys(u.strip() for u in urls if isinstance(u, str) and u.strip()):
        (candidates if in_property(site, url) else res.outside_property).append(url)
    for i, url in enumerate(candidates):
        if len(res.results) + len(res.errors) >= max_urls:
            res.stopped_reason = f"reached --max {max_urls}"
            res.not_inspected = candidates[i:]
            break
        if quota.remaining(site) <= 0:
            res.stopped_reason = (
                f"the daily URL Inspection quota is used up for {site} ({quota.limit} per "
                f"property per day per {QUOTA_SOURCE}, counted locally in {quota.path}); "
                "stopping instead of retrying")
            res.not_inspected = candidates[i:]
            break
        quota.consume(site)
        limiter.wait()
        try:
            res.results.append({"url": url, **client.inspect(site, url)})
        except ApiError as exc:
            if exc.status in STOP_STATUSES or exc.status is None:
                res.stopped_reason = f"stopped: HTTP {exc.status}: {exc}"
                res.not_inspected = candidates[i:]
                break
            res.errors.append({"url": url, "error": str(exc)[:500]})
        except GscError as exc:
            res.errors.append({"url": url, "error": str(exc)[:500]})
    return res
