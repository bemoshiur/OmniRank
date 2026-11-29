"""One polite, bounded GET: egress policy first, rate limit, byte cap, no redirects."""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx

from ..connect.secrets import redact
from ..fetch import USER_AGENT
from ..mcp_server import EgressPolicy, PolicyError
from .text import clean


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


class Fetcher:
    def __init__(self, transport: httpx.BaseTransport, policy: EgressPolicy, *,
                 limiter: RateLimiter, max_bytes: int, timeout: float):
        self.policy = policy
        self.limiter = limiter
        self.max_bytes = max_bytes
        self.client = httpx.Client(transport=transport, follow_redirects=False,
                                   timeout=timeout, headers={"User-Agent": USER_AGENT})

    def close(self) -> None:
        self.client.close()

    def get(self, url: str) -> Response:
        try:
            self.policy.check_url(url)
        except PolicyError as exc:
            return Response(url, 0, {}, b"", False, 0, error=clean(str(exc)), blocked=True)
        self.limiter.wait()
        start = time.perf_counter()
        chunks: list[bytes] = []
        size = 0
        truncated = False
        try:
            with self.client.stream("GET", url) as resp:
                headers = {k.lower(): v for k, v in resp.headers.items()}
                for chunk in resp.iter_bytes():
                    size += len(chunk)
                    if size > self.max_bytes:
                        truncated = True
                        break
                    chunks.append(chunk)
                status = resp.status_code
        except httpx.HTTPError as exc:
            return Response(url, 0, {}, b"", False,
                            int((time.perf_counter() - start) * 1000),
                            error=clean(redact(str(exc)))[:300])
        return Response(url, status, headers, b"".join(chunks), truncated,
                        int((time.perf_counter() - start) * 1000))
