"""Shared egress (SSRF) guard for every place OmniRank fetches a URL someone else chose.

Factored out of ``omnirank mcp`` (whose behaviour and messages are unchanged: it subclasses
these classes with its own labels and ``--allow-private-network`` hint) and reused by the
public scanner (``omnirank scanner serve``).

Layers, all fail-closed:

* ``parse_url`` -- strict, ``fullmatch``-based URL validation: http(s) only, no userinfo,
  no whitespace/control/backslash, port 1..65535, IDNA host, IPv6 literal, and no
  non-canonical numeric hosts (decimal, hex, octal, short forms).
* ``EgressPolicy`` -- local names (``localhost``, ``*.internal`` ...) and every non-public
  address are refused; a DNS name must resolve and ALL its addresses must be public.
  IPv4-mapped, NAT64 and 6to4 addresses are unwrapped; Teredo is refused.
* ``GuardedBackend`` -- connect time: resolve again, check, and dial the CHECKED IP (TLS
  still verifies the certificate for the host name). Closes the DNS-rebinding gap.
* ``GuardedTransport`` -- request-time URL check, then the guarded pool. Requests offer
  only ``gzip, deflate`` (what the stdlib can decode), responses in any other
  ``Content-Encoding`` are refused, and compressed bodies are decoded alongside the
  download in bounded steps so every byte limit below applies to DECODED bytes (a 4 KiB
  gzip that inflates to 4 GiB is cut at the limit, never inflated). Compression itself
  is not refused: the perf gate must still see a site's real ``Content-Encoding``.
  Bodies are bounded (bytes, per-request wall-clock deadline, an optional cancel flag) and
  an optional shared ``Budget`` caps requests, total bytes and total time across a run.
"""
from __future__ import annotations

import ipaddress
import re
import socket
import threading
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass

import httpcore
import httpx

MAX_RESPONSE_BYTES = 5 * 1024 * 1024  # per fetched response body (decoded == wire bytes)
DEFAULT_FETCH_DEADLINE = 30.0         # seconds per request, headers to last byte (socket
                                      # timeouts are capped by the time left; checked again
                                      # when headers arrive and on every body chunk)


class PolicyError(ValueError):
    """A URL or address the egress policy refuses."""


_V4 = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
_CANONICAL_V4 = re.compile(rf"{_V4}(?:\.{_V4}){{3}}")
_NUMERIC_LABEL = re.compile(r"0x[0-9a-f]*|[0-9]+")
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_URL = re.compile(r"(?is)(https?)://([^/?#]*)([/?#].*)?")
_HOST_PORT = re.compile(r"([^:\[\]]+)(?::(\d{1,5}))?")
_V6_PORT = re.compile(r"\[([0-9A-Fa-f:.]+)\](?::(\d{1,5}))?")
BLOCKED_NAMES = ("localhost",)
BLOCKED_SUFFIXES = (".localhost", ".internal", ".local", ".home.arpa", ".localdomain")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_TEREDO = ipaddress.ip_network("2001::/32")
# Documented explicitly; ``ip_blocked`` also refuses anything Python says is not global.
BLOCKED_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
    "172.16.0.0/12", "192.0.0.0/24", "192.168.0.0/16", "198.18.0.0/15", "224.0.0.0/4",
    "240.0.0.0/4", "::/128", "::1/128", "fc00::/7", "fe80::/10", "fec0::/10", "ff00::/8"))


def ip_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return ip_blocked(ip.ipv4_mapped)
        if ip in _NAT64:
            return ip_blocked(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
        if ip.sixtofour is not None:
            return ip_blocked(ip.sixtofour)
        if ip in _TEREDO:
            return True
    if any(ip in net for net in BLOCKED_NETWORKS if net.version == ip.version):
        return True
    return (not ip.is_global or ip.is_private or ip.is_loopback or ip.is_link_local
            or ip.is_multicast or ip.is_reserved or ip.is_unspecified)


def default_resolver(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(info[4][0].split("%", 1)[0] for info in infos))


@dataclass(frozen=True)
class ParsedUrl:
    scheme: str
    host: str                     # ASCII, lower case, no trailing dot, no brackets
    port: int | None
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None


def _numeric_host(host: str, scheme: str, port: int | None,
                  error: type[Exception]) -> ParsedUrl | None:
    """A dotted-quad IPv4 literal, None for a name, an error for other numeric forms."""
    labels = host.split(".")
    if not (all(_NUMERIC_LABEL.fullmatch(lb) for lb in labels)
            or _NUMERIC_LABEL.fullmatch(labels[-1])):
        return None
    if not host.isascii() or not _CANONICAL_V4.fullmatch(host):
        raise error("url host is a non-canonical numeric address (decimal, octal, "
                    "hex or short form); write it as a dotted quad")
    return ParsedUrl(scheme, host, port, ipaddress.IPv4Address(host))


def parse_url(text: object, *, error: type[Exception] = PolicyError) -> ParsedUrl:
    if not isinstance(text, str):
        raise error("url must be a string")
    if not 1 <= len(text) <= 2048:
        raise error("url must be 1..2048 characters")
    if any(ord(c) <= 0x20 or 0x7F <= ord(c) <= 0x9F for c in text) or "\\" in text:
        raise error("url contains whitespace, a control character or a backslash")
    m = _URL.fullmatch(text)
    if not m:
        raise error("url must be an absolute http:// or https:// URL")
    scheme, authority = m.group(1).lower(), m.group(2)
    if "@" in authority:
        raise error("url must not contain userinfo (user@ / user:password@)")
    v6 = _V6_PORT.fullmatch(authority)
    hp = None if v6 else _HOST_PORT.fullmatch(authority)
    if not v6 and not hp:
        raise error("url has no valid host")
    raw_host, port_text = (v6 or hp).group(1), (v6 or hp).group(2)
    port = None
    if port_text is not None:
        port = int(port_text)
        if not 1 <= port <= 65535:
            raise error("url port must be 1..65535")
    if v6:
        try:
            ip = ipaddress.IPv6Address(raw_host)
        except ValueError:
            raise error("url has an invalid IPv6 address") from None
        return ParsedUrl(scheme, str(ip), port, ip)
    host = raw_host.lower()
    host = host.removesuffix(".")
    labels = host.split(".")
    if not host or any(not label for label in labels):
        raise error("url has an empty host label")
    numeric = _numeric_host(host, scheme, port, error)
    if numeric is not None:
        return numeric
    try:
        ascii_host = host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise error("url host is not a valid domain name") from None
    # IDNA maps fullwidth digits and ideographic full stops to ASCII ("８.８.８.８",
    # "127。0。0。1"): check the NORMALISED host for an IP literal again.
    ascii_host = ascii_host.removesuffix(".")
    if not ascii_host or any(not lb for lb in ascii_host.split(".")):
        raise error("url has an empty host label")
    numeric = _numeric_host(ascii_host, scheme, port, error)
    if numeric is not None:
        return numeric
    if len(ascii_host) > 253 or not all(_LABEL.fullmatch(lb) for lb in ascii_host.split(".")):
        raise error("url host is not a valid domain name")
    return ParsedUrl(scheme, ascii_host, port, None)


class EgressPolicy:
    """Which hosts/addresses may be fetched. Subclasses set ``error`` (the exception class)
    and the hints appended to refusals (``omnirank mcp`` names its override flag; the
    public scanner has no override)."""

    error: type[Exception] = PolicyError
    private_hint = ""          # appended to "is a local name / not a public address"
    private_ones_hint = ""     # appended to the generic DNS refusal

    def __init__(self, *, allow_private: bool = False,
                 resolver: Callable[[str], list[str]] | None = None,
                 max_response_bytes: int = MAX_RESPONSE_BYTES,
                 fetch_deadline: float = DEFAULT_FETCH_DEADLINE):
        self.allow_private = allow_private
        self._resolve = resolver or default_resolver
        self.max_response_bytes = max_response_bytes
        self.fetch_deadline = fetch_deadline

    def parse(self, text: object) -> ParsedUrl:
        return parse_url(text, error=self.error)

    def _host_refused(self, host: str) -> Exception:
        # One message for "resolves to a private address", "does not resolve" and "bad
        # answer": no resolved address and no exists/does-not-exist oracle for a caller.
        return self.error(f"url host {host!r} is not allowed: it must resolve, and only to "
                          f"public addresses{self.private_ones_hint}")

    def _check_name(self, host: str) -> None:
        if host in BLOCKED_NAMES or host.endswith(BLOCKED_SUFFIXES):
            raise self.error(f"url host {host!r} is a local name, not a public address"
                             f"{self.private_hint}")

    def addresses(self, host: str) -> list[str]:
        """The checked addresses ``host`` may be dialled at (IP literals pass through)."""
        host = host.strip("[]").lower().rstrip(".")
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            literal = None
        if literal is not None:
            if not self.allow_private and ip_blocked(literal):
                raise self.error(f"url address {host} is not a public address"
                                 f"{self.private_hint}")
            return [str(literal)]
        if not self.allow_private:
            self._check_name(host)
        try:
            found = self._resolve(host)
        except (OSError, UnicodeError):
            raise self._host_refused(host) from None
        out = []
        for addr in found:
            try:
                ip = ipaddress.ip_address(addr)
            except ValueError:
                raise self._host_refused(host) from None
            if not self.allow_private and ip_blocked(ip):
                raise self._host_refused(host)
            out.append(str(ip))
        if not out:
            raise self._host_refused(host)
        return out

    def check_url(self, text: object) -> str:
        parsed = self.parse(text)
        if parsed.ip is not None:
            if not self.allow_private and ip_blocked(parsed.ip):
                raise self.error(f"url address {parsed.ip} is not a public address"
                                 f"{self.private_hint}")
        else:
            self.addresses(parsed.host)
        return text  # type: ignore[return-value]


class GuardedBackend(httpcore.SyncBackend):
    """Connect-time check: resolve, refuse any non-public address, dial the checked IP
    (TLS still verifies the certificate against the host name). Closes the DNS-rebinding
    gap between the request-time check and the connection."""

    label = "omnirank"

    def __init__(self, policy: EgressPolicy):
        super().__init__()
        self._policy = policy

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        try:
            addresses = self._policy.addresses(host)
        except PolicyError as exc:
            raise httpcore.ConnectError(f"blocked by {self.label} egress policy: {exc}") \
                from None
        last: Exception | None = None
        for addr in addresses:
            try:
                return super().connect_tcp(addr, port, timeout=timeout,
                                           local_address=local_address,
                                           socket_options=socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout, OSError) as exc:
                last = exc
        raise httpcore.ConnectError(str(last or "no address to connect to"))


class BudgetExceeded(httpx.ConnectError):
    """A request refused because a shared ``Budget`` was used up (never sent)."""


class Budget:
    """Shared limits for a whole run (one public scan): number of requests, total body
    bytes and total wall-clock time. Thread-safe; ``exhausted`` records that a limit was
    hit so a caller can mark its result incomplete instead of presenting it as whole."""

    def __init__(self, *, max_requests: int, max_total_bytes: int, seconds: float,
                 clock: Callable[[], float] = time.monotonic):
        self.max_requests, self.max_total_bytes, self.seconds = max_requests, \
            max_total_bytes, seconds
        self._clock = clock
        self.deadline = clock() + seconds
        self.requests = 0
        self.bytes_read = 0
        self.exhausted = False
        self._lock = threading.Lock()

    def now(self) -> float:
        return self._clock()

    def start_request(self) -> str | None:
        """None if a request may start, else the reason it may not (and mark exhausted)."""
        with self._lock:
            if self._clock() > self.deadline:
                self.exhausted = True
                return f"time budget of {self.seconds:g}s used up"
            if self.requests >= self.max_requests:
                self.exhausted = True
                return f"request budget of {self.max_requests} used up"
            self.requests += 1
            return None

    def add_bytes(self, n: int) -> str | None:
        with self._lock:
            if self.bytes_read + n > self.max_total_bytes:
                self.exhausted = True
                return f"byte budget of {self.max_total_bytes} bytes used up"
            self.bytes_read += n
            if self._clock() > self.deadline:
                self.exhausted = True
                return f"time budget of {self.seconds:g}s used up"
            return None


ACCEPT_ENCODING = "gzip, deflate"
_DECODE_STEP = 64 * 1024


class DecodedSize:
    """Counts the decoded size of a gzip/deflate body, in bounded steps (at most
    ``_DECODE_STEP`` bytes of output held at once), stopping as soon as a limit is passed.
    Mirrors httpx's decoders: gzip is one member; deflate is zlib-wrapped or, failing on
    the first chunk, raw."""

    def __init__(self, encoding: str):
        self._gzip = encoding in ("gzip", "x-gzip")
        self._d = zlib.decompressobj(zlib.MAX_WBITS | 16 if self._gzip else zlib.MAX_WBITS)
        self._first = True

    def feed(self, data: bytes, allowance: int) -> int:
        """Decoded bytes ``data`` adds; stops early once the count exceeds ``allowance``.
        Raises ``zlib.error`` on a corrupt stream."""
        first, self._first = self._first, False
        try:
            return self._count(data, allowance)
        except zlib.error:
            if not (first and not self._gzip):
                raise
            self._d = zlib.decompressobj(-zlib.MAX_WBITS)
            return self._count(data, allowance)

    def _count(self, data: bytes, allowance: int) -> int:
        total = 0
        buf = data
        while buf and not self._d.eof:
            total += len(self._d.decompress(buf, _DECODE_STEP))
            if total > allowance:
                return total
            buf = self._d.unconsumed_tail
        return total


class BoundedStream(httpx.SyncByteStream):
    """A response body with a byte budget, a wall-clock deadline for the whole request,
    an optional cancel flag and an optional shared ``Budget``, checked on every chunk."""

    def __init__(self, inner, request: httpx.Request, *, max_bytes: int, deadline: float,
                 limit_s: float, cancel: threading.Event | None, label: str = "omnirank",
                 cancel_reason: str = "cancelled", budget: Budget | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 decoder: DecodedSize | None = None):
        self._inner, self._request = inner, request
        self._decoder = decoder
        self._max, self._deadline, self._limit_s, self._cancel = max_bytes, deadline, \
            limit_s, cancel
        self._label, self._cancel_reason, self._budget, self._clock = label, cancel_reason, \
            budget, clock

    def __iter__(self):
        total = 0
        for chunk in self._inner:
            if self._cancel is not None and self._cancel.is_set():
                raise httpx.ReadError(f"download cancelled: {self._cancel_reason}",
                                      request=self._request)
            size = len(chunk)
            if self._decoder is not None:
                try:
                    size = max(size, self._decoder.feed(chunk, self._max - total))
                except zlib.error:
                    raise httpx.ReadError(f"compressed response body is corrupt; refused "
                                          f"by {self._label}", request=self._request) from None
            total += size
            if total > self._max:
                what = "decoded response body" if self._decoder is not None else \
                    "response body"
                raise httpx.ReadError(f"{what} larger than {self._max} bytes; refused "
                                      f"by {self._label}", request=self._request)
            if self._clock() > self._deadline:
                raise httpx.ReadError(f"response not complete within the {self._limit_s:g}s "
                                      f"fetch deadline; refused by {self._label}",
                                      request=self._request)
            if self._budget is not None:
                reason = self._budget.add_bytes(size)
                if reason:
                    raise httpx.ReadError(f"{reason} (decoded bytes); refused by "
                                          f"{self._label}", request=self._request)
            yield chunk

    def close(self) -> None:
        close = getattr(self._inner, "close", None)
        if close is not None:
            close()


def _content_encoding(response: httpx.Response) -> str:
    return ",".join(response.headers.get_list("content-encoding")).strip().lower()


def _bodiless(request: httpx.Request, response: httpx.Response) -> bool:
    # Only responses that CANNOT carry a body. `Content-Length: 0` is not proof: with a
    # `Transfer-Encoding` header (or a repeated Content-Length) the body is framed another
    # way, so it only counts when it is the sole framing header.
    if request.method == "HEAD" or response.status_code in (204, 304) \
            or 100 <= response.status_code < 200:
        return True
    lengths = response.headers.get_list("content-length")
    return (len(lengths) == 1 and lengths[0].strip() == "0"
            and "transfer-encoding" not in response.headers)


class GuardedTransport(httpx.BaseTransport):
    """Every request: optional ``check_request`` hook, URL policy, then the guarded
    connection pool; the body is bounded. Environment proxies are not used (an explicit
    transport disables them in httpx), so the connect-time check sees the real
    destination. If the connect-time hook cannot be installed, it refuses to exist."""

    label = "omnirank"
    backend_cls: type[GuardedBackend] = GuardedBackend
    cancel_reason = "cancelled"

    def __init__(self, policy: EgressPolicy, *,
                 cancel: Callable[[], threading.Event | None] | None = None,
                 budget: Budget | None = None):
        self._policy = policy
        self._cancel_provider = cancel
        self._budget = budget
        self._inner = httpx.HTTPTransport()
        pool = getattr(self._inner, "_pool", None)
        self.connect_time_check = pool is not None and hasattr(pool, "_network_backend")
        if not self.connect_time_check:
            raise RuntimeError("the connect-time address check cannot be installed (httpx/"
                               f"httpcore internals changed); {self.label} refuses to fetch")
        pool._network_backend = self.backend_cls(policy)

    def check_request(self, request: httpx.Request) -> None:
        """Hook for subclasses: raise ``PolicyError`` to refuse a request."""

    def _clock(self) -> Callable[[], float]:
        return self._budget.now if self._budget is not None else time.monotonic

    def _past_deadline(self, request: httpx.Request) -> httpx.ReadTimeout:
        return httpx.ReadTimeout(f"response not complete within the "
                                 f"{self._policy.fetch_deadline:g}s fetch deadline; refused "
                                 f"by {self.label}", request=request)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        cancel = self._cancel_provider() if self._cancel_provider is not None else None
        if cancel is not None and cancel.is_set():
            raise httpx.ConnectError(f"request cancelled: {self.cancel_reason}",
                                     request=request)
        clock = self._clock()
        started = clock()
        try:
            self.check_request(request)
            self._policy.check_url(str(request.url))
        except PolicyError as exc:
            raise httpx.ConnectError(f"blocked by {self.label} egress policy: {exc}",
                                     request=request) from None
        if self._budget is not None:
            reason = self._budget.start_request()
            if reason:
                raise BudgetExceeded(f"{reason}; refused by {self.label}", request=request)
        # Only encodings the stdlib can count while decoding (a 4 KiB gzip can inflate
        # to 4 GiB; the limits below are on DECODED bytes).
        request.headers["Accept-Encoding"] = ACCEPT_ENCODING
        deadline = started + self._policy.fetch_deadline
        # The deadline also bounds the wait for the response headers: every socket
        # timeout of this request is capped by the time left (httpcore applies them to
        # each connect, write and read, so a server that sends nothing is cut at the
        # deadline; one that trickles header bytes is cut at the first check below).
        remaining = max(deadline - clock(), 0.001)
        timeout = dict(request.extensions.get("timeout") or {})
        request.extensions["timeout"] = {
            key: remaining if timeout.get(key) is None else min(timeout[key], remaining)
            for key in ("connect", "read", "write", "pool")}
        try:
            response = self._inner.handle_request(request)
        except httpx.TimeoutException:
            if clock() >= deadline:
                raise self._past_deadline(request) from None
            raise
        if cancel is not None and cancel.is_set():
            response.close()
            raise httpx.ReadError(f"download cancelled: {self.cancel_reason}", request=request)
        if clock() > deadline:
            response.close()
            raise self._past_deadline(request)
        encoding = _content_encoding(response)
        decoder = None
        bodiless = _bodiless(request, response)
        if bodiless:
            pass                    # nothing to decode: the encoding header is moot
        elif encoding in ("gzip", "x-gzip", "deflate"):
            decoder = DecodedSize(encoding)
        elif encoding not in ("", "identity"):
            response.close()
            raise httpx.ReadError(f"response uses Content-Encoding {encoding[:40]!r}, which "
                                  f"was not offered ({ACCEPT_ENCODING}) and whose decoded size "
                                  f"cannot be bounded; refused by {self.label}",
                                  request=request)
        length = response.headers.get("content-length", "")
        if not bodiless and length.isdigit() and \
                int(length) > self._policy.max_response_bytes:
            response.close()
            raise httpx.ReadError(f"response body larger than "
                                  f"{self._policy.max_response_bytes} bytes; refused by "
                                  f"{self.label}", request=request)
        response.stream = BoundedStream(
            response.stream, request, max_bytes=self._policy.max_response_bytes,
            deadline=deadline,
            limit_s=self._policy.fetch_deadline, cancel=cancel, label=self.label,
            cancel_reason=self.cancel_reason, budget=self._budget, clock=clock,
            decoder=decoder)
        return response

    def close(self) -> None:
        self._inner.close()
