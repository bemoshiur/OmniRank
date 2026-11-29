"""Rate limiting for the public scanner: token buckets with an injectable clock."""
from __future__ import annotations

import ipaddress
import threading
import time
from collections import OrderedDict
from collections.abc import Callable


def client_key(ip: str) -> str:
    """The unit a client is limited by: an IPv4 address (IPv4-mapped IPv6 unwrapped), or
    an IPv6 /64 -- one subscriber usually holds a whole /64, so counting /128s would give
    a single client 2**64 separate buckets."""
    try:
        addr = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return ip
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return str(addr.ipv4_mapped)
        return str(ipaddress.IPv6Network((addr, 64), strict=False))
    return str(addr)


class TokenBucket:
    """``capacity`` tokens, refilled continuously at ``refill_per_second``."""

    def __init__(self, capacity: float, refill_per_second: float,
                 clock: Callable[[], float] = time.monotonic):
        self.capacity = float(capacity)
        self.rate = float(refill_per_second)
        self._clock = clock
        self._tokens = float(capacity)
        self._at = clock()

    def _refill(self) -> None:
        now = self._clock()
        if now > self._at:
            self._tokens = min(self.capacity, self._tokens + (now - self._at) * self.rate)
        self._at = now

    def peek(self, n: float = 1.0) -> bool:
        self._refill()
        return self._tokens >= n

    def take(self, n: float = 1.0) -> bool:
        self._refill()
        if self._tokens >= n:
            self._tokens -= n
            return True
        return False

    def retry_after(self, n: float = 1.0) -> float:
        """Seconds until ``n`` tokens are available (inf if the bucket never refills)."""
        self._refill()
        missing = n - self._tokens
        if missing <= 0:
            return 0.0
        if self.rate <= 0:
            return float("inf")
        return missing / self.rate


class RateLimiter:
    """A per-client-IP bucket and one global bucket. The per-IP bucket is checked first
    and the global one is only charged for a request the IP may make, so one client being
    refused cannot drain everyone's budget. At most ``max_tracked`` IPs are remembered
    (least recently seen evicted); the global bucket bounds what eviction could give."""

    def __init__(self, *, per_ip_capacity: float, per_ip_refill: float,
                 global_capacity: float, global_refill: float,
                 clock: Callable[[], float] = time.monotonic, max_tracked: int = 10_000):
        self._per_ip = (per_ip_capacity, per_ip_refill)
        self._clock = clock
        self._global = TokenBucket(global_capacity, global_refill, clock)
        self._buckets: OrderedDict[str, TokenBucket] = OrderedDict()
        self._max_tracked = max_tracked
        self._lock = threading.Lock()

    def allow(self, ip: str) -> tuple[bool, float]:
        """(allowed, seconds to wait before retrying)."""
        ip = client_key(ip)
        with self._lock:
            bucket = self._buckets.get(ip)
            if bucket is None:
                bucket = TokenBucket(*self._per_ip, self._clock)
                self._buckets[ip] = bucket
                while len(self._buckets) > self._max_tracked:
                    self._buckets.popitem(last=False)
            else:
                self._buckets.move_to_end(ip)
            if not bucket.peek():
                return False, bucket.retry_after()
            if not self._global.take():
                return False, self._global.retry_after()
            bucket.take()
            return True, 0.0
