"""Google Analytics 4 (spec 10.3): offline tag checks and READ-ONLY API clients.

Three parts, none of which ever writes anything to Google:

* ``analyze_tags`` / ``scan_tags`` -- offline HTML analysis of the gtag.js / Google Tag
  Manager snippets in your own files: duplicate tags, missing or wrong measurement IDs,
  ``page_view`` switched off, Consent Mode defaults missing or out of order. Findings only;
  OmniRank never measures traffic from HTML. Only real, executable ``<script>`` elements
  are read, and inside them only JavaScript *code* (string literals and comments are
  skipped), so a tag quoted in a comment, a ``<template>``, a JSON-LD block, ``<pre>`` text
  or a string is not mistaken for a live tag.
* ``Ga4Client`` -- the Data API ``runReport`` (sessions, engaged sessions, key events by
  channel group, organic landing page, country, device, AI-assistant session source) and
  Admin API reads (data streams, key events). Measurement Protocol is NOT implemented.
* ``ai_referral_summary`` -- the AI-assistant segment from the packaged
  ``data/ai_referrers.json``, always reported as a LOWER BOUND (referrers are often
  stripped).

Endpoints and names live in ``constants.py`` with the page and date they were read from.
"""
from __future__ import annotations

import json
import math
import os
import re
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from importlib import resources
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from bs4.element import Tag

from .. import clock
from .constants import (
    GA4_ADMIN_BASE,
    GA4_API_HOSTS,
    GA4_CONSENT_SOURCE,
    GA4_DATA_BASE,
    GA4_DIMENSIONS,
    GA4_MAX_LIMIT,
    GA4_METRICS,
    GA4_PAGE_VIEW_SOURCE,
)
from .http import ApiClient
from .secrets import redact

__all__ = [
    "GA4_API_HOSTS",
    "GA4_DIMENSIONS",
    "GA4_METRICS",
    "MAX_HTML_BYTES",
    "PRESETS",
    "TAGS_NOTE",
    "Ga4Client",
    "Ga4Error",
    "ai_referral_summary",
    "analyze_tags",
    "load_ai_referrers",
    "preset",
    "scan_tags",
    "search_console_link_guidance",
    "validate_property_id",
]

TAGS_NOTE = ("Findings only: OmniRank reads the tags in your HTML files; it does not measure "
             "or estimate traffic.")
MAX_HTML_BYTES = 5_000_000
MAX_CALLS = 2_000              # gtag() calls analysed per document
MAX_REST = 2_000               # characters of config options read per call
MAX_DOC_SCRIPT_CHARS = 2_000_000   # inline script characters analysed per document
MAX_RUN_CHARS = 50_000_000     # HTML characters read per `scan_tags` run
MAX_RUN_SECONDS = 60.0         # wall-clock budget per `scan_tags` run
MAX_REQUESTS = 200             # runReport requests per report
MAX_FILES = 5_000
MAX_ROWS_HARD = 1_000_000
MAX_ADMIN_PAGES = 50
MAX_VALUE = 2_000
SKIP_DIRS = frozenset({".git", ".hg", ".svn", ".omnirank", "node_modules", "__pycache__",
                       ".venv", "venv", ".next", ".nuxt", ".svelte-kit", ".cache"})
JS_TYPES = frozenset({"", "text/javascript", "application/javascript", "module",
                      "text/ecmascript", "application/ecmascript", "application/x-javascript"})
JSON_TYPES = frozenset({"application/ld+json", "application/json", "importmap",
                        "speculationrules"})

GA4_ID = re.compile(r"^G-[A-Z0-9]{4,20}\Z")
UA_ID = re.compile(r"^UA-\d{1,12}-\d{1,6}\Z")
OTHER_GOOGLE_ID = re.compile(r"^(?:AW|DC|GT|GTM)-[A-Za-z0-9_-]{1,30}\Z")
_GTM_ID = re.compile(r"^GTM-[A-Z0-9]{4,12}\Z")
_GTAG_CALL = re.compile(r"\bgtag\s{0,20}\(")
_GTM_SNIPPET = re.compile(
    r"\(\s{0,20}window\s{0,20},\s{0,20}document\s{0,20},\s{0,20}(['\"])script\1\s{0,20},"
    r"\s{0,20}(['\"])[A-Za-z_$][\w$]{0,40}\2\s{0,20},\s{0,20}(['\"])(GTM-[A-Z0-9]{4,12})\3"
    r"\s{0,20}\)")
_PAGE_VIEW_OFF = re.compile(r"""['"]?send_page_view['"]?\s{0,20}:\s{0,20}false\b""")
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,255}\.[A-Za-z]{2,24}")
_PROPERTY = re.compile(r"^(?:properties/)?(\d{1,20})\Z")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")


class Ga4Error(Exception):
    def __init__(self, message: str):
        super().__init__(redact(message))


# --- offline tag analysis ----------------------------------------------------------------------

def _code_flags(js: str) -> bytearray:
    """1 for each character that is JavaScript code, 0 inside strings, templates and comments.

    One linear pass. Regex literals are not recognised (a quote inside one can shift the
    state); the effect is conservative: code after it may be read as a string and ignored.
    """
    n = len(js)
    flags = bytearray(n)
    i = 0
    while i < n:
        c = js[i]
        if c in "'\"`":
            j = i + 1
            while j < n and js[j] != c:
                j += 2 if js[j] == "\\" else 1
            i = j + 1
            continue
        if c == "/" and i + 1 < n and js[i + 1] == "/":
            j = js.find("\n", i)
            i = n if j < 0 else j
            continue
        if c == "/" and i + 1 < n and js[i + 1] == "*":
            j = js.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        flags[i] = 1
        i += 1
    return flags


def _string_at(js: str, i: int, limit: int = 200) -> tuple[str | None, int]:
    """A quoted string literal starting at ``i`` (after whitespace): (value, end index)."""
    n = len(js)
    while i < n and js[i] in " \t\r\n":
        i += 1
    if i >= n or js[i] not in "'\"":
        return None, i
    quote, j, out = js[i], i + 1, []
    while j < n and js[j] != quote and len(out) <= limit:
        if js[j] == "\\" and j + 1 < n:
            out.append(js[j + 1])
            j += 2
            continue
        out.append(js[j])
        j += 1
    if j >= n or js[j] != quote:
        return None, j
    return "".join(out), j + 1


def _close_parens(js: str, flags: bytearray) -> dict[int, int]:
    """One pass: the index of each code ``(`` -> the index of its matching ``)`` (code
    characters only; unmatched opens map to the end of the script)."""
    stack: list[int] = []
    match: dict[int, int] = {}
    for j, ch in enumerate(js):
        if not flags[j]:
            continue
        if ch == "(":
            stack.append(j)
        elif ch == ")" and stack:
            match[stack.pop()] = j
    for j in stack:
        match[j] = len(js)
    return match


@dataclass
class _Command:
    order: int
    command: str
    arg: str | None
    rest: str


@dataclass
class _Scan:
    loaders: list[tuple[int, str | None]] = field(default_factory=list)   # (order, id)
    gtm: list[str] = field(default_factory=list)
    commands: list[_Command] = field(default_factory=list)
    not_js: int = 0
    calls: int = 0
    chars: int = 0
    truncated: str | None = None


def _parse_js(js: str, base_order: int, scan: _Scan) -> None:
    js = str(js)                                   # never slice a NavigableString
    flags = _code_flags(js)
    closes: dict[int, int] | None = None
    for m in _GTAG_CALL.finditer(js):
        if not flags[m.start()]:
            continue
        if scan.calls >= MAX_CALLS:
            scan.truncated = (f"more than {MAX_CALLS} gtag() calls in one document; the "
                              "rest were not analysed")
            break
        scan.calls += 1
        command, pos = _string_at(js, m.end())
        if command is None:
            continue
        rest_start = pos
        arg = None
        k = pos
        while k < len(js) and k < pos + 100 and js[k] in " \t\r\n":
            k += 1
        if k < len(js) and js[k] == ",":
            arg, rest_start = _string_at(js, k + 1)
            if arg is None:
                rest_start = k + 1
        rest = ""
        if command == "config":                  # only config options are ever read
            if closes is None:
                closes = _close_parens(js, flags)
            end = closes.get(m.end() - 1, len(js))
            rest = js[rest_start:min(end, rest_start + MAX_REST)]
        scan.commands.append(_Command(base_order + m.start(), command, arg, rest))
    for m in _GTM_SNIPPET.finditer(js):
        if flags[m.start()]:
            scan.gtm.append(m.group(4))
            if len(scan.gtm) > MAX_CALLS:
                break


def _loader(src: str) -> tuple[str, str | None] | None:
    try:
        parts = urlsplit(src.strip())
    except ValueError:
        return None
    host = (parts.hostname or "").casefold()
    if host not in ("www.googletagmanager.com", "googletagmanager.com"):
        return None
    query = parse_qs(parts.query)
    ident = (query.get("id") or [None])[0]
    if parts.path == "/gtag/js":
        return "gtag", ident
    if parts.path == "/gtm.js":
        return "gtm", ident
    return None


def _scripts(soup: BeautifulSoup) -> Iterable[Tag]:
    for el in soup.find_all("script"):
        if el.find_parent(["template", "noscript", "textarea", "xmp"]) is not None:
            continue
        yield el


def _finding(fid: str, severity: str, message: str, evidence: str, path: str | None,
             source: str | None = None) -> dict:
    out = {"id": fid, "severity": severity, "message": message, "evidence": evidence,
           "path": path}
    if source:
        out["source"] = source
    return out


def _check_expect_id(expect_id: str | None) -> None:
    if expect_id is not None and not GA4_ID.match(expect_id):
        raise ValueError(f"--expect-id {expect_id[:40]!r} is not a GA4 measurement ID "
                         "(G- followed by upper-case letters and digits)")


def analyze_tags(html: str, *, path: str | None = None, expect_id: str | None = None) -> dict:
    """Findings for one HTML document. Never fetches anything."""
    _check_expect_id(expect_id)
    if len(html.encode("utf-8", errors="replace")) > MAX_HTML_BYTES:
        raise ValueError(f"the HTML is larger than {MAX_HTML_BYTES} bytes; not analysed")
    soup = BeautifulSoup(html, "lxml")
    scan = _Scan()
    order = 0
    for el in _scripts(soup):
        order += 1_000_000_000
        stype = (el.get("type") or "").strip().lower()
        src = el.get("src")
        text = str(el.string or el.get_text() or "")
        if stype not in JS_TYPES:
            if stype not in JSON_TYPES and ("gtag" in text or "googletagmanager" in text
                                            or "googletagmanager" in (src or "")):
                scan.not_js += 1
            continue
        if src:
            got = _loader(src)
            if got is not None:
                kind, ident = got
                if kind == "gtag":
                    scan.loaders.append((order, ident))
                elif ident:
                    scan.gtm.append(ident)
            continue
        if scan.chars + len(text) > MAX_DOC_SCRIPT_CHARS:
            scan.truncated = (f"more than {MAX_DOC_SCRIPT_CHARS} characters of inline script "
                              "in one document; the rest were not analysed")
            break
        scan.chars += len(text)
        _parse_js(text, order, scan)
        if scan.truncated:
            break
    return _findings(scan, path, expect_id)


def _findings(scan: _Scan, path: str | None, expect_id: str | None) -> dict:
    out: list[dict] = []
    configs = [c for c in scan.commands if c.command == "config"]
    consent_defaults = [c for c in scan.commands if c.command == "consent"
                        and c.arg == "default"]
    page_view_events = [c for c in scan.commands if c.command == "event"
                        and c.arg == "page_view"]
    loader_ids = [i for _, i in scan.loaders]
    config_ids = [c.arg for c in configs if c.arg is not None]
    all_ids = [i for i in loader_ids + config_ids if i]
    ga4_ids = sorted({i for i in all_ids if i.startswith("G-")})
    gtm = sorted({g for g in scan.gtm if _GTM_ID.match(g)})
    direct = bool(scan.loaders or configs)

    if not direct and not gtm:
        out.append(_finding("ga4.tag.none", "info",
                            "no gtag.js or Google Tag Manager snippet found in this file",
                            "[standard]", path))
    for ident in sorted(set(all_ids)):
        n_load, n_conf = loader_ids.count(ident), config_ids.count(ident)
        if n_load > 1 or n_conf > 1:
            out.append(_finding(
                "ga4.tag.duplicate", "warning",
                f"{ident} is loaded {n_load} time(s) and configured {n_conf} time(s) on this "
                "page; each extra `config` sends another page_view (double counting)",
                "[guideline]", path, GA4_PAGE_VIEW_SOURCE))
    if gtm and direct:
        out.append(_finding(
            "ga4.tag.gtm-and-gtag", "warning",
            f"Google Tag Manager ({', '.join(gtm)}) and a direct gtag.js tag are both on this "
            "page; if the container also fires a GA4 tag for the same ID, page views are "
            "counted twice. Check the container (OmniRank cannot see inside it)",
            "[heuristic]", path))
    if gtm and not direct:
        out.append(_finding(
            "ga4.tag.gtm-only", "info",
            f"only Google Tag Manager ({', '.join(gtm)}) is on this page: the GA4 measurement "
            "ID, page_view and Consent Mode settings live in the container and cannot be "
            "checked from the HTML", "[heuristic]", path))
    for ident in sorted(set(all_ids)):
        if GA4_ID.match(ident) or OTHER_GOOGLE_ID.match(ident):
            continue
        if UA_ID.match(ident):
            out.append(_finding(
                "ga4.id.not-ga4", "error",
                f"{ident} is a Universal Analytics property ID, not a GA4 measurement ID "
                "(Universal Analytics stopped processing data in 2023)", "[standard]", path))
        else:
            out.append(_finding(
                "ga4.id.invalid", "warning",
                f"{ident[:40]!r} does not look like a GA4 measurement ID (G- followed by "
                "upper-case letters and digits)", "[heuristic]", path))
    if direct and not all_ids:
        out.append(_finding(
            "ga4.id.missing", "error",
            "gtag.js is loaded without a measurement ID and no `gtag('config', ...)` names "
            "one", "[standard]", path))
    if scan.loaders and not any(c.arg and c.arg.startswith("G-") for c in configs):
        out.append(_finding(
            "ga4.page-view.missing", "warning",
            "gtag.js is loaded but no `gtag('config', 'G-...')` runs, so no page_view is sent",
            "[guideline]", path, GA4_PAGE_VIEW_SOURCE))
    off = [c for c in configs if _PAGE_VIEW_OFF.search(c.rest)]
    if off and not page_view_events:
        out.append(_finding(
            "ga4.page-view.disabled", "warning",
            "`send_page_view: false` is set and no `gtag('event', 'page_view', ...)` is sent "
            "on this page", "[guideline]", path, GA4_PAGE_VIEW_SOURCE))
    if configs:
        first_config = min(c.order for c in configs)
        if not consent_defaults:
            out.append(_finding(
                "ga4.consent.missing", "warning",
                "no `gtag('consent', 'default', ...)` on this page: Consent Mode defaults are "
                "not set (needed where a consent banner is required, e.g. the EEA/UK)",
                "[guideline]", path, GA4_CONSENT_SOURCE))
        elif min(c.order for c in consent_defaults) > first_config:
            out.append(_finding(
                "ga4.consent.order", "warning",
                "`gtag('consent', 'default', ...)` runs after `gtag('config', ...)`; Google "
                "requires the default before any command that sends measurement data",
                "[guideline]", path, GA4_CONSENT_SOURCE))
    if expect_id is not None and direct and set(ga4_ids) != {expect_id}:
        out.append(_finding(
            "ga4.id.unexpected", "error",
            f"expected only {expect_id}; found {', '.join(ga4_ids) or 'no GA4 ID'}",
            "[standard]", path))
    if scan.truncated:
        out.append(_finding("ga4.scan.truncated", "warning",
                            f"scan truncated: {scan.truncated}", "[heuristic]", path))
    if scan.not_js:
        out.append(_finding(
            "ga4.tag.not-javascript", "info",
            f"{scan.not_js} script(s) with a non-JavaScript type mention gtag or Tag Manager "
            "(often a consent manager holding them back); they were not analysed",
            "[heuristic]", path))
    return {"findings": out, "measurement_ids": ga4_ids, "gtm_containers": gtm}


def scan_tags(root: str | Path, *, expect_id: str | None = None,
              max_files: int = MAX_FILES) -> dict:
    """``analyze_tags`` over every .html/.htm file under ``root`` (no symlinks followed,
    dependency and VCS directories skipped)."""
    _check_expect_id(expect_id)
    root = Path(root)
    findings: list[dict] = []
    skipped: list[dict] = []
    scanned = 0
    run_chars = 0
    started = time.monotonic()
    stop: str | None = None
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        if stop:
            break
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS
                             and not os.path.islink(os.path.join(dirpath, d)))
        for name in sorted(filenames):
            if not name.lower().endswith((".html", ".htm")):
                continue
            full = Path(dirpath) / name
            rel = full.relative_to(root).as_posix()
            if full.is_symlink():
                skipped.append({"path": rel, "reason": "symlink (not followed)"})
                continue
            if scanned >= max_files:
                skipped.append({"path": rel, "reason": f"over the {max_files}-file limit"})
                continue
            try:
                if full.stat().st_size > MAX_HTML_BYTES:
                    skipped.append({"path": rel, "reason": "larger than "
                                    f"{MAX_HTML_BYTES} bytes"})
                    continue
                html = full.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                skipped.append({"path": rel, "reason": f"unreadable: {exc.strerror or exc}"})
                continue
            if run_chars + len(html) > MAX_RUN_CHARS:
                stop = f"the {MAX_RUN_CHARS}-character budget for one run was reached"
            elif time.monotonic() - started > MAX_RUN_SECONDS:
                stop = f"the {MAX_RUN_SECONDS:.0f}-second budget for one run was reached"
            if stop:
                break
            run_chars += len(html)
            scanned += 1
            findings.extend(analyze_tags(html, path=rel, expect_id=expect_id)["findings"])
    if stop:
        findings.append(_finding("ga4.scan.truncated", "warning",
                                 f"scan truncated: {stop}; {scanned} file(s) were analysed "
                                 "(use --file to check specific pages)", "[heuristic]", None))
    return {"files_scanned": scanned, "findings": findings, "skipped": skipped}


# --- data -------------------------------------------------------------------------------------

def load_ai_referrers(path: str | Path | None = None) -> dict:
    """The packaged AI-assistant source list (or ``path``), validated."""
    try:
        if path is None:
            raw = (resources.files("omnirank") / "data" / "ai_referrers.json").read_text(
                encoding="utf-8")
        else:
            raw = Path(path).read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise Ga4Error(f"cannot read the AI referrer list: {exc}") from None
    entries = data.get("entries") if isinstance(data, dict) else None
    if not isinstance(entries, list) or not entries or not isinstance(
            data.get("checked_on"), str):
        raise Ga4Error("the AI referrer list has no dated 'entries' list")
    for e in entries:
        ok = (isinstance(e, dict) and isinstance(e.get("name"), str)
              and isinstance(e.get("source"), str) and e["source"].startswith("https://")
              and isinstance(e.get("checked_on"), str)
              and isinstance(e.get("session_sources"), list) and e["session_sources"]
              and all(isinstance(s, str) and s and s == s.lower()
                      for s in e["session_sources"]))
        if not ok:
            raise Ga4Error("an AI referrer entry needs name, session_sources (lower case), "
                           "an https source and checked_on")
    return data


LOWER_BOUND_CAVEAT = (
    "This is a LOWER BOUND. Many AI assistants, their mobile apps and in-app browsers strip "
    "or never send the referrer, so those visits show up as Direct (or another channel) and "
    "are not counted here. Only the session sources listed in data/ai_referrers.json are "
    "matched; the list is checked by hand (see checked_on) and can be out of date.")


def ai_referral_summary(rows: Sequence[dict], data: dict) -> dict:
    by_source = {s: e["name"] for e in data["entries"] for s in e["session_sources"]}
    totals: dict[str, dict] = {}
    for row in rows:
        source = str(row.get("dimensions", {}).get("sessionSource", "")).lower()
        name = by_source.get(source)
        if name is None:
            continue
        cell = totals.setdefault(name, {"name": name, "sessions": 0, "engagedSessions": 0,
                                        "keyEvents": 0, "session_sources": []})
        for metric in ("sessions", "engagedSessions", "keyEvents"):
            value = row.get("metrics", {}).get(metric)
            if isinstance(value, int | float) and not isinstance(value, bool):
                cell[metric] += value
        if source not in cell["session_sources"]:
            cell["session_sources"].append(source)
    ordered = sorted(totals.values(), key=lambda c: (-c["sessions"], c["name"]))
    return {"lower_bound": True, "caveat": LOWER_BOUND_CAVEAT,
            "list_checked_on": data["checked_on"],
            "total_sessions_at_least": sum(c["sessions"] for c in ordered),
            "by_assistant": ordered}


# --- Data API ---------------------------------------------------------------------------------

ALL_METRICS = ["sessions", "engagedSessions", "keyEvents"]
PRESETS = ("channels", "organic-landing", "countries", "devices", "ai-referrals")


def preset(name: str, referrers: dict | None = None) -> tuple[list[str], list[str],
                                                                dict | None]:
    if name == "channels":
        return ["sessionDefaultChannelGroup"], list(ALL_METRICS), None
    if name == "organic-landing":
        return ["landingPage"], list(ALL_METRICS), {"filter": {
            "fieldName": "sessionDefaultChannelGroup",
            "stringFilter": {"matchType": "EXACT", "value": "Organic Search"}}}
    if name == "countries":
        return ["country"], list(ALL_METRICS), None
    if name == "devices":
        return ["deviceCategory"], list(ALL_METRICS), None
    if name == "ai-referrals":
        data = referrers or load_ai_referrers()
        values = sorted({s for e in data["entries"] for s in e["session_sources"]})
        return ["sessionSource"], list(ALL_METRICS), {"filter": {
            "fieldName": "sessionSource",
            "inListFilter": {"values": values, "caseSensitive": False}}}
    raise Ga4Error(f"unknown report {name[:40]!r}; choose one of {', '.join(PRESETS)}")


def validate_property_id(value: str) -> str:
    m = _PROPERTY.match(value or "")
    if not m:
        raise Ga4Error(f"{str(value)[:40]!r} is not a GA4 property ID (digits, e.g. 123456789, "
                       "or properties/123456789; it is not the G- measurement ID)")
    return f"properties/{m.group(1)}"


def _iso(value: str, name: str) -> date:
    try:
        if not _DATE.match(value or ""):
            raise ValueError
        return date.fromisoformat(value)
    except ValueError:
        raise Ga4Error(f"{name} {str(value)[:20]!r} is not a YYYY-MM-DD date") from None


def _scrub(value: str) -> str:
    return _EMAIL.sub("[email removed]", value[:MAX_VALUE])


def _metric(value: object) -> int | float | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        num = float(value)
    except ValueError:
        return None
    if not math.isfinite(num) or num < 0:
        return None
    return int(num) if num.is_integer() else num


def _headers(data: dict, key: str, want: Sequence[str]) -> None:
    headers = data.get(key)
    if headers is None:
        return
    names = [h.get("name") if isinstance(h, dict) else None for h in headers] if isinstance(
        headers, list) else None
    if names != list(want):
        raise Ga4Error(f"the report's {key} do not match the request; refusing to guess "
                       "which column is which")


@dataclass
class ReportResult:
    rows: list[dict]
    row_count: int | None = None
    skipped: int = 0
    truncated: bool = False
    requests: int = 0
    thresholded: bool | None = None


class Ga4Client:
    """Read-only. The bearer token only ever reaches GA4_API_HOSTS."""

    def __init__(self, api: ApiClient):
        self.api = api

    def run_report(self, property_id: str, start: str, end: str, dimensions: Sequence[str],
                   metrics: Sequence[str], *, dimension_filter: dict | None = None,
                   page_size: int = 10_000, max_rows: int = 100_000) -> ReportResult:
        prop = validate_property_id(property_id)
        d_start, d_end = _iso(start, "--start"), _iso(end, "--end")
        if d_start > d_end:
            raise Ga4Error(f"--start {start} is after --end {end}")
        if d_end > clock.today():
            raise Ga4Error(f"--end {end} is in the future (today is {clock.today()})")
        bad = [d for d in dimensions if d not in GA4_DIMENSIONS]
        bad += [m for m in metrics if m not in GA4_METRICS]
        if bad or not dimensions or not metrics:
            raise Ga4Error(f"unsupported dimension/metric {', '.join(bad) or '(none given)'}; "
                           f"dimensions: {', '.join(GA4_DIMENSIONS)}; metrics: "
                           f"{', '.join(GA4_METRICS)}")
        if not 1 <= page_size <= GA4_MAX_LIMIT or not 1 <= max_rows <= MAX_ROWS_HARD:
            raise Ga4Error(f"page size must be 1..{GA4_MAX_LIMIT} and max rows "
                           f"1..{MAX_ROWS_HARD}")
        url = f"{GA4_DATA_BASE}/{prop}:runReport"
        result = ReportResult(rows=[])
        offset = 0
        while True:
            limit = min(page_size, max_rows - len(result.rows))
            body = {"dateRanges": [{"startDate": start, "endDate": end}],
                    "dimensions": [{"name": d} for d in dimensions],
                    "metrics": [{"name": m} for m in metrics],
                    "offset": offset, "limit": limit}
            if dimension_filter is not None:
                body["dimensionFilter"] = dimension_filter
            data = self.api.request("POST", url, json_body=body)
            result.requests += 1
            rows = data.get("rows", [])
            count = data.get("rowCount", None)
            if not isinstance(rows, list):
                raise Ga4Error("the report's 'rows' is not a list")
            if count is not None and (not isinstance(count, int) or isinstance(count, bool)
                                      or count < 0):
                raise Ga4Error("the report's 'rowCount' is not a non-negative integer")
            _headers(data, "dimensionHeaders", dimensions)
            _headers(data, "metricHeaders", metrics)
            meta = data.get("metadata")
            if isinstance(meta, dict) and isinstance(meta.get("subjectToThresholding"), bool):
                result.thresholded = result.thresholded or meta["subjectToThresholding"]
            result.row_count = count if count is not None else len(rows) + offset
            any_valid = False
            for raw in rows[:limit]:
                parsed = self._row(raw, dimensions, metrics)
                if parsed is None:
                    result.skipped += 1
                else:
                    any_valid = True
                    result.rows.append(parsed)
            offset += len(rows)
            if not rows or offset >= result.row_count:
                break
            if not any_valid:
                result.truncated = True       # a page of nothing usable: stop, do not loop
                break
            if result.requests >= MAX_REQUESTS:
                result.truncated = True
                break
            if len(result.rows) >= max_rows:
                result.truncated = True
                break
        return result

    @staticmethod
    def _row(raw: object, dimensions: Sequence[str], metrics: Sequence[str]) -> dict | None:
        if not isinstance(raw, dict):
            return None
        dv, mv = raw.get("dimensionValues"), raw.get("metricValues")
        if not isinstance(dv, list) or not isinstance(mv, list) or len(dv) != len(
                dimensions) or len(mv) != len(metrics):
            return None
        dims = {}
        for name, cell in zip(dimensions, dv, strict=True):
            value = cell.get("value") if isinstance(cell, dict) else None
            if not isinstance(value, str):
                return None
            dims[name] = _scrub(value)
        mets = {}
        for name, cell in zip(metrics, mv, strict=True):
            value = _metric(cell.get("value") if isinstance(cell, dict) else None)
            if value is None:
                return None
            mets[name] = value
        return {"dimensions": dims, "metrics": mets}

    def _list(self, prop: str, resource: str) -> list[dict]:
        url = f"{GA4_ADMIN_BASE}/{validate_property_id(prop)}/{resource}"
        items: list[dict] = []
        token = None
        for _ in range(MAX_ADMIN_PAGES):
            params = {"pageSize": 200}
            if token:
                params["pageToken"] = token
            data = self.api.request("GET", url, params=params)
            got = data.get(resource, [])
            if not isinstance(got, list):
                raise Ga4Error(f"the {resource} response is not a list")
            items.extend(i for i in got if isinstance(i, dict))
            token = data.get("nextPageToken")
            if not isinstance(token, str) or not token:
                break
        return items

    def list_data_streams(self, prop: str) -> list[dict]:
        out = []
        for s in self._list(prop, "dataStreams"):
            web = s.get("webStreamData") if isinstance(s.get("webStreamData"), dict) else {}
            out.append({k: (v[:MAX_VALUE] if isinstance(v, str) else None) for k, v in (
                ("name", s.get("name")), ("type", s.get("type")),
                ("displayName", s.get("displayName")),
                ("measurementId", web.get("measurementId")),
                ("defaultUri", web.get("defaultUri")))})
        return out

    def list_key_events(self, prop: str) -> list[dict]:
        out = []
        for e in self._list(prop, "keyEvents"):
            out.append({"name": e.get("name") if isinstance(e.get("name"), str) else None,
                        "eventName": (e.get("eventName")[:200]
                                      if isinstance(e.get("eventName"), str) else None),
                        "countingMethod": (e.get("countingMethod")
                                           if isinstance(e.get("countingMethod"), str)
                                           else None),
                        "custom": e.get("custom") if isinstance(e.get("custom"), bool)
                        else None})
        return out


def search_console_link_guidance(prop: str) -> str:
    prop = validate_property_id(prop)
    return (f"Linked Search Console property for {prop}: OmniRank does not read this through "
            "the API, because no Admin API method that lists Search Console links was found "
            "in Google's reference (checked 2026-11-29); nothing was sent.\n"
            "Check it by hand: GA4 > Admin > Product links > Search Console links. A link "
            "lets GA4 show Search Console queries; it does not change either product's data.")
