"""One polite, bounded GET: egress policy first, rate limit, byte caps, no redirects.

* The request goes straight to the transport (``handle_request``), not through
  ``httpx.Client.send``: the client builds a follow-up request for every 3xx even with
  redirects off, and a hostile ``Location`` (``mailto:``, ``data:``, NUL, non-ASCII) then
  raises outside ``httpx.HTTPError``. The crawler reads ``Location`` itself instead.
* ``Accept-Encoding: identity`` is sent. A server that compresses anyway is decoded HERE,
  incrementally, with ``zlib.decompressobj(...).decompress(data, max_length)``: the
  decoded size never exceeds the cap by more than one byte, whatever the ratio. Only one
  ``gzip``/``x-gzip``/``deflate`` layer is decoded; stacked or other encodings (br, zstd,
  compress) are refused as ``unsupported-encoding`` without decoding anything.
* The raw (wire) bytes are capped by the same per-request limit, whatever
  ``Content-Length`` claims; a ``Content-Length`` over the cap is ``too-large`` without
  reading the body.
* Nothing in here raises for a hostile response: every failure becomes a ``Response``
  with ``status`` 0 (no usable answer) and an ``error``.
"""
from __future__ import annotations

import threading
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass

import httpx

from ..connect.secrets import redact
from ..fetch import USER_AGENT
from ..mcp_server import EgressPolicy, PolicyError
from .text import clean

ACCEPT_ENCODING = "identity"
_TOO_LARGE_MARK = "response body larger than"      # GuardedTransport's size refusal
_WORDING = (("blocked by omnirank mcp egress policy", "blocked by the egress policy"),
            ("refused by omnirank mcp", "refused"), ("omnirank mcp", "the crawler"))


def generic(message: str) -> str:
    """The shared egress guard speaks as "omnirank mcp"; the crawl reports it generically."""
    for old, new in _WORDING:
        message = message.replace(old, new)
    return message


@dataclass
class Response:
    url: str
    status: int                      # 0 = no HTTP response (error / refused)
    headers: dict[str, str]
    body: bytes
    truncated: bool
    elapsed_ms: int
    error: str | None = None
    blocked: bool = False            # refused by the egress (SSRF) policy
    skipped: str | None = None       # "too-large" | "unsupported-encoding" | "undecodable"

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "").split(";")[0].strip().lower()

    def text(self) -> str:
        charset = "utf-8"
        for part in self.headers.get("content-type", "").split(";")[1:]:
            key, _, value = part.partition("=")
            if key.strip().lower() == "charset" and value.strip():
                charset = value.strip().strip("'\"")
        try:
            return self.body.decode(charset, errors="replace")
        except LookupError:
            return self.body.decode("utf-8", errors="replace")


class RateLimiter:
    """At least ``interval`` seconds between the starts of any two requests."""

    def __init__(self, interval: float, *, sleep: Callable[[float], None],
                 now: Callable[[], float]):
        self.interval = interval
        self._sleep, self._now = sleep, now
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            now = self._now()
            start = max(now, self._next)
            self._next = start + self.interval
        if start > now:
            self._sleep(start - now)


class _Deflate:
    """HTTP ``deflate`` is meant to be zlib-wrapped but is often raw; decide on the first
    bytes."""

    def __init__(self):
        self._d = None

    def decompress(self, data: bytes, max_length: int) -> bytes:
        if self._d is None:
            wrapped = len(data) >= 2 and data[0] & 0x0F == 8 and \
                (data[0] * 256 + data[1]) % 31 == 0
            self._d = zlib.decompressobj(zlib.MAX_WBITS if wrapped else -zlib.MAX_WBITS)
        return self._d.decompress(data, max_length)

    @property
    def unconsumed_tail(self) -> bytes:
        return self._d.unconsumed_tail if self._d is not None else b""


def _decoder(header: str):
    """(decoder or None, refusal or None) for a Content-Encoding header value."""
    codings = [c.strip().lower() for c in header.split(",") if c.strip()]
    codings = [c for c in codings if c != "identity"]
    if not codings:
        return None, None
    if len(codings) > 1:
        return None, "unsupported-encoding"
    if codings[0] in ("gzip", "x-gzip"):
        return zlib.decompressobj(16 + zlib.MAX_WBITS), None
    if codings[0] == "deflate":
        return _Deflate(), None
    return None, "unsupported-encoding"


class Fetcher:
    def __init__(self, transport: httpx.BaseTransport, policy: EgressPolicy, *,
                 limiter: RateLimiter, max_bytes: int, timeout: float):
        self.policy = policy
        self.limiter = limiter
        self.max_bytes = max_bytes
        self.transport = transport
        self.client = httpx.Client(transport=transport, follow_redirects=False,
                                   timeout=timeout,
                                   headers={"User-Agent": USER_AGENT,
                                            "Accept-Encoding": ACCEPT_ENCODING})

    def close(self) -> None:
        self.client.close()

    def get(self, url: str, max_bytes: int | None = None) -> Response:
        try:
            self.policy.check_url(url)
        except PolicyError as exc:
            return Response(url, 0, {}, b"", False, 0, error=clean(generic(str(exc))),
                            blocked=True)
        self.limiter.wait()
        start = time.perf_counter()

        def ms() -> int:
            return int((time.perf_counter() - start) * 1000)

        try:
            request = self.client.build_request("GET", url)
            resp = self.transport.handle_request(request)
            try:
                return self._read(url, resp, ms, max_bytes or self.max_bytes)
            finally:
                resp.close()
        except (httpx.HTTPError, httpx.InvalidURL, httpx.StreamError, UnicodeError,
                ValueError, OSError, zlib.error) as exc:
            message = clean(generic(redact(str(exc))))[:300]
            if _TOO_LARGE_MARK in str(exc):
                return Response(url, 0, {}, b"", True, ms(), error=message,
                                skipped="too-large")
            return Response(url, 0, {}, b"", False, ms(), error=message or
                            type(exc).__name__)

    def _read(self, url: str, resp: httpx.Response, ms, cap: int) -> Response:
        headers = {k.lower(): v for k, v in resp.headers.items()}
        status = resp.status_code
        length = headers.get("content-length", "").strip()
        if length.isdigit() and int(length) > cap:
            return Response(url, status, headers, b"", True, ms(), skipped="too-large")
        decoder, refusal = _decoder(headers.get("content-encoding", ""))
        if refusal:
            return Response(url, status, headers, b"", False, ms(), skipped=refusal,
                            error=clean(f"Content-Encoding {headers['content-encoding']!r} "
                                        "is not decoded", 200))
        out: list[bytes] = []
        raw_total = decoded = 0
        truncated = False
        for chunk in resp.stream:
            raw_total += len(chunk)
            if raw_total > cap:
                truncated = True
                break
            if decoder is None:
                out.append(chunk)
                decoded += len(chunk)
                continue
            data = chunk
            while data:
                room = cap + 1 - decoded
                if room <= 0:
                    break
                piece = decoder.decompress(data, room)
                out.append(piece)
                decoded += len(piece)
                tail = decoder.unconsumed_tail
                if not piece and tail == data:
                    break                       # no progress: stop rather than spin
                data = tail
            if decoded > cap:
                truncated = True
                break
        if decoder is None and decoded > cap:
            truncated = True
        body = b"".join(out)[:cap]
        return Response(url, status, headers, body, truncated, ms(),
                        skipped="too-large" if truncated else None)
