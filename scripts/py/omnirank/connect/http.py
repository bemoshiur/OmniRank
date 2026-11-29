"""One HTTPS client for every connector: JSON in, JSON out, backoff, Retry-After, redaction.

* Retries 429, 500, 502, 503, 504 and transport errors (timeouts, resets) with exponential
  backoff and full jitter: ``sleep(rng() * min(max_delay, base_delay * 2**attempt))``.
* ``Retry-After`` (seconds or an HTTP date) is obeyed exactly; a value above
  ``max_retry_after`` stops the run with an error instead of waiting for hours.
* Other 4xx are never retried. Google's ``{"error": {...}}`` message is shown, redacted.
* A response that is not a JSON object (an HTML error page, a login page, a list, garbage)
  is an error whose message names the content type and size but never echoes the body.
* ``sleep``, ``rng`` and ``now`` are injectable so tests never wait or depend on chance.
* ``allowed_hosts``: when set, a request to any URL that is not ``https://<allowed host>/``
  (default port, no user info) is refused BEFORE the credential is read or anything is sent,
  so a bearer token or API key can only ever reach the hosts its connector expects.
  Redirects are never followed (``follow_redirects=False``).
* ``query_credential=(name, provider)``: for APIs whose only documented key transport is a
  query parameter (Bing Webmaster ``apikey``). The parameter is added at send time, so the
  URL in every message stays key-free; ``redact()`` also masks ``apikey=...`` and the
  registered key value in any text that still carries it (e.g. a transport error).
* ``auth_scheme``: the Authorization scheme word (``Bearer`` by default; Yandex Webmaster
  uses ``OAuth``). ``auth_hint`` replaces the Google-specific 401/403 advice.
* ``header_credential=(name, provider)``: an API key sent in a request HEADER (Anthropic
  ``x-api-key``, Gemini ``x-goog-api-key``), never in the URL. Needs ``allowed_hosts`` and
  cannot be combined with a bearer provider or a query credential. ``extra_headers`` adds
  fixed, non-secret headers (``anthropic-version``); header names and values are validated
  (no CR/LF, no credential header names).
* ``raw=True``: a 2xx answer is returned as ``{"httpStatus": code}`` without parsing the
  body (IndexNow answers 200/202 with an empty or non-JSON body). The size cap still applies.
"""
from __future__ import annotations

import json
import random
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx

from ..fetch import USER_AGENT
from .secrets import redact

RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_TOTAL_SECONDS = 120.0       # wall-clock budget for one request including all retries
MAX_ERROR_MESSAGE = 300
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9._-]{0,19}\Z", re.ASCII)
_HEADER_NAME = re.compile(r"[A-Za-z][A-Za-z0-9-]{0,63}", re.ASCII)
_HEADER_VALUE = re.compile(r"[\x20-\x7e]{0,200}", re.ASCII)
_RESERVED_HEADERS = frozenset({"authorization", "proxy-authorization", "cookie", "host",
                               "x-api-key", "x-goog-api-key", "api-key", "content-length"})
GOOGLE_AUTH_HINT = ("check the credential, its OAuth scopes, that the API is enabled in "
                    "the Google Cloud project, and that this account has access to the "
                    "property (`omnirank doctor`)")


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


_CTL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _error_detail(resp: _Resp) -> str:
    """Server-provided error text with control characters (ESC and other C0/C1) replaced,
    so a hostile server cannot drive the terminal or forge log lines through it."""
    return _CTL.sub("?", _error_text(resp))


def _error_text(resp: _Resp) -> str:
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
            code = data.get("error_code")          # Yandex Webmaster: {"error_code", ...}
            msg = data.get("error_message")
            if isinstance(code, str) or isinstance(msg, str):
                parts = [code[:60]] if isinstance(code, str) else []
                if isinstance(msg, str):
                    parts.append(msg[:MAX_ERROR_MESSAGE])
                return ": ".join(parts)
            msg = data.get("Message")              # Bing Webmaster: {"ErrorCode", "Message"}
            if isinstance(msg, str):
                code = data.get("ErrorCode")
                prefix = (f"ErrorCode {code}: " if isinstance(code, int)
                          and not isinstance(code, bool) else "")
                return prefix + msg[:MAX_ERROR_MESSAGE]
    return f"non-JSON {ctype} response, {len(resp.content)} bytes (body not shown)"


class ApiClient:
    def __init__(self, token_provider: Callable[[], str] | None, *,
                 http: httpx.Client | None = None, sleep: Callable[[float], None] = time.sleep,
                 rng: Callable[[], float] = random.random, now: Callable[[], float] = time.time,
                 max_retries: int = 5, base_delay: float = 1.0, max_delay: float = 60.0,
                 max_retry_after: float = 300.0, max_bytes: int = 20_000_000,
                 max_total: float = MAX_TOTAL_SECONDS,
                 monotonic: Callable[[], float] = time.monotonic,
                 timeout: float = 30.0,
                 allowed_hosts: Iterable[str] | None = None,
                 query_credential: tuple[str, Callable[[], str]] | None = None,
                 auth_scheme: str = "Bearer", auth_hint: str = GOOGLE_AUTH_HINT,
                 header_credential: tuple[str, Callable[[], str]] | None = None,
                 extra_headers: dict[str, str] | None = None):
        if header_credential is not None:
            if token_provider is not None or query_credential is not None:
                raise ValueError("use only one credential transport")
            if not allowed_hosts:
                raise ValueError("a header credential needs allowed_hosts")
            if not (isinstance(header_credential[0], str)
                    and _HEADER_NAME.fullmatch(header_credential[0])):
                raise ValueError("invalid credential header name")
        for hname, hvalue in (extra_headers or {}).items():
            if not (isinstance(hname, str) and _HEADER_NAME.fullmatch(hname)
                    and isinstance(hvalue, str) and _HEADER_VALUE.fullmatch(hvalue)):
                raise ValueError("invalid extra header")
            if hname.lower() in _RESERVED_HEADERS:
                raise ValueError(f"{hname} cannot be an extra header")
        self._header_credential = header_credential
        self._extra_headers = dict(extra_headers or {})
        if not _SCHEME.match(auth_scheme):
            raise ValueError("auth_scheme must be a plain token such as Bearer or OAuth")
        self._scheme, self._auth_hint = auth_scheme, auth_hint
        if query_credential is not None:
            if token_provider is not None:
                raise ValueError("use either a bearer token provider or a query credential")
            if not allowed_hosts:
                raise ValueError("a query credential needs allowed_hosts")
        self._allowed = (frozenset(h.casefold() for h in allowed_hosts)
                         if allowed_hosts is not None else None)
        self._query_credential = query_credential
        self._token = token_provider
        self._http = http or httpx.Client(timeout=timeout, follow_redirects=False,
                                          headers={"User-Agent": USER_AGENT})
        self._sleep, self._rng, self._now = sleep, rng, now
        self.max_retries, self.base_delay, self.max_delay = max_retries, base_delay, max_delay
        self.max_retry_after, self.max_bytes = max_retry_after, max_bytes
        self.max_total, self._monotonic = max_total, monotonic

    def _backoff(self, attempt: int) -> float:
        return self._rng() * min(self.max_delay, self.base_delay * (2 ** attempt))

    def check_host(self, method: str, url: str) -> None:
        """Refuse a URL outside the allow-list (no request, no credential read)."""
        if self._allowed is None:
            return
        try:
            parts = urlsplit(url)
            port = parts.port
        except ValueError:
            raise ApiError(f"{method} {url[:200]}: not a valid URL; refusing to send") from None
        host = (parts.hostname or "").casefold()
        if (parts.scheme != "https" or host not in self._allowed or port not in (None, 443)
                or parts.username is not None or parts.password is not None):
            raise ApiError(f"{method} {url[:200]}: not an allowed host for this connector "
                           f"(allowed: https://{', https://'.join(sorted(self._allowed))}); "
                           "refusing to send")

    def request(self, method: str, url: str, *, json_body: object = None,
                params: dict | None = None, form: dict | None = None,
                auth: bool = True, max_retries: int | None = None,
                raw: bool = False) -> dict:
        self.check_host(method, url)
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
            headers = {"Accept": "application/json", **self._extra_headers}
            send_params = params
            if auth and self._header_credential is not None:
                hname, provider = self._header_credential
                headers[hname] = provider()
            if auth and self._token is not None:
                headers["Authorization"] = f"{self._scheme} {self._token()}"
            if auth and self._query_credential is not None:
                name, provider = self._query_credential
                send_params = {**(params or {}), name: provider()}
            try:
                resp = self._send(method, url, json=json_body, params=send_params, data=form,
                                  headers=headers, _deadline=started + self.max_total)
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
            if raw and 200 <= status < 300:
                return {"httpStatus": status}
            return self._parse(method, url, resp)
        raise ApiError(f"{method} {url} failed after {retries + 1} attempt(s): "
                       f"{last}", status)

    def _send(self, method: str, url: str, *, _deadline: float | None = None,
              **kwargs) -> _Resp:
        """Stream the body and stop reading past ``max_bytes`` (a hostile or runaway
        response never has to fit in memory) or past ``_deadline`` (the request's
        ``max_total`` wall-clock budget, retries included), checked when the headers
        arrive and on every chunk."""
        with self._http.stream(method, url, **kwargs) as resp:
            status = resp.status_code

            def check_deadline() -> None:
                if _deadline is not None and self._monotonic() > _deadline:
                    raise ApiError(f"{method} {url} -> HTTP {status}: the response did not "
                                   f"finish within the {self.max_total:.0f}s time budget for "
                                   "this request; stopping. Try again later.", status)

            check_deadline()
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
                check_deadline()
            return _Resp(status, resp.headers, bytes(buf))

    def _parse(self, method: str, url: str, resp: _Resp) -> dict:
        status = resp.status_code
        if not 200 <= status < 300:
            detail = _error_detail(resp)
            hint = ""
            if status in (401, 403):
                hint = f" -- {self._auth_hint}"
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
