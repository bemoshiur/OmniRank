"""Fetch competitor (and owner) pages for a brief through the SSRF-safe fetch layer.

The guard is the MCP server's, imported unchanged through ``brief/egress.py``: the policy (http/https
only, no user info, canonical hosts, every resolved address must be public: loopback,
private, link-local/metadata, CGNAT, ULA, NAT64/6to4/Teredo-wrapped private addresses are
refused) and its guarded transport (the same check at connect time against DNS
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
* the request asks for ``Accept-Encoding: identity``; a response that arrives with any other
  ``Content-Encoding`` (gzip, deflate, br, zstd, ...) is refused WITHOUT decoding it, so a
  compression bomb never expands. The body (identity-encoded only, so never decompressed) is read incrementally and
  reading stops as soon as more than ``max_bytes`` bytes have arrived; text is decoded from
  those capped bytes only;
* only ``text/html`` / ``application/xhtml+xml`` bodies are used;
* ``Accept-Encoding: identity`` is sent and the body is read RAW (never decompressed); a
  response that still carries a non-identity ``Content-Encoding`` (gzip/deflate/br, a
  decompression bomb) is refused without decoding a byte, so the byte cap is a cap on the
  bytes that are parsed. Reading stops as soon as the cap is passed;
* one wall-clock budget covers every request made by one fetcher.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx

from ..fetch import USER_AGENT
from ..robots import disallowed_urls
from . import constants as C
from .egress import EgressPolicy, GuardedTransport, PolicyError, policy_message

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


@dataclass(frozen=True)
class _Resp:
    status_code: int
    headers: httpx.Headers
    body: bytes
    encoding: str | None

    @property
    def is_redirect(self) -> bool:
        return 300 <= self.status_code < 400 and self.status_code not in (304,)

    @property
    def text(self) -> str:
        try:
            return self.body.decode(self.encoding or "utf-8", errors="replace")
        except LookupError:
            return self.body.decode("utf-8", errors="replace")


@dataclass(frozen=True)
class _Resp:
    status: int
    headers: httpx.Headers
    body: bytes
    encoding: str | None

    @property
    def is_redirect(self) -> bool:
        return 300 <= self.status < 400

    def text(self) -> str:
        enc = self.encoding or "utf-8"
        try:
            return self.body.decode(enc, errors="replace")
        except LookupError:
            return self.body.decode("utf-8", errors="replace")


class PageFetcher:
    def __init__(self, *, resolver: Callable[[str], list[str]] | None = None,
                 max_bytes: int = C.MAX_PAGE_BYTES,
                 request_deadline_s: float = C.PAGE_FETCH_DEADLINE_S,
                 deadline_s: float = C.TOTAL_FETCH_BUDGET_S,
                 monotonic: Callable[[], float] = time.monotonic):
        resolver = resolver if resolver is not None else DEFAULT_RESOLVER
        self.max_bytes = max_bytes
        # The transport's raw-byte budget is one byte above ours, so our decoded cap (equal to
        # the raw cap: bodies are never decompressed) is the one that reports.
        self.policy = EgressPolicy(resolver=resolver, max_response_bytes=max_bytes + 1,
                                   fetch_deadline=request_deadline_s)
        self._client = httpx.Client(transport=GuardedTransport(self.policy),
                                    follow_redirects=False, timeout=request_deadline_s,
                                    headers={"User-Agent": USER_AGENT,
                                             "Accept-Encoding": "gzip, deflate"})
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
            raise _Skip(f"blocked: {policy_message(exc)}") from None

    def _too_big(self) -> _Skip:
        return _Skip(f"skipped: response larger than {self.max_bytes} bytes")

    def _request(self, url: str) -> _Resp:
        self._check(url)
        try:
            with self._client.stream("GET", url) as resp:
                status, headers = resp.status_code, resp.headers
                coding = headers.get("Content-Encoding", "").strip().lower()
                if coding not in ("", "identity", "gzip", "x-gzip", "deflate"):
                    raise _Skip(f"skipped: response encoding {policy_message(coding)[:40]!r} "
                                "refused (the shared egress layer only decodes gzip/deflate, "
                                "and counts DECODED bytes against the size cap)")
                if 300 <= status < 400:
                    return _Resp(status, headers, b"", None)
                length = headers.get("Content-Length", "")
                if length.isdigit() and int(length) > self.max_bytes:
                    raise self._too_big()
                buf = bytearray()
                for chunk in resp.iter_bytes():   # identity only: no decompression
                    buf += chunk
                    if len(buf) > self.max_bytes:
                        raise self._too_big()
                return _Resp(status, headers, bytes(buf), resp.charset_encoding)
        except httpx.HTTPError as exc:
            text = str(exc)
            if "blocked by omnirank" in text:
                raise _Skip(f"blocked: {policy_message(text)}") from None
            if "larger than" in text:
                raise self._too_big() from None
            if "Content-Encoding" in text:
                raise _Skip("skipped: response encoding refused (not offered, and its "
                            "decoded size cannot be bounded)") from None
            raise _Skip(f"fetch failed: {type(exc).__name__}") from None

    def _follow(self, url: str, *, robots: bool) -> tuple[str, _Resp]:
        current = url
        for _hop in range(MAX_REDIRECTS + 1):
            self._check(current)
            if robots:
                self._obey_robots(current)
            resp = self._request(current)
            if resp.is_redirect:
                location = resp.headers.get("Location", "")
                if not location:
                    raise _Skip(f"HTTP {resp.status} redirect without a Location")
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
                if resp.status == 200:
                    self._robots[origin] = resp.text()
                elif 400 <= resp.status < 500:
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
        if not 200 <= resp.status < 300:
            return PageResult(url, False, final, reason=f"HTTP {resp.status}")
        ctype = resp.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if ctype not in _HTML_TYPES:
            return PageResult(url, False, final,
                              reason=f"not an HTML page ({ctype[:60] or 'no content type'})")
        return PageResult(url, True, final, resp.text())
