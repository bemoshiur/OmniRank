"""One HTTPS client for every connector: JSON in, JSON out, backoff, Retry-After, redaction.

* Retries 429, 500, 502, 503, 504 and transport errors (timeouts, resets) with exponential
  backoff and full jitter: ``sleep(rng() * min(max_delay, base_delay * 2**attempt))``.
* ``Retry-After`` (seconds or an HTTP date) is obeyed exactly; a value above
  ``max_retry_after`` stops the run with an error instead of waiting for hours.
* Other 4xx are never retried. Google's ``{"error": {...}}`` message is shown, redacted.
* A response that is not a JSON object (an HTML error page, a login page, a list, garbage)
  is an error whose message names the content type and size but never echoes the body.
* ``sleep``, ``rng`` and ``now`` are injectable so tests never wait or depend on chance.
"""
from __future__ import annotations

import json
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from email.utils import parsedate_to_datetime

import httpx

from ..fetch import USER_AGENT
from .secrets import redact

RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_TOTAL_SECONDS = 120.0       # wall-clock budget for one request including all retries
MAX_ERROR_MESSAGE = 300


@dataclass(frozen=True)
class _Resp:
    status_code: int
    headers: httpx.Headers
    content: bytes


class ApiError(Exception):
    """A request failed. ``str()`` is always redacted and never contains a response body."""

    def __init__(self, message: str, status: int | None = None):
        self.status = status
        super().__init__(redact(message))


def _retry_after(value: str | None, now: float) -> float | None:
    if not value:
        return None
    value = value.strip()[:100]
    if value.isdigit():
        return float(int(value))
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None or when.tzinfo is None:
        return None
    return max(0.0, when.timestamp() - now)


def _error_detail(resp: _Resp) -> str:
    ctype = resp.headers.get("Content-Type", "unknown").split(";")[0].strip()[:60]
    if "json" in ctype:
        try:
            data = json.loads(resp.content)
        except (ValueError, UnicodeDecodeError):
            data = None
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                parts = [str(err.get(k))[:60] for k in ("status",) if isinstance(err.get(k), str)]
                msg = err.get("message")
                if isinstance(msg, str):
                    parts.append(msg[:MAX_ERROR_MESSAGE])
                if parts:
                    return ": ".join(parts)
            if isinstance(err, str):
                desc = data.get("error_description")
                tail = f" ({desc[:MAX_ERROR_MESSAGE]})" if isinstance(desc, str) else ""
                return err[:60] + tail
    return f"non-JSON {ctype} response, {len(resp.content)} bytes (body not shown)"


class ApiClient:
    def __init__(self, token_provider: Callable[[], str] | None, *,
                 http: httpx.Client | None = None, sleep: Callable[[float], None] = time.sleep,
                 rng: Callable[[], float] = random.random, now: Callable[[], float] = time.time,
                 max_retries: int = 5, base_delay: float = 1.0, max_delay: float = 60.0,
                 max_retry_after: float = 300.0, max_bytes: int = 20_000_000,
                 max_total: float = MAX_TOTAL_SECONDS,
                 monotonic: Callable[[], float] = time.monotonic,
                 timeout: float = 30.0):
        self._token = token_provider
        self._http = http or httpx.Client(timeout=timeout, follow_redirects=False,
                                          headers={"User-Agent": USER_AGENT})
        self._sleep, self._rng, self._now = sleep, rng, now
        self.max_retries, self.base_delay, self.max_delay = max_retries, base_delay, max_delay
        self.max_retry_after, self.max_bytes = max_retry_after, max_bytes
        self.max_total, self._monotonic = max_total, monotonic

    def _backoff(self, attempt: int) -> float:
        return self._rng() * min(self.max_delay, self.base_delay * (2 ** attempt))

    def request(self, method: str, url: str, *, json_body: object = None,
                params: dict | None = None, form: dict | None = None,
                auth: bool = True, max_retries: int | None = None) -> dict:
        retries = self.max_retries if max_retries is None else max_retries
        started = self._monotonic()

        def pause(wait: float, why: str) -> None:
            remaining = self.max_total - (self._monotonic() - started)
            if wait > remaining:
                raise ApiError(f"{method} {url}: {why}; waiting {wait:.0f}s more would exceed "
                               f"the {self.max_total:.0f}s time budget for this request; "
                               "stopping. Try again later.", status)
            self._sleep(wait)

        last = "no attempt made"
        status: int | None = None
        for attempt in range(retries + 1):
            headers = {"Accept": "application/json"}
            if auth and self._token is not None:
                headers["Authorization"] = f"Bearer {self._token()}"
            try:
                resp = self._send(method, url, json=json_body, params=params, data=form,
                                  headers=headers)
            except httpx.TransportError as exc:
                status, last = None, f"{type(exc).__name__}: {exc}"
                if attempt < retries:
                    pause(self._backoff(attempt), last)
                    continue
                break
            status = resp.status_code
            if status in RETRY_STATUSES:
                last = f"HTTP {status}: {_error_detail(resp)}"
                wait = _retry_after(resp.headers.get("Retry-After"), self._now())
                if wait is not None and wait > self.max_retry_after:
                    raise ApiError(f"{method} {url} -> HTTP {status}; the server asked to wait "
                                   f"{int(wait)}s (Retry-After), more than the "
                                   f"{int(self.max_retry_after)}s limit; stopping instead of "
                                   "waiting. Try again later.", status)
                if attempt < retries:
                    pause(wait if wait is not None else self._backoff(attempt), last)
                    continue
                break
            return self._parse(method, url, resp)
        raise ApiError(f"{method} {url} failed after {retries + 1} attempt(s): "
                       f"{last}", status)

    def _send(self, method: str, url: str, **kwargs) -> _Resp:
        """Stream the body and stop reading past ``max_bytes`` (a hostile or runaway
        response never has to fit in memory)."""
        with self._http.stream(method, url, **kwargs) as resp:
            status = resp.status_code
            declared = resp.headers.get("Content-Length", "")
            too_big = ApiError(f"{method} {url} -> HTTP {status}: response larger than "
                               f"{self.max_bytes} bytes; refusing to parse it", status)
            if declared.isdigit() and int(declared) > self.max_bytes:
                raise too_big
            buf = bytearray()
            for chunk in resp.iter_bytes():
                buf += chunk
                if len(buf) > self.max_bytes:
                    raise too_big
            return _Resp(status, resp.headers, bytes(buf))

    def _parse(self, method: str, url: str, resp: _Resp) -> dict:
        status = resp.status_code
        if not 200 <= status < 300:
            detail = _error_detail(resp)
            hint = ""
            if status in (401, 403):
                hint = (" -- check the credential, its OAuth scopes, that the API is enabled in "
                        "the Google Cloud project, and that this account has access to the "
                        "property (`omnirank doctor`)")
            raise ApiError(f"{method} {url} -> HTTP {status}: {detail}{hint}", status)
        if not resp.content.strip():
            return {}
        ctype = resp.headers.get("Content-Type", "").split(";")[0].strip()[:60]
        if "json" not in ctype:
            raise ApiError(f"{method} {url} -> HTTP {status}: the response is not JSON "
                           f"({ctype or 'no content type'}, {len(resp.content)} bytes; body "
                           "not shown)", status)
        try:
            data = json.loads(resp.content)
        except (ValueError, UnicodeDecodeError):
            raise ApiError(f"{method} {url} -> HTTP {status}: the response is not JSON that "
                           "can be parsed (body not shown)", status) from None
        if not isinstance(data, dict):
            raise ApiError(f"{method} {url} -> HTTP {status}: expected a JSON object, got "
                           f"{type(data).__name__}", status)
        return data
