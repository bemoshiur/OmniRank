"""Streaming, bounded readers for web-server access logs (spec 13.4 B3).

Formats:

* ``combined`` -- nginx/Apache "combined": ``ip ident user [time] "request" status size
  "referer" "user-agent"`` (extra trailing fields, e.g. nginx's request time, are allowed).
* ``common`` -- the Common Log Format: the same without referer and user-agent. It has NO
  user-agent field, so no bot can be identified from it (the report says so).
* ``cloudflare`` -- Cloudflare Logpush HTTP-requests NDJSON (``ClientRequestURI``,
  ``ClientRequestMethod``, ``ClientRequestUserAgent``, ``EdgeResponseStatus``,
  ``EdgeStartTimestamp``, ``ClientIP``).
* ``vercel`` -- Vercel log-drain / export NDJSON: request lines carry a ``proxy`` object
  (``path``, ``method``, ``userAgent``, ``statusCode``, ``clientIp``, ``timestamp`` in ms);
  lines without one (build or function output) are counted as non-request lines.
* ``json`` -- NDJSON where each line may be either JSON shape.

The JSON field names were written from the vendors' documentation as remembered offline and
are UNVERIFIED against a live export (docs/logs.md says how to check). A JSON *array* export
is not read (it cannot be streamed); convert it to one object per line first.

Nothing is ever loaded whole: lines are read with a length cap, gzip is detected by its
magic bytes and inflated with an expansion cap, and every file has byte, line and time
budgets. When a budget is hit the file is marked truncated and reading stops.
"""
from __future__ import annotations

import gzip
import json
import re
import time
import zlib
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

FORMATS = ("auto", "combined", "common", "cloudflare", "vercel", "json")
MAX_LINE_BYTES = 64 * 1024
DETECT_SAMPLE = 50
MAX_JSON_DEPTH = 64                 # the same result on every Python version (no recursion)
GZIP_MAGIC = b"\x1f\x8b"
GZIP_FLOOR_BYTES = 1024 * 1024      # a tiny .gz may always inflate to at least this
_TIME_CHECK_EVERY = 256

_MONTHS = {m: i for i, m in enumerate(
    ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)}
_QUOTED = r'"((?:[^"\\]|\\.){0,8192})"'
_CLF = (r'([^ ]{1,100}) [^ ]{1,200} [^ ]{1,200} \[([^\]]{1,40})\] ' + _QUOTED
        + r' ([0-9]{3}) (?:[0-9]{1,20}|-)')
_COMMON = re.compile(_CLF)
_COMBINED = re.compile(_CLF + " " + _QUOTED + " " + _QUOTED + r'(?: [^\n]{0,8192})?')
_CLF_TIME = re.compile(r'([0-9]{2})/([A-Z][a-z]{2})/([0-9]{4}):([0-9]{2}):([0-9]{2}):'
                       r'([0-9]{2}) ([+-])([0-9]{2})([0-9]{2})')
_REQUEST = re.compile(r'([A-Z]{1,16}) ([^ ]{1,8000})(?: HTTP/[0-9](?:\.[0-9])?)?')
_ISO = re.compile(r'([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})'
                  r'(?:\.[0-9]{1,9})?(Z|[+-][0-9]{2}:[0-9]{2})')
_MIN_YEAR, _MAX_YEAR = 2000, 2100


class LogFormatError(Exception):
    pass


@dataclass(frozen=True)
class Record:
    ip: str | None
    day: date
    method: str
    target: str
    status: int
    ua: str


@dataclass
class Budget:
    max_bytes: int = 2 * 1024 ** 3          # inflated bytes per file
    max_lines: int = 20_000_000
    max_seconds: float = 600.0
    max_line_bytes: int = MAX_LINE_BYTES
    gzip_max_ratio: int = 200


@dataclass
class FileStats:
    path: str
    format: str | None = None
    compressed: bool = False
    lines: int = 0
    blank: int = 0
    records: int = 0
    non_request: int = 0
    bytes_read: int = 0
    malformed: Counter = field(default_factory=Counter)
    truncated: str | None = None

    def as_dict(self) -> dict:
        return {"path": self.path, "format": self.format, "compressed": self.compressed,
                "lines": self.lines, "blank": self.blank, "records": self.records,
                "non_request": self.non_request, "malformed": dict(sorted(
                    self.malformed.items())), "truncated": self.truncated}


# --- single lines -----------------------------------------------------------------------------

def _valid_day(dt: datetime) -> date | None:
    day = dt.astimezone(UTC).date()
    return day if _MIN_YEAR <= day.year <= _MAX_YEAR else None


def _clf_day(raw: str) -> date | None:
    m = _CLF_TIME.fullmatch(raw)
    if not m or m.group(2) not in _MONTHS:
        return None
    try:
        offset = timedelta(hours=int(m.group(8)), minutes=int(m.group(9)))
        tz = timezone(-offset if m.group(7) == "-" else offset)
        dt = datetime(int(m.group(3)), _MONTHS[m.group(2)], int(m.group(1)), int(m.group(4)),
                      int(m.group(5)), int(m.group(6)), tzinfo=tz)
    except ValueError:
        return None
    return _valid_day(dt)


def _parse_clf(fmt: str, line: str) -> tuple[Record | None, str | None]:
    m = (_COMBINED if fmt == "combined" else _COMMON).fullmatch(line)
    if not m:
        return None, "unparsed"
    req = _REQUEST.fullmatch(m.group(3))
    day = _clf_day(m.group(2))
    if not req or day is None:
        return None, "unparsed"
    ua = m.group(6) if fmt == "combined" else ""
    return Record(ip=m.group(1), day=day, method=req.group(1), target=req.group(2),
                  status=int(m.group(4)), ua=ua), None


def _json_day(value: object) -> date | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        if value <= 0:
            return None
        for scale in (10 ** 9, 10 ** 6, 10 ** 3, 1):     # ns, us, ms, s by magnitude
            if value >= scale * 10 ** 8 or scale == 1:
                seconds = value / scale
                break
        try:
            return _valid_day(datetime.fromtimestamp(seconds, UTC))
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        m = _ISO.fullmatch(value)
        if not m:
            return None
        try:
            tz = UTC if m.group(7) == "Z" else datetime.strptime(m.group(7), "%z").tzinfo
            dt = datetime(*(int(m.group(i)) for i in range(1, 7)), tzinfo=tz)
        except ValueError:
            return None
        return _valid_day(dt)
    return None


def _status(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 999:
        return value
    return None


def _short_str(value: object, cap: int = 8192) -> str | None:
    return value if isinstance(value, str) and 0 < len(value) <= cap else None


def _cloudflare(d: dict) -> tuple[Record | None, str | None]:
    target = _short_str(d.get("ClientRequestURI"))
    method = _short_str(d.get("ClientRequestMethod"), 16)
    ua = d.get("ClientRequestUserAgent")
    status = _status(d.get("EdgeResponseStatus"))
    day = _json_day(d.get("EdgeStartTimestamp"))
    if target is None or method is None or not isinstance(ua, str) or status is None \
            or day is None:
        return None, "unparsed"
    ip = d.get("ClientIP") if isinstance(d.get("ClientIP"), str) else None
    return Record(ip=ip, day=day, method=method, target=target, status=status,
                  ua=ua[:8192]), None


def _vercel(d: dict) -> tuple[Record | None, str | None]:
    proxy = d.get("proxy")
    if proxy is None:
        return None, "not_request"
    if not isinstance(proxy, dict):
        return None, "unparsed"
    ua = proxy.get("userAgent")
    if isinstance(ua, list):
        ua = " ".join(u for u in ua if isinstance(u, str))
    target = _short_str(proxy.get("path"))
    method = _short_str(proxy.get("method"), 16)
    status = _status(proxy.get("statusCode"))
    day = _json_day(proxy.get("timestamp", d.get("timestamp")))
    if target is None or method is None or not isinstance(ua, str) or status is None \
            or day is None:
        return None, "unparsed"
    ip = proxy.get("clientIp") if isinstance(proxy.get("clientIp"), str) else None
    return Record(ip=ip, day=day, method=method, target=target, status=status,
                  ua=ua[:8192]), None


def _is_cloudflare(d: dict) -> bool:
    return "ClientRequestUserAgent" in d or "EdgeResponseStatus" in d


def _too_deep(line: str) -> bool:
    """True when brackets nest deeper than MAX_JSON_DEPTH (checked only when the line has
    that many opening brackets at all, so ordinary lines cost two str.count calls). Brackets
    inside strings are counted too: a legitimate log line never comes close."""
    if line.count("[") + line.count("{") <= MAX_JSON_DEPTH:
        return False
    depth = 0
    for ch in line:
        if ch in "[{":
            depth += 1
            if depth > MAX_JSON_DEPTH:
                return True
        elif ch in "]}":
            depth -= 1
    return False


def _parse_json(fmt: str, line: str) -> tuple[Record | None, str | None]:
    if _too_deep(line):
        return None, "bad_json"
    try:
        d = json.loads(line)
    except (ValueError, RecursionError):
        return None, "bad_json"
    if not isinstance(d, dict):
        return None, "unparsed"
    if fmt == "cloudflare":
        return _cloudflare(d)
    if fmt == "vercel":
        return _vercel(d)
    if _is_cloudflare(d):
        return _cloudflare(d)
    if "proxy" in d:
        return _vercel(d)
    return None, "unparsed"


def parse_line(fmt: str, line: str) -> tuple[Record | None, str | None]:
    """One line in a known format: ``(record, None)`` or ``(None, reason)``."""
    if fmt in ("combined", "common"):
        return _parse_clf(fmt, line)
    if fmt in ("cloudflare", "vercel", "json"):
        return _parse_json(fmt, line)
    raise ValueError(f"unknown format {fmt!r}")


def detect_format(sample: list[str]) -> str | None:
    """Conservative: the format that fits at least half of the non-blank sample lines (and
    yields at least one record), else None. JSON-looking samples are only tried as JSON,
    text samples only as combined/common; on a tie the first candidate wins."""
    lines = [s for s in sample if s.strip()][:DETECT_SAMPLE]
    if not lines:
        return None
    candidates = (("cloudflare", "vercel") if lines[0].lstrip().startswith("{")
                  else ("combined", "common"))
    best, best_fit = None, 0
    for fmt in candidates:
        fit = records = 0
        for line in lines:
            rec, reason = parse_line(fmt, line)
            if rec is not None:
                fit += 1
                records += 1
            elif reason == "not_request":
                fit += 1
        if records and fit > best_fit:
            best, best_fit = fmt, fit
    return best if best_fit * 2 >= len(lines) else None


# --- files ------------------------------------------------------------------------------------

class _Stop(Exception):
    def __init__(self, reason: str):
        self.reason = reason


def _raw_lines(path: Path, budget: Budget, stats: FileStats, now: Callable[[], float]
               ) -> Iterator[bytes | None]:
    """Yield each line (without the newline), or None for a line over the length cap."""
    with open(path, "rb") as fh:
        compressed = fh.read(2) == GZIP_MAGIC
    stats.compressed = compressed
    byte_cap = budget.max_bytes
    if compressed:
        size = path.stat().st_size
        byte_cap = min(byte_cap, max(size * budget.gzip_max_ratio, GZIP_FLOOR_BYTES))
    started = now()
    opener = gzip.open if compressed else open
    with opener(path, "rb") as fh:
        n = 0
        while True:
            try:
                chunk = fh.readline(budget.max_line_bytes + 1)
            except (OSError, EOFError, zlib.error) as exc:
                raise _Stop(f"gzip stream is corrupt or cut short ({type(exc).__name__}); "
                            "lines after that point were not read") from None
            if not chunk:
                return
            stats.bytes_read += len(chunk)
            too_long = len(chunk) > budget.max_line_bytes
            while too_long and not chunk.endswith(b"\n"):     # discard the rest, bounded
                if stats.bytes_read > byte_cap:
                    break
                try:
                    chunk = fh.readline(budget.max_line_bytes + 1)
                except (OSError, EOFError, zlib.error):
                    raise _Stop("gzip stream is corrupt or cut short") from None
                if not chunk:
                    break
                stats.bytes_read += len(chunk)
            if stats.bytes_read > byte_cap:
                raise _Stop("gzip expansion limit reached (possible decompression bomb)"
                            if compressed and byte_cap < budget.max_bytes
                            else f"byte budget of {budget.max_bytes} reached")
            if n >= budget.max_lines:
                raise _Stop(f"line budget of {budget.max_lines} reached")
            n += 1
            if n % _TIME_CHECK_EVERY == 0 and now() - started > budget.max_seconds:
                raise _Stop(f"time budget of {budget.max_seconds:g}s reached")
            yield None if too_long else chunk.rstrip(b"\r\n")


def _decode(raw: bytes) -> str | None:
    if b"\0" in raw:
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return text


def iter_records(path: str | Path, fmt: str, budget: Budget, stats: FileStats,
                 now: Callable[[], float] = time.monotonic) -> Iterator[Record]:
    """Stream the records of one file. ``fmt="auto"`` detects the format from the first
    lines; an undetectable file raises LogFormatError before any record is yielded."""
    path = Path(path)
    if fmt not in FORMATS:
        raise LogFormatError(f"unknown format {fmt!r}")
    source = _raw_lines(path, budget, stats, now)
    pending: list[bytes | None] = []
    if fmt == "auto":
        sample: list[str] = []
        try:
            for raw in source:
                pending.append(raw)
                text = None if raw is None else _decode(raw)
                if text is not None and text.strip():
                    sample.append(text)
                    if len(sample) >= DETECT_SAMPLE:
                        break
        except _Stop as stop:
            stats.truncated = stop.reason
        fmt = detect_format(sample) or ""
        if not fmt:
            raise LogFormatError(
                f"cannot detect the log format of {path.name}; pass --format "
                "(combined, common, cloudflare, vercel or json)")
    stats.format = fmt

    def raws() -> Iterator[bytes | None]:
        yield from pending
        if stats.truncated is None:
            yield from source

    try:
        for raw in raws():
            stats.lines += 1
            if raw is None:
                stats.malformed["too_long"] += 1
                continue
            text = _decode(raw)
            if text is None:
                stats.malformed["binary"] += 1
                continue
            if not text.strip():
                stats.blank += 1
                continue
            rec, reason = parse_line(fmt, text)
            if rec is not None:
                stats.records += 1
                yield rec
            elif reason == "not_request":
                stats.non_request += 1
            else:
                stats.malformed[reason or "unparsed"] += 1
    except _Stop as stop:
        stats.truncated = stop.reason
