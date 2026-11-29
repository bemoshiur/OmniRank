"""The scanner's HTTP surface as ONE pure function, so it can run behind the stdlib server
(``omnirank scanner serve``) or be wrapped as a serverless/worker handler.

``handle_request(method, path, query, headers, body, *, client_ip=None)`` returns
``(status, [(header, value), ...], body_bytes)``. Routes (exact path allow-list; GET and
HEAD only):

* ``GET /``             minimal HTML form (``?url=`` pre-fills it; ``?id=`` shows a stored
                        result, every value HTML-escaped; no scripts; strict CSP)
* ``GET /scan?url=``    run (or reuse) a scan, JSON
* ``GET /r/<id>``       a stored result by its content-hash id, JSON
* ``GET /badge.svg?url=|id=``  shields-style badge with the Readiness band

Nothing is logged about who asked (no access log, no telemetry); errors are logged by
exception type only.
"""
from __future__ import annotations

import html
import json
import math
import re
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from urllib.parse import parse_qsl

from . import badge as badge_mod
from . import engine
from .cache import ResultCache
from .limits import RateLimiter

MAX_PATH = 2048
MAX_QUERY = 4096
MAX_HEADER_BYTES = 16 * 1024
MAX_HEADERS = 100
MAX_QUERY_FIELDS = 10
RESULT_TTL = 15 * 60          # a site is scanned at most once per TTL; later asks reuse it
BADGE_MAX_AGE = 3600
_ID = re.compile(r"[0-9a-f]{32}")
_RESULT_PATH = re.compile(r"/r/([0-9a-f]{32})")
_CTRL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")

COMMON_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("X-Frame-Options", "DENY"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
)
CSP_JSON = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
CSP_HTML = ("default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
            "base-uri 'none'; frame-ancestors 'none'")
CSP_SVG = "default-src 'none'; style-src 'unsafe-inline'"
Response = tuple[int, list[tuple[str, str]], bytes]


def _log_default(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _text(value: object, limit: int = 500) -> str:
    s = _CTRL.sub("", str(value))
    if len(s) > limit:
        s = s[:limit] + "…"
    return html.escape(s, quote=True)


def _default_scan_rate(clock) -> RateLimiter:
    # Per client IP: 3 scans at once, then one every 2 minutes. Whole service: 20 at
    # once, then 30 per minute. Results are reused per site for RESULT_TTL.
    return RateLimiter(per_ip_capacity=3, per_ip_refill=1 / 120, global_capacity=20,
                       global_refill=0.5, clock=clock)


def _default_request_rate(clock) -> RateLimiter:
    return RateLimiter(per_ip_capacity=60, per_ip_refill=1.0, global_capacity=600,
                       global_refill=50.0, clock=clock)


class ScannerService:
    def __init__(self, *, limits: engine.ScanLimits | None = None,
                 resolver: Callable[[str], list[str]] | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 scan_rate: RateLimiter | None = None,
                 request_rate: RateLimiter | None = None,
                 max_concurrent: int = 2,
                 cache: ResultCache | None = None,
                 log: Callable[[str], None] | None = None):
        self.limits = limits or engine.ScanLimits()
        self._resolver = resolver
        self._clock = clock
        self._scan_rate = scan_rate or _default_scan_rate(clock)
        self._request_rate = request_rate or _default_request_rate(clock)
        self._slots = threading.BoundedSemaphore(max_concurrent)
        self._cache = cache or ResultCache(clock=clock)
        self._refusals: OrderedDict[str, tuple[float, int, str, str]] = OrderedDict()
        self._lock = threading.Lock()
        self._log = log or _log_default
        self._policy = engine.ScanPolicy(resolver=resolver)

    # -- responses -------------------------------------------------------------------

    @staticmethod
    def _response(status: int, ctype: str, body: bytes, csp: str,
                  extra: Iterable[tuple[str, str]] = (),
                  cache: str = "no-store") -> Response:
        headers = [("Content-Type", ctype), ("Content-Length", str(len(body))),
                   ("Cache-Control", cache), ("Content-Security-Policy", csp),
                   *COMMON_HEADERS, *extra]
        return status, headers, body

    def _json(self, status: int, payload: object | bytes, extra=(), cache="no-store"):
        body = payload if isinstance(payload, bytes) else json.dumps(
            payload, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        return self._response(status, "application/json; charset=utf-8", body, CSP_JSON,
                              (("Access-Control-Allow-Origin", "*"), *extra), cache)

    def _error(self, status: int, code: str, message: str, extra=()):
        return self._json(status, {"error": {"code": code, "message": message}}, extra)

    def _html(self, status: int, body: str):
        return self._response(status, "text/html; charset=utf-8", body.encode("utf-8"),
                              CSP_HTML)

    def _svg(self, status: int, label: str, message: str, color: str, cache: str,
             extra=()):
        body = badge_mod.badge_svg(label, message, color).encode("utf-8")
        return self._response(status, "image/svg+xml; charset=utf-8", body, CSP_SVG,
                              (("Cross-Origin-Resource-Policy", "cross-origin"), *extra),
                              cache)

    @staticmethod
    def _retry(seconds: float) -> tuple[tuple[str, str], ...]:
        value = 3600 if math.isinf(seconds) else max(1, math.ceil(seconds))
        return (("Retry-After", str(min(value, 3600))),)

    # -- entry point -----------------------------------------------------------------

    def handle_request(self, method: str, path: str, query: str, headers, body: bytes,
                       *, client_ip: str | None = None) -> Response:
        try:
            status, hdrs, out = self._handle(method, path, query, headers, body,
                                             client_ip or "unknown")
        except Exception as exc:  # noqa: BLE001 - nothing internal ever reaches a client
            self._log(f"omnirank scanner: internal error ({type(exc).__name__})")
            status, hdrs, out = self._error(500, "internal", "internal error")
        return status, hdrs, (b"" if method == "HEAD" else out)

    def _handle(self, method, path, query, headers, body, ip) -> Response:
        items = list(headers.items()) if hasattr(headers, "items") else list(headers or ())
        if len(items) > MAX_HEADERS or \
                sum(len(str(k)) + len(str(v)) + 4 for k, v in items) > MAX_HEADER_BYTES:
            return self._error(431, "headers-too-large", "request headers too large")
        if not isinstance(path, str) or not isinstance(query, str) or \
                len(path) > MAX_PATH or len(query) > MAX_QUERY:
            return self._error(414, "uri-too-long", "request URI too long")
        if method not in ("GET", "HEAD"):
            return self._error(405, "method-not-allowed", "only GET and HEAD are supported",
                               (("Allow", "GET, HEAD"),))
        if body:
            return self._error(413, "body-not-allowed", "requests must not have a body")
        ok, retry = self._request_rate.allow(ip)
        if not ok:
            return self._error(429, "rate-limited", "too many requests; try later",
                               self._retry(retry))
        m = _RESULT_PATH.fullmatch(path)
        if path not in ("/", "/scan", "/badge.svg") and not m:
            return self._error(404, "not-found", "not found")
        try:
            params = parse_qsl(query, keep_blank_values=True, strict_parsing=False,
                               encoding="utf-8", errors="strict",
                               max_num_fields=MAX_QUERY_FIELDS)
        except ValueError:
            return self._error(400, "bad-request", "malformed query string")
        keys = [k for k, _ in params]
        if len(keys) != len(set(keys)):
            return self._error(400, "bad-request", "a query parameter is repeated")
        q = dict(params)
        allowed = {"/": {"url", "id"}, "/scan": {"url"}, "/badge.svg": {"url", "id"}}
        if set(q) - allowed.get(path, set()):
            return self._error(400, "bad-request", "unknown query parameter")
        if m:
            data = self._cache.get(m.group(1))
            if data is None:
                return self._error(404, "unknown-result", "no stored result with that id "
                                   "(results are kept only for a while)")
            return self._json(200, data, cache="public, max-age=86400, immutable")
        if path == "/":
            return self._index(q)
        if path == "/scan":
            if "url" not in q:
                return self._error(400, "bad-request", "give ?url= with a public site URL")
            return self._scan_json(q["url"], ip)
        return self._badge(q, ip)

    # -- scanning --------------------------------------------------------------------

    def _scan(self, url: str, ip: str) -> tuple[str, object]:
        """('result', (bytes, id)) | ('error', Response-args) | ('limited', response)."""
        try:
            target = engine.parse_target(url, self._policy)
        except engine.ScanRefused as r:
            return "error", (r.status, r.code, r.message, ())
        rid = self._cache.latest(target.site_url, max_age=RESULT_TTL)
        if rid is not None:
            data = self._cache.get(rid)
            if data is not None:
                return "result", (data, rid)
        with self._lock:
            refusal = self._refusals.get(target.site_url)
        if refusal is not None and self._clock() - refusal[0] <= RESULT_TTL:
            return "error", (refusal[1], refusal[2], refusal[3], ())
        ok, retry = self._scan_rate.allow(ip)
        if not ok:
            return "limited", (429, "rate-limited", "scan limit reached; try later",
                               self._retry(retry))
        if not self._slots.acquire(blocking=False):
            return "limited", (503, "busy", "the scanner is busy; try again shortly",
                               self._retry(30))
        try:
            result = engine.run_scan(url, limits=self.limits, resolver=self._resolver,
                                     clock=self._clock)
            data, rid = engine.finalise(result, self.limits.max_result_bytes)
        except engine.ScanRefused as r:
            if r.code.startswith("robots-") or r.code == "blocked-target":
                with self._lock:
                    self._refusals[target.site_url] = (self._clock(), r.status, r.code,
                                                       r.message)
                    while len(self._refusals) > 4096:
                        self._refusals.popitem(last=False)
            return "error", (r.status, r.code, r.message, ())
        finally:
            self._slots.release()
        if self._cache.put(data, key=rid) is not None:
            self._cache.remember(target.site_url, rid)
        return "result", (data, rid)

    def _scan_json(self, url: str, ip: str) -> Response:
        kind, value = self._scan(url, ip)
        if kind == "result":
            return self._json(200, value[0])
        status, code, message, extra = value
        return self._error(status, code, message, extra)

    def _badge(self, q: dict, ip: str) -> Response:
        if ("url" in q) == ("id" in q):
            return self._svg(400, badge_mod.LABEL, "give url or id", badge_mod.GREY,
                             "no-store")
        if "id" in q:
            data = self._cache.get(q["id"]) if _ID.fullmatch(q["id"]) else None
            if data is None:
                return self._svg(404, badge_mod.LABEL, "unknown result", badge_mod.GREY,
                                 "no-store")
            rid = q["id"]
        else:
            kind, value = self._scan(q["url"], ip)
            if kind == "limited":
                return self._svg(200, badge_mod.LABEL, "try later", badge_mod.GREY,
                                 "no-store")
            if kind == "error":
                return self._svg(200, badge_mod.LABEL, "not scanned", badge_mod.GREY,
                                 "public, max-age=300")
            data, rid = value
        label, message, color = badge_mod.badge_parts(json.loads(data))
        return self._svg(200, label, message, color, f"public, max-age={BADGE_MAX_AGE}",
                         (("ETag", f'"{rid}"'),))

    # -- HTML ------------------------------------------------------------------------

    def _page(self, inner: str) -> str:
        lim = self.limits
        return (
            '<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta name="robots" content="noindex">'
            "<title>OmniRank scanner</title><style>body{font:16px/1.5 system-ui,sans-serif;"
            "max-width:48rem;margin:2rem auto;padding:0 1rem}input{width:100%;"
            "padding:.4rem}td,th{text-align:left;padding:.2rem .4rem;vertical-align:top}"
            "</style></head><body><h1>OmniRank scanner</h1>" + inner +
            f"<p><small>{_text(engine.NOTICE)} At most {lim.max_pages} pages and "
            f"{lim.max_requests} requests per scan. No accounts, no tracking, no "
            "telemetry.</small></p></body></html>")

    def _index(self, q: dict) -> Response:
        if "id" in q:
            data = self._cache.get(q["id"]) if _ID.fullmatch(q["id"]) else None
            if data is None:
                return self._html(404, self._page("<p>Unknown or expired result.</p>"))
            return self._html(200, self._page(self._summary(json.loads(data))))
        value = _text(q.get("url", ""), 2048)
        form = ('<form action="/scan" method="get"><label for="u">Public site URL</label>'
                f'<input id="u" name="url" type="url" required maxlength="2048" '
                f'value="{value}"><p><button type="submit">Scan</button></p></form>')
        return self._html(200, self._page(form))

    @staticmethod
    def _summary(result: dict) -> str:
        sc = result.get("scanner", {}) if isinstance(result.get("scanner"), dict) else {}
        readiness = sc.get("readiness", {}) if isinstance(sc.get("readiness"), dict) else {}
        rows = []
        findings = result.get("findings", [])
        for f in findings[:200] if isinstance(findings, list) else []:
            if isinstance(f, dict):
                rows.append("<tr>" + "".join(
                    f"<td>{_text(f.get(k, ''))}</td>"
                    for k in ("severity", "id", "url", "observed")) + "</tr>")
        return (f"<p>Site: {_text(result.get('site', ''))}</p>"
                f"<p>Readiness: {_text(readiness.get('band', 'unknown'))} "
                f"({_text(readiness.get('score', ''))}/100); complete: "
                f"{_text(sc.get('complete', False))}</p>"
                "<table><tr><th>Severity</th><th>Check</th><th>URL</th><th>Observed</th></tr>"
                + "".join(rows) + "</table>")


_default: ScannerService | None = None
_default_lock = threading.Lock()


def handle_request(method: str, path: str, query: str, headers, body: bytes, *,
                   client_ip: str | None = None) -> Response:
    """Module-level entry for worker/serverless wrappers: one process-wide service."""
    global _default
    with _default_lock:
        if _default is None:
            _default = ScannerService()
    return _default.handle_request(method, path, query, headers, body, client_ip=client_ip)
