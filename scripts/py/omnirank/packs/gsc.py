"""Search Console CSV input for the blog pack (no API; an optional offline export).

Columns this module understands (matched case-insensitively; English plus best-effort
Spanish, French, German and Portuguese header names, which are NOT verified against real
exports in those languages -- an unrecognised header is a refusal, never a guess):

    Clicks        required
    Query         needed for cannibalization
    Page          needed for decay (and for mapping results to posts)
    Impressions   used for the noise floor and shares when present
    Position      informational
    Date          optional, ISO YYYY-MM-DD; lets decay split one export into two windows

Cannibalization = one query with impressions on two or more distinct pages. Decay = a
page's clicks fell between two date ranges (two exports, or one export with a Date
column). Neither says WHY: a falling page may be seasonal, out-ranked or simply dropped
from a truncated export, and several pages ranking for one query is not an error in
itself. Both are lists of things to look at.
"""
from __future__ import annotations

import csv
import io
import math
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from .model import ADVICE, WARNING, PackError

MAX_ROWS = 500_000
FIELD_LIMIT = 131_072
EXPORT_ROW_LIMIT = 1000

HEADERS = {
    "query": {"query", "queries", "top queries", "search query", "search queries", "consulta",
              "consultas", "consultas principales", "requête", "requete", "requêtes",
              "requêtes les plus fréquentes", "suchanfrage", "suchanfragen",
              "häufigste suchanfragen", "consulta de pesquisa", "principais consultas"},
    "page": {"page", "pages", "top pages", "landing page", "url", "seite", "seiten",
             "top-seiten", "página", "pagina", "páginas", "paginas", "páginas principales",
             "pages les plus fréquentes", "principais páginas", "página de destino"},
    "clicks": {"clicks", "click", "clics", "klicks", "cliques"},
    "impressions": {"impressions", "impresiones", "impressionen", "impressões", "impressoes"},
    "position": {"position", "average position", "avg. position", "posición", "posicion",
                 "posición media", "durchschnittliche position", "position moyenne",
                 "posição", "posição média"},
    "date": {"date", "fecha", "datum", "data"},
}
REQUIRED_MESSAGE = (
    "a Search Console export needs a 'Clicks' column and a 'Page' column (decay) and/or a "
    "'Query' and 'Page' column (cannibalization); 'Impressions' and 'Date' are optional"
)


class GscError(PackError):
    """The CSV cannot be used. The message says what was needed and what was found."""


@dataclass(frozen=True)
class Row:
    query: str | None
    page: str | None
    clicks: int
    impressions: int | None
    position: float | None
    date: str | None


@dataclass
class Table:
    path: str
    columns: dict[str, str] = field(default_factory=dict)
    rows: list[Row] = field(default_factory=list)
    delimiter: str = ","
    bad_rows: int = 0
    bad_sample: str = ""
    truncated: bool = False


def norm_page(url: str) -> str:
    url = url.strip()
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    path = parts.path.rstrip("/") if len(parts.path) > 1 else parts.path
    path = path.removesuffix("/index.html")
    base = f"{parts.scheme}://{parts.netloc.lower()}{path}" if parts.scheme else path
    return base + (f"?{parts.query}" if parts.query else "")


def norm_query(q: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", q).casefold().split())


def _header_key(text: str) -> str:
    return " ".join(text.replace("﻿", "").replace("\u200b", "").strip().casefold().split())


def _int(text: str) -> int | None:
    """An integer count. Thousands separators ("1,234", "1.234.567") and zero decimals
    ("12.0", "1,234.00") are accepted; "3.5" or "12.25" are NOT counts and are rejected."""
    s = text.strip().replace("\xa0", "").replace(" ", "").replace("\u202f", "")
    s = s.replace("\u2019", "").replace("'", "")
    if not s or len(s) > 20 or not s.isascii():
        return None
    parts = re.split(r"[.,]", s)
    if len(parts) > 1 and parts[-1] and set(parts[-1]) == {"0"} and len(parts[-1]) != 3:
        parts = parts[:-1]                      # a zero decimal: "12.0", "1,234.00"
    if len(parts) == 1:
        return int(parts[0]) if parts[0].isdigit() and len(parts[0]) <= 12 else None
    if not (1 <= len(parts[0]) <= 3 and all(p.isdigit() for p in parts)
            and all(len(p) == 3 for p in parts[1:])):
        return None
    return int("".join(parts))


def _float(text: str) -> float | None:
    s = text.strip().replace("\xa0", "").replace(" ", "").replace(" ", "")
    if not s:
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        v = float(s)
    except ValueError:
        return None
    if math.isnan(v) or v < 0 or v > 100_000:
        return None
    return v


def _sniff(first_line: str) -> str:
    counts = {d: 0 for d in (",", ";", "\t")}
    quote = False
    for ch in first_line:
        if ch == '"':
            quote = not quote
        elif not quote and ch in counts:
            counts[ch] += 1
    best = max(counts, key=lambda d: counts[d])
    return best if counts[best] else ","


def load_export(path: str | Path) -> Table:
    path = Path(path)
    try:
        raw = path.open("rb")
    except OSError as exc:
        raise GscError(f"cannot open {path}: {exc.strerror or exc}") from exc
    old_limit = csv.field_size_limit(FIELD_LIMIT)
    try:
        with raw:
            head = raw.read(4)
            raw.seek(0)
            enc = "utf-16" if head[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
            text = io.TextIOWrapper(raw, encoding=enc, errors="strict", newline="")
            try:
                first = text.readline()
                text.seek(0)
            except UnicodeDecodeError as exc:
                raise GscError(f"{path} is not valid UTF-8 or UTF-16 text") from exc
            delim = _sniff(first)
            reader = csv.reader(text, delimiter=delim)
            try:
                header = next(reader, None)
                if not header:
                    raise GscError(f"{path} is empty")
                table = _read_rows(path, reader, header, delim)
            except UnicodeDecodeError as exc:
                raise GscError(f"{path} is not valid UTF-8 or UTF-16 text") from exc
            except csv.Error as exc:
                raise GscError(f"{path} is not a readable CSV ({exc}); a field may exceed "
                               f"{FIELD_LIMIT} characters") from exc
            return table
    finally:
        csv.field_size_limit(old_limit)


def _read_rows(path: Path, reader, header: list[str], delim: str) -> Table:
    index: dict[str, int] = {}
    names: dict[str, str] = {}
    for i, h in enumerate(header):
        key = _header_key(h)
        for role, aliases in HEADERS.items():
            if key in aliases and role not in index:
                index[role] = i
                names[role] = h.replace("﻿", "").strip()
    has_dim = "query" in index or "page" in index
    if "clicks" not in index or not has_dim:
        found = ", ".join(repr(h.strip()) for h in header[:12])
        raise GscError(f"{path} cannot be used: {REQUIRED_MESSAGE}. Headers found: {found}. "
                       "The Search Console web UI exports one dimension per table (Queries, "
                       "Pages, Dates, ...), so a single file with both Query and Page needs "
                       "the Search Console API, Looker Studio or the bulk data export; a "
                       "Pages table alone is enough for decay")
    table = Table(str(path), columns=names, delimiter=delim)
    ncols = len(header)
    for fields_ in reader:
        if not fields_ or all(not f.strip() for f in fields_):
            continue
        if len(table.rows) >= MAX_ROWS:
            table.truncated = True
            break
        if len(fields_) < ncols:
            table.bad_rows += 1
            continue
        clicks = _int(fields_[index["clicks"]])
        if clicks is None:
            table.bad_rows += 1
            table.bad_sample = table.bad_sample or (
                f"Clicks value {fields_[index['clicks']][:20]!r} is not a whole number")
            continue
        impressions = _int(fields_[index["impressions"]]) if "impressions" in index else None
        if "impressions" in index and impressions is None:
            table.bad_rows += 1
            table.bad_sample = table.bad_sample or (
                f"Impressions value {fields_[index['impressions']][:20]!r} is not a whole number")
            continue
        position = _float(fields_[index["position"]]) if "position" in index else None
        query = fields_[index["query"]].strip() if "query" in index else None
        page = norm_page(fields_[index["page"]]) if "page" in index else None
        when = fields_[index["date"]].strip() if "date" in index else None
        if (query is not None and not query) or (page is not None and not page):
            table.bad_rows += 1
            continue
        table.rows.append(Row(query, page, clicks, impressions, position, when))
    return table


# --- analyses ---------------------------------------------------------------------------------------


def cannibalization(table: Table, min_impressions: int = 10, limit: int = 200) -> list[dict] | None:
    """Queries with impressions on at least two distinct pages; None if columns are missing."""
    if "query" not in table.columns or "page" not in table.columns:
        return None
    has_imp = "impressions" in table.columns
    agg: dict[str, dict[str, list]] = {}
    shown: dict[str, str] = {}
    for r in table.rows:
        if r.query is None or r.page is None:
            continue
        q = norm_query(r.query)
        shown.setdefault(q, r.query)
        cell = agg.setdefault(q, {}).setdefault(r.page, [0, 0, 0.0, 0])
        cell[0] += r.clicks
        cell[1] += r.impressions or 0
        if r.position is not None:
            weight = r.impressions or 1
            cell[2] += r.position * weight
            cell[3] += weight
    out: list[dict] = []
    for q, pages in agg.items():
        qualifying = {p: c for p, c in pages.items()
                      if (c[1] >= min_impressions if has_imp else c[0] >= 1)}
        if len(qualifying) < 2:
            continue
        total_imp = sum(c[1] for c in qualifying.values())
        total_clicks = sum(c[0] for c in qualifying.values())
        denom = total_imp if has_imp and total_imp else (total_clicks or 1)
        rows = []
        for p, c in sorted(qualifying.items(), key=lambda kv: (-kv[1][1], -kv[1][0], kv[0])):
            share = (c[1] if has_imp and total_imp else c[0]) / denom
            rows.append({"page": p, "clicks": c[0], "impressions": c[1] if has_imp else None,
                         "position": round(c[2] / c[3], 1) if c[3] else None,
                         "share_of_impressions": share})
        out.append({"query": shown[q], "pages": rows, "total_impressions": total_imp,
                    "total_clicks": total_clicks,
                    "share_basis": "impressions" if has_imp and total_imp else "clicks",
                    "min_impressions": min_impressions if has_imp else None})
    out.sort(key=lambda c: (-c["total_impressions"], -c["total_clicks"], c["query"]))
    return out[:limit]


def _clicks_by_page(rows) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in rows:
        if r.page is not None:
            out[r.page] = out.get(r.page, 0) + r.clicks
    return out


def decay(current: Table, previous: Table | None, *, window_days: int = 90,
          min_prev_clicks: int = 20, drop_ratio: float = 0.30, min_drop: int = 10) -> dict | None:
    """Pages whose clicks fell between two periods. None when neither a second export nor a
    Date column is available."""
    if previous is not None:
        for label, t in (("current", current), ("previous", previous)):
            if "page" not in t.columns:
                raise GscError(f"decay needs a 'Page' column in the {label} export "
                               f"({t.path}); {REQUIRED_MESSAGE}")
        prev_clicks = _clicks_by_page(previous.rows)
        cur_clicks = _clicks_by_page(current.rows)
        mode = "two-exports"
    elif "date" in current.columns and "page" in current.columns:
        days: list[tuple[date, Row]] = []
        for r in current.rows:
            try:
                d = date.fromisoformat((r.date or "").strip())
            except ValueError:
                raise GscError("the Date column must be ISO (YYYY-MM-DD); found "
                               f"{(r.date or '')[:20]!r}") from None
            days.append((d, r))
        if not days:
            raise GscError("the export has no rows to split into date windows")
        latest = max(d for d, _ in days)
        recent_start = latest - timedelta(days=window_days - 1)
        prior_start = latest - timedelta(days=2 * window_days - 1)
        if min(d for d, _ in days) > prior_start:
            raise GscError(f"decay from one export needs the Date column to cover "
                           f"{2 * window_days} days (two {window_days}-day windows ending "
                           f"{latest.isoformat()}); it starts {min(d for d, _ in days).isoformat()}")
        cur_clicks = _clicks_by_page(r for d, r in days if d >= recent_start)
        prev_clicks = _clicks_by_page(r for d, r in days if prior_start <= d < recent_start)
        mode = "date-column"
    else:
        return None
    decayed, absent = [], []
    for page, before in prev_clicks.items():
        if before < min_prev_clicks:
            continue
        if page not in cur_clicks:
            absent.append({"page": page, "previous_clicks": before})
            continue
        now = cur_clicks[page]
        # inclusive, exact integer test of "fell by at least drop_ratio" (default 30%)
        if before - now >= min_drop and now * 100 <= before * round(100 * (1 - drop_ratio)):
            decayed.append({"page": page, "previous_clicks": before, "current_clicks": now,
                            "drop_pct": round((before - now) * 100 / before, 1)})
    decayed.sort(key=lambda d: (-(d["previous_clicks"] - d["current_clicks"]), d["page"]))
    absent.sort(key=lambda a: (-a["previous_clicks"], a["page"]))
    return {"mode": mode, "decayed": decayed, "absent_from_current": absent,
            "thresholds": {"min_previous_clicks": min_prev_clicks, "drop_ratio": drop_ratio,
                           "min_drop_clicks": min_drop}}


# --- wiring into the blog pack ----------------------------------------------------------------------


def analyse_gsc(run, posts, csv_path, prev_path) -> dict:
    from .blog_cross import _seg

    if not csv_path:
        raise GscError("--gsc-prev-csv needs --gsc-csv (the more recent export)")
    cur = load_export(csv_path)
    prev = load_export(prev_path) if prev_path else None
    for t in (cur, prev):
        if t is None:
            continue
        if len(t.rows) + t.bad_rows == EXPORT_ROW_LIMIT:
            run.note(f"{t.path} has exactly 1,000 rows, Search Console's export limit; it is "
                     "probably truncated, so a page missing from it is not evidence it lost "
                     "traffic")
        if t.truncated:
            run.note(f"{t.path}: only the first {MAX_ROWS} rows were read")
        if t.bad_rows:
            run.note(f"{t.path}: {t.bad_rows} row(s) skipped (non-numeric or short rows); "
                     f"first problem: {t.bad_sample or 'short row'}")

    slug_map: dict[str, list] = {}
    for p in posts:
        for key in dict.fromkeys((p.slug, p.stem)):
            slug_map.setdefault(key, []).append(p)

    def post_for(url: str):
        got = slug_map.get(_seg(url)) or []
        return got[0] if len(got) == 1 else None

    result: dict = {"files": [str(csv_path)] + ([str(prev_path)] if prev_path else []),
                    "columns": cur.columns, "rows": len(cur.rows)}
    cann = cannibalization(cur)
    if cann is None:
        run.note("cannibalization skipped: the export has no Query and Page columns together")
    else:
        result["cannibalization"] = cann
        for c in cann[:50]:
            names = [(post_for(p["page"]).slug if post_for(p["page"]) else p["page"])
                     for p in c["pages"]]
            first = post_for(c["pages"][0]["page"])
            run.add("blog.gsc.cannibalization", WARNING,
                    f"query {c['query']!r} gets impressions on {len(c['pages'])} pages "
                    f"({', '.join(names)}; {c['total_impressions']} impressions together). "
                    "Several pages ranking for one query is not an error in itself; check "
                    "whether they serve different intents before merging, redirecting or "
                    "re-linking them", "[experimental]", first.path if first else None)
    dec = decay(cur, prev)
    if dec is None:
        run.note("content decay needs a second, earlier export (--gsc-prev-csv) or a Date "
                 "column covering two windows; not run")
    else:
        result["decay"] = dec
        if dec["mode"] == "two-exports":
            run.note("decay assumes both exports cover equal-length date ranges; the CSV does "
                     "not record its range, so clicks are compared as given")
        for d in dec["decayed"][:50]:
            post = post_for(d["page"])
            span = "the two windows" if dec["mode"] == "date-column" else "the two exports"
            run.add("blog.gsc.decay", WARNING,
                    f"{d['page']} clicks fell {d['previous_clicks']} -> {d['current_clicks']} "
                    f"({d['drop_pct']}%) between {span}. The cause is not known "
                    "(seasonality, ranking, search-result changes); review the post for stale "
                    "facts and set `updated` only if the content really changes, since a date "
                    "bump alone is fake freshness", "[correlational]",
                    post.path if post else None)
        if dec["absent_from_current"]:
            names = ", ".join(a["page"] for a in dec["absent_from_current"][:5])
            run.add("blog.gsc.absent-from-current", ADVICE,
                    f"{len(dec['absent_from_current'])} page(s) with clicks in the earlier "
                    f"export are missing from the current one ({names}); exports are cut off "
                    "at a row limit, so this is not evidence of decay", "[correlational]")
    return result
