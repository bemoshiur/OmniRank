"""Bounded in-memory LRU of scan results, addressed by content hash.

No accounts and no tracking: a result is stored under the hash of its content (the
shareable id) and remembered per scanned site for a short time so the same site is not
fetched again and again. Nothing about who asked is stored."""
from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict
from collections.abc import Callable


def content_id(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:32]


class ResultCache:
    def __init__(self, *, max_entries: int = 256, max_bytes: int = 32 * 1024 * 1024,
                 clock: Callable[[], float] = time.monotonic, max_targets: int = 4096):
        self.max_entries, self.max_bytes = max_entries, max_bytes
        self._clock = clock
        self._items: OrderedDict[str, bytes] = OrderedDict()
        self._targets: OrderedDict[str, tuple[str, float]] = OrderedDict()
        self._max_targets = max_targets
        self.total_bytes = 0
        self._lock = threading.Lock()

    def put(self, data: bytes, key: str | None = None) -> str | None:
        """Store ``data``; returns its id, or None when it alone exceeds the byte bound."""
        if len(data) > self.max_bytes:
            return None
        rid = key or content_id(data)
        with self._lock:
            old = self._items.pop(rid, None)
            if old is not None:
                self.total_bytes -= len(old)
            self._items[rid] = data
            self.total_bytes += len(data)
            while len(self._items) > self.max_entries or self.total_bytes > self.max_bytes:
                _, dropped = self._items.popitem(last=False)
                self.total_bytes -= len(dropped)
        return rid

    def get(self, rid: str) -> bytes | None:
        with self._lock:
            data = self._items.get(rid)
            if data is not None:
                self._items.move_to_end(rid)
            return data

    def remember(self, target: str, rid: str) -> None:
        with self._lock:
            self._targets.pop(target, None)
            self._targets[target] = (rid, self._clock())
            while len(self._targets) > self._max_targets:
                self._targets.popitem(last=False)

    def latest(self, target: str, *, max_age: float) -> str | None:
        with self._lock:
            entry = self._targets.get(target)
            if entry is None:
                return None
            rid, at = entry
            if self._clock() - at > max_age or rid not in self._items:
                del self._targets[target]
                return None
            return rid
