"""`omnirank track` (search side): Search Console snapshots and deltas.

A snapshot is the read-only Search Analytics result for one property and one window
(``--since Nd``, ending ``GSC_DATA_LAG_DAYS`` before today unless ``--end`` is given):
the property totals and the top ``GSC_TOP_ROWS`` queries and pages by clicks. It is stored
as schema-versioned JSON in ``<root>/.omnirank/history/`` (atomic write, symlinks refused).

Deltas compare the new snapshot with the latest stored snapshot of the SAME property and
window length whose end date is earlier. Every delta is the difference of two stored
numbers; a key that is in only one snapshot's top list is listed as new/dropped, never
given an invented 0. Search Console "position" is an average over impressions, not an
exact daily rank.
"""
from __future__ import annotations

import hashlib
import math
import re
from datetime import date, timedelta
from pathlib import Path

from .. import clock
from ..connect.gsc import GscClient, validate_property
from . import constants as C
from .analysis import printable
from .storage import StorageError, read_json, state_subdir, write_json

SCHEMA = "omnirank.track.gsc-snapshot"
VERSION = 1
SUBDIR = "history"
_SINCE = re.compile(r"([1-9][0-9]{0,2})d")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_FILE = re.compile(r"gsc-([0-9a-f]{16})-(\d{4}-\d{2}-\d{2})-([1-9][0-9]{0,2})d\.json")
MAX_SNAPSHOT_FILES = 5000


class HistoryError(Exception):
    pass


def parse_since(text: str) -> int:
    m = _SINCE.fullmatch(text or "")
    if not m or not 1 <= int(m.group(1)) <= C.GSC_MAX_DAYS:
        raise HistoryError(f"--since must look like 7d or 28d (1d..{C.GSC_MAX_DAYS}d)")
    return int(m.group(1))


def _date(text: str, name: str) -> date:
    if not isinstance(text, str) or not _DATE.fullmatch(text):
        raise HistoryError(f"{name} must be YYYY-MM-DD")
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise HistoryError(f"{name} {text!r} is not a real date") from None


def window(days: int, end: str | None = None) -> tuple[str, str]:
    today = clock.today()
    d_end = _date(end, "--end") if end else today - timedelta(days=C.GSC_DATA_LAG_DAYS)
    if d_end > today:
        raise HistoryError(f"--end {end} is in the future (today is {today})")
    return (d_end - timedelta(days=days - 1)).isoformat(), d_end.isoformat()


def _rows(result) -> list[dict]:
    return [{"key": next(iter(r.dims.values())), "clicks": r.clicks,
             "impressions": r.impressions, "ctr": r.ctr, "position": r.position}
            for r in result.rows]


def pull(client: GscClient, site: str, start: str, end: str, *,
         top: int = C.GSC_TOP_ROWS) -> dict:
    validate_property(site)
    days = (_date(end, "end") - _date(start, "start")).days + 1
    totals = client.query(site, start, end, [], max_rows=1, row_limit=1)
    queries = client.query(site, start, end, ["query"], max_rows=top)
    pages = client.query(site, start, end, ["page"], max_rows=top)
    t = totals.rows[0] if totals.rows else None
    return {"schema": SCHEMA, "version": VERSION, "site": site, "start": start, "end": end,
            "days": days, "searchType": "web", "createdOn": clock.today().isoformat(),
            "totals": None if t is None else {"clicks": t.clicks, "impressions": t.impressions,
                                              "ctr": t.ctr, "position": t.position},
            "queries": _rows(queries), "pages": _rows(pages),
            "truncated": {"queries": queries.truncated, "pages": pages.truncated},
            "skippedRows": totals.skipped + queries.skipped + pages.skipped}


def _site_hash(site: str) -> str:
    return hashlib.sha256(site.encode("utf-8")).hexdigest()[:16]


def snapshot_name(site: str, end: str, days: int) -> str:
    _date(end, "end")
    return f"gsc-{_site_hash(site)}-{end}-{int(days)}d.json"


def save(root: str | Path, snap: dict) -> Path:
    d = state_subdir(root, SUBDIR)
    return write_json(d, snapshot_name(snap["site"], snap["end"], snap["days"]), snap)


def _valid(snap: object, site: str, days: int) -> bool:
    return (isinstance(snap, dict) and snap.get("schema") == SCHEMA
            and snap.get("version") == VERSION and snap.get("site") == site
            and snap.get("days") == days and isinstance(snap.get("end"), str)
            and isinstance(snap.get("queries"), list)
            and isinstance(snap.get("pages"), list)
            and (snap.get("totals") is None or isinstance(snap.get("totals"), dict)))


def previous(root: str | Path, cur: dict) -> tuple[dict | None, list[str]]:
    """The latest stored snapshot for the same property and window length that ends before
    ``cur``; unreadable or mismatching files are skipped with a note."""
    notes: list[str] = []
    try:
        d = state_subdir(root, SUBDIR, create=False)
    except StorageError as exc:
        return None, [str(exc)]
    if not d.is_dir():
        return None, notes
    h = _site_hash(cur["site"])
    candidates = []
    for i, p in enumerate(sorted(d.iterdir())):
        if i >= MAX_SNAPSHOT_FILES:
            notes.append(f"more than {MAX_SNAPSHOT_FILES} files in {d}; the rest were ignored")
            break
        m = _FILE.fullmatch(p.name)
        if m and m.group(1) == h and int(m.group(3)) == cur["days"] and m.group(2) < cur["end"]:
            candidates.append((m.group(2), p))
    for end, p in sorted(candidates, reverse=True):
        try:
            data = read_json(p, max_bytes=20_000_000)
        except StorageError:
            notes.append(f"{p.name} is not readable JSON; skipped")
            continue
        if _valid(data, cur["site"], cur["days"]) and not _finite_numbers(data):
            notes.append(f"{p.name} holds non-finite numbers (NaN/inf); treated as corrupt "
                         "and skipped")
            continue
        if not _valid(data, cur["site"], cur["days"]) or data["end"] != end:
            notes.append(f"{p.name} is not a snapshot of this property/window; skipped")
            continue
        return data, notes
    return None, notes


def _index(rows: list) -> dict[str, dict]:
    out = {}
    for r in rows:
        if isinstance(r, dict) and isinstance(r.get("key"), str) and r["key"] not in out:
            out[r["key"]] = r
    return out


def _num(v: object) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)


def _finite_numbers(snap: dict) -> bool:
    """Every number in the totals and rows is finite (a tampered NaN/inf is corrupt)."""
    t = snap.get("totals")
    if isinstance(t, dict) and not all(_num(t.get(k)) for k in ("clicks", "impressions",
                                                                 "ctr", "position")):
        return False
    for kind in ("queries", "pages"):
        for r in snap.get(kind, []):
            if isinstance(r, dict) and any(isinstance(v, float) and not math.isfinite(v)
                                           for v in r.values()):
                return False
    return True


def _movers(prev_rows: list, cur_rows: list, top: int) -> dict:
    p, c = _index(prev_rows), _index(cur_rows)
    both = [k for k in c if k in p and _num(c[k].get("clicks")) and _num(p[k].get("clicks"))]
    movers = []
    for k in both:
        delta = c[k]["clicks"] - p[k]["clicks"]
        pos = (c[k]["position"] - p[k]["position"]) if _num(c[k].get("position")) and \
            _num(p[k].get("position")) else None
        movers.append({"key": k, "clicks": c[k]["clicks"], "clicks_delta": delta,
                       "position_delta": pos})
    movers.sort(key=lambda m: (-abs(m["clicks_delta"]), m["key"]))
    return {"movers": [m for m in movers if m["clicks_delta"] != 0][:top],
            "new": sorted(k for k in c if k not in p)[:top],
            "dropped": sorted(k for k in p if k not in c)[:top],
            "compared": len(both)}


def compare(prev: dict, cur: dict, *, top: int = 10) -> dict:
    tp, tc = prev.get("totals"), cur.get("totals")
    totals = None
    if isinstance(tp, dict) and isinstance(tc, dict) and all(
            _num(tp.get(k)) and _num(tc.get(k)) for k in ("clicks", "impressions", "ctr",
                                                          "position")):
        totals = {"clicks": tc["clicks"] - tp["clicks"],
                  "impressions": tc["impressions"] - tp["impressions"],
                  "ctr_pp": (tc["ctr"] - tp["ctr"]) * 100,
                  "position": tc["position"] - tp["position"]}
    overlap = None
    try:
        overlap = max(0, (date.fromisoformat(prev["end"]) - date.fromisoformat(cur["start"]))
                      .days + 1)
    except (KeyError, TypeError, ValueError):
        overlap = None
    return {"totals": totals, "queries": _movers(prev.get("queries", []), cur["queries"], top),
            "pages": _movers(prev.get("pages", []), cur["pages"], top),
            "overlap_days": overlap}


def _g(x: float) -> str:
    return f"{x:+g}" if float(x) != int(x) else f"{int(x):+d}"


def format_report(cur: dict, prev: dict | None, delta: dict | None) -> str:
    lines = [(f"Search Console {printable(cur['site'])} {cur['start']}..{cur['end']} "
              f"({cur['days']} days, {cur['searchType']})")]
    t = cur.get("totals")
    if prev is None or delta is None:
        lines.append("  No previous snapshot for this property and window length: this one "
                     "is saved as the baseline. Run again later to see changes.")
    else:
        lines.append(f"  compared with the previous run's snapshot {prev['start']}..{prev['end']}")
        if delta.get("overlap_days"):
            lines.append(f"  note: the two windows overlap by {delta['overlap_days']} day(s), "
                         "so part of the change is shared data")
    if t is None:
        lines.append("  no Search Console data for this window")
    else:
        d = delta["totals"] if delta else None
        lines.append(f"  clicks {t['clicks']:g}"
                     + (f" ({_g(d['clicks'])} vs previous run)" if d else ""))
        lines.append(f"  impressions {t['impressions']:g}"
                     + (f" ({_g(d['impressions'])} vs previous run)" if d else ""))
        lines.append(f"  CTR {t['ctr'] * 100:.2f}%"
                     + (f" ({d['ctr_pp']:+.2f} percentage points)" if d else ""))
        lines.append(f"  average position {t['position']:.1f}"
                     + (f" ({d['position']:+.1f}; lower is better)" if d else "")
                     + " — Search Console reports an average over impressions, not an exact "
                       "daily rank")
        if delta is not None and delta["totals"] is None:
            lines.append("  totals are missing in one snapshot, so no total change is shown")
    if delta is not None:
        for kind in ("queries", "pages"):
            m = delta[kind]
            lines.append(f"  top {kind} movers by clicks (among {m['compared']} in both "
                         f"snapshots' top {C.GSC_TOP_ROWS}):")
            if not m["movers"]:
                lines.append("    none")
            for r in m["movers"]:
                pos = "" if r["position_delta"] is None else \
                    f", position {r['position_delta']:+.1f}"
                lines.append(f"    {printable(r['key'], limit=120)}: clicks {r['clicks']:g} "
                             f"({_g(r['clicks_delta'])}{pos})")
            if m["new"]:
                lines.append(f"    new in the top list: {len(m['new'])}")
            if m["dropped"]:
                lines.append(f"    no longer in the top list: {len(m['dropped'])}")
    if any(cur.get("truncated", {}).values()):
        lines.append(f"  only the top {C.GSC_TOP_ROWS} queries/pages by clicks are stored")
    return "\n".join(lines)
