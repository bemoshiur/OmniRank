"""Fetch competitor (and owner) pages for a brief through the SSRF-safe fetch layer.

The guard is the MCP server's, imported unchanged: ``mcp_server.EgressPolicy`` (http/https
only, no user info, canonical hosts, every resolved address must be public: loopback,
private, link-local/metadata, CGNAT, ULA, NAT64/6to4/Teredo-wrapped private addresses are
refused) and ``mcp_server.GuardedTransport`` (the same check at connect time against DNS
rebinding, a byte cap and a per-request deadline on the body; environment proxies unused).

On top of that, per page:

* the URL is checked by the policy BEFORE anything is sent (no request, not even
  robots.txt, for a refused target);
* robots.txt of every origin is fetched once and obeyed for the ``OmniRank`` user-agent;
  4xx means "no rules"; 5xx, a network error or an unreachable file means DO NOT fetch
  (RFC 9309 section 2.3.1.4); rules this Python's robots parser cannot evaluate exactly
  (see ``omnirank.robots``) also mean do not fetch;
* redirects are never followed by httpx; up to ``MAX_REDIRECTS`` hops are followed here and
  every hop is re-checked (policy and robots) before it is requested;
* only ``text/html`` / ``application/xhtml+xml`` bodies are used;
* one wall-clock budget covers every request made by one fetcher.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx

from ..fetch import USER_AGENT
from ..mcp_server import EgressPolicy, GuardedTransport, PolicyError
from ..robots import disallowed_urls
from . import constants as C

MAX_REDIRECTS = 3
ROBOTS_AGENT = "OmniRank"
_HTML_TYPES = ("text/html", "application/xhtml+xml")

# Tests replace this with a fake resolver; None means the system resolver.
DEFAULT_RESOLVER: Callable[[str], list[str]] | None = None


@dataclass(frozen=True)
class PageResult:
    url: str
    ok: bool
    final_url: str = ""
    html: str = ""
    reason: str = ""


class _Skip(Exception):
    pass


class PageFetcher:
    def __init__(self, *, resolver: Callable[[str], list[str]] | None = None,
                 max_bytes: int = C.MAX_PAGE_BYTES,
                 request_deadline_s: float = C.PAGE_FETCH_DEADLINE_S,
                 deadline_s: float = C.TOTAL_FETCH_BUDGET_S,
                 monotonic: Callable[[], float] = time.monotonic):
        resolver = resolver if resolver is not None else DEFAULT_RESOLVER
        self.policy = EgressPolicy(resolver=resolver, max_response_bytes=max_bytes,
                                   fetch_deadline=request_deadline_s)
        self._client = httpx.Client(transport=GuardedTransport(self.policy),
                                    follow_redirects=False, timeout=request_deadline_s,
                                    headers={"User-Agent": USER_AGENT})
        self._monotonic = monotonic
        self._deadline = monotonic() + deadline_s
        self._budget = deadline_s
        self._robots: dict[str, str | None] = {}

    def close(self) -> None:
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # --- one request ------------------------------------------------------------------------
    def _check(self, url: str) -> None:
        if self._monotonic() > self._deadline:
            raise _Skip(f"skipped: the {self._budget:g}s time budget for fetching pages is "
                        "used up")
        try:
            self.policy.check_url(url)
        except PolicyError as exc:
            raise _Skip(f"blocked: {exc}") from None

    def _request(self, url: str) -> httpx.Response:
        self._check(url)
        try:
            resp = self._client.get(url)
        except httpx.HTTPError as exc:
            text = str(exc)
            if "blocked by omnirank" in text:
                raise _Skip(f"blocked: {text[:300]}") from None
            if "larger than" in text:
                raise _Skip(f"skipped: response larger than {self.policy.max_response_bytes} "
                            "bytes") from None
            raise _Skip(f"fetch failed: {type(exc).__name__}") from None
        return resp

    def _follow(self, url: str, *, robots: bool) -> tuple[str, httpx.Response]:
        current = url
        for _hop in range(MAX_REDIRECTS + 1):
            self._check(current)
            if robots:
                self._obey_robots(current)
            resp = self._request(current)
            if resp.is_redirect:
                location = resp.headers.get("Location", "")
                if not location:
                    raise _Skip(f"HTTP {resp.status_code} redirect without a Location")
                current = urljoin(current, location)
                continue
            return current, resp
        raise _Skip(f"skipped: more than {MAX_REDIRECTS} redirects")

    # --- robots.txt -------------------------------------------------------------------------
    def _robots_text(self, url: str) -> str | None:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            try:
                _final, resp = self._follow(origin + "/robots.txt", robots=False)
            except _Skip:
                self._robots[origin] = None
            else:
                if resp.status_code == 200:
                    self._robots[origin] = resp.text
                elif 400 <= resp.status_code < 500:
                    self._robots[origin] = ""
                else:
                    self._robots[origin] = None
        return self._robots[origin]

    def _obey_robots(self, url: str) -> None:
        text = self._robots_text(url)
        if text is None:
            raise _Skip("skipped: robots.txt could not be read (server error or unreachable)"
                        ", so the page is not fetched")
        if not text:
            return
        verdict = disallowed_urls(text, [url], agent=ROBOTS_AGENT)
        if not verdict.evaluated:
            raise _Skip(f"skipped: robots.txt rules could not be evaluated exactly on this "
                        f"Python ({verdict.reason}); not fetched")
        if verdict.disallowed:
            raise _Skip("skipped: robots.txt disallows OmniRank for this URL")

    # --- public -----------------------------------------------------------------------------
    def get_page(self, url: str) -> PageResult:
        try:
            final, resp = self._follow(url, robots=True)
        except _Skip as exc:
            return PageResult(url, False, reason=str(exc))
        if not 200 <= resp.status_code < 300:
            return PageResult(url, False, final, reason=f"HTTP {resp.status_code}")
        ctype = resp.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if ctype not in _HTML_TYPES:
            return PageResult(url, False, final,
                              reason=f"not an HTML page ({ctype[:60] or 'no content type'})")
        try:
            body = resp.text
        except (UnicodeDecodeError, LookupError):
            return PageResult(url, False, final, reason="body could not be decoded")
        return PageResult(url, True, final, body)
