"""Keyword analyses over a Search Console export.

Reused from ``omnirank.packs.gsc`` (not re-implemented): the CSV loader, ``cannibalization``
and ``decay``. Added here: query-level aggregation, striking distance, question mining,
heuristic intent labels, deterministic clustering and the optional volumes import.

Everything is deterministic: ties break on the query text, never on dict or set order.
"""
from __future__ import annotations

import csv
import io
import math
from dataclasses import dataclass
from pathlib import Path

from ..packs import gsc as pack_gsc
from ..packs.gsc import GscError, Table, norm_query
from . import constants as C
from . import source, text

MODES = ("striking", "decay", "cannibal", "cluster", "questions")
MAX_VOLUME_ROWS = 1_000_000
VOLUME_FIELD_LIMIT = 4096


class KeywordsError(GscError):
    """An input cannot be used; the message says what was needed."""


@dataclass(frozen=True)
class QueryStat:
    query: str                  # as shown in the export (first spelling seen)
    clicks: int
    impressions: int
    position: float | None      # impression-weighted average
    top_page: str | None


# --- aggregation --------------------------------------------------------------------------------

def aggregate_queries(table: Table) -> list[QueryStat]:
    """One row per query (NFKC/case-folded), summing over pages. Needs a Query column."""
    if "query" not in table.columns:
        raise KeywordsError(f"{table.path} has no 'Query' column; keyword analyses need one "
                            "(export the Queries table, or Query+Page via the API)")
    has_imp = "impressions" in table.columns
    shown: dict[str, str] = {}
    acc: dict[str, list] = {}       # key -> [clicks, impressions, pos*w, w, {page: weight}]
    for r in table.rows:
        if r.query is None:
            continue
        key = norm_query(r.query)
        shown.setdefault(key, r.query)
        a = acc.setdefault(key, [0, 0, 0.0, 0, {}])
        a[0] += r.clicks
        a[1] += r.impressions or 0
        if r.position is not None:
            w = (r.impressions if has_imp else 1) or 1
            a[2] += r.position * w
            a[3] += w
        if r.page is not None:
            a[4][r.page] = a[4].get(r.page, 0) + ((r.impressions if has_imp else r.clicks) or 0)
    out = []
    for key, a in acc.items():
        top = min(a[4], key=lambda p: (-a[4][p], p)) if a[4] else None
        out.append(QueryStat(shown[key], a[0], a[1], a[2] / a[3] if a[3] else None, top))
    out.sort(key=lambda s: (-s.impressions, -s.clicks, s.query))
    return out


# --- intent and questions -----------------------------------------------------------------------

def intent(query: str) -> str:
    """Heuristic label: navigational, transactional, commercial, informational, unclassified.

    Keyword-list based and checked in that priority order; the first token that matches wins.
    It looks at the words only, never at the results page, so treat it as a hint.
    """
    toks = set(text.tokens(query))
    first = text.tokens(query)[:1]
    for label, words in (("navigational", C.INTENT_NAVIGATIONAL),
                         ("transactional", C.INTENT_TRANSACTIONAL),
                         ("commercial", C.INTENT_COMMERCIAL)):
        if toks & words:
            return label
    if (first and first[0] in C.QUESTION_START_EN) or toks & C.QUESTION_ANY_BN \
            or toks & C.INTENT_INFORMATIONAL:
        return "informational"
    return "unclassified"


def is_question(query: str) -> bool:
    toks = text.tokens(query)
    if not toks:
        return False
    return (query.rstrip().endswith(("?", "？")) or toks[0] in C.QUESTION_START_EN
            or any(t in C.QUESTION_ANY_BN for t in toks))


# --- volumes (user supplied; never invented) ----------------------------------------------------

def _vol_int(s: str) -> int | None:
    s = s.strip().replace(",", "").replace(" ", "")
    return int(s) if s.isascii() and s.isdigit() and len(s) <= 12 else None


def _diff(s: str) -> float | None:
    try:
        v = float(s.strip())
    except ValueError:
        return None
    return v if math.isfinite(v) and 0 <= v <= 100 else None


def load_volumes(path: str | Path) -> tuple[dict[str, tuple[int, float | None]], dict]:
    """``keyword,volume[,difficulty]`` -> {normalised keyword: (volume, difficulty|None)}.

    A row with a missing or non-numeric volume is skipped (counted in ``bad_rows``); a
    difficulty outside 0..100 or non-numeric is dropped, the volume kept. Nothing is
    estimated or defaulted."""
    path = Path(path)
    try:
        raw = path.open("rb")
    except OSError as exc:
        raise KeywordsError(f"cannot open {path}: {exc.strerror or exc}") from exc
    old = csv.field_size_limit(VOLUME_FIELD_LIMIT)
    try:
        with raw:
            head = raw.read(2)
            raw.seek(0)
            enc = "utf-16" if head in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
            try:
                data = io.TextIOWrapper(raw, encoding=enc, errors="strict", newline="")
                first = data.readline()
                data.seek(0)
                delim = pack_gsc._sniff(first)
                reader = csv.reader(data, delimiter=delim)
                header = next(reader, None) or []
                names = [pack_gsc._header_key(h) for h in header]
                kw_i = next((i for i, n in enumerate(names) if n in ("keyword", "keywords",
                                                                     "query", "term")), None)
                vol_i = next((i for i, n in enumerate(names)
                              if n in ("volume", "search volume", "monthly volume")), None)
                dif_i = next((i for i, n in enumerate(names)
                              if n in ("difficulty", "keyword difficulty", "kd")), None)
                if kw_i is None or vol_i is None:
                    raise KeywordsError(
                        f"{path} needs columns 'keyword' and 'volume' (optional 'difficulty'); "
                        f"found: {', '.join(repr(h.strip()) for h in header[:8])}")
                out: dict[str, tuple[int, float | None]] = {}
                rows = bad = 0
                for rec in reader:
                    if not rec or all(not f.strip() for f in rec):
                        continue
                    rows += 1
                    if rows > MAX_VOLUME_ROWS:
                        break
                    if len(rec) <= max(kw_i, vol_i):
                        bad += 1
                        continue
                    vol = _vol_int(rec[vol_i])
                    key = norm_query(rec[kw_i])
                    if vol is None or not key:
                        bad += 1
                        continue
                    dif = _diff(rec[dif_i]) if dif_i is not None and dif_i < len(rec) else None
                    out[key] = (vol, dif)
            except UnicodeDecodeError as exc:
                raise KeywordsError(f"{path} is not valid UTF-8 or UTF-16 text") from exc
            except csv.Error as exc:
                raise KeywordsError(f"{path} is not a readable CSV ({exc})") from exc
    finally:
        csv.field_size_limit(old)
    return out, {"rows": rows, "bad_rows": bad}


def _with_volume(item: dict, volumes) -> dict:
    if volumes is not None:
        got = volumes.get(norm_query(item["query"]))
        item["volume"], item["difficulty"] = got if got else (None, None)
    return item


# --- striking distance --------------------------------------------------------------------------

def striking(stats: list[QueryStat], *, min_impressions: int = C.DEFAULT_MIN_IMPRESSIONS,
             volumes=None) -> list[dict] | None:
    """Queries whose average position is 8..20 inclusive. None when there is no Position
    column. Ordered by impressions; no click gain is estimated (that needs a CTR model that
    this tool does not claim to have)."""
    if not any(s.position is not None for s in stats):
        return None
    out = []
    for s in stats:
        if s.position is None or s.impressions < min_impressions:
            continue
        # the RAW average decides membership; the shown position is rounded to one decimal
        if C.STRIKING_MIN_POSITION <= s.position <= C.STRIKING_MAX_POSITION:
            out.append(_with_volume({
                "query": s.query, "position": round(s.position, 1),
                "impressions": s.impressions, "clicks": s.clicks, "top_page": s.top_page,
                "intent": intent(s.query)}, volumes))
    return out


# --- questions ----------------------------------------------------------------------------------

def questions(stats: list[QueryStat], *, min_impressions: int = C.DEFAULT_MIN_IMPRESSIONS,
              volumes=None) -> list[dict]:
    return [_with_volume({"query": s.query, "impressions": s.impressions, "clicks": s.clicks,
                          "position": None if s.position is None else round(s.position, 1),
                          "top_page": s.top_page, "intent": intent(s.query),
                          "evidence": C.EVIDENCE}, volumes)
            for s in stats if s.impressions >= min_impressions and is_question(s.query)]


# --- reused computations ------------------------------------------------------------------------

def cannibalization(table: Table, **kw):
    got = pack_gsc.cannibalization(table, **kw)
    if got is not None:
        for c in got:
            c["evidence"] = C.EVIDENCE_TAGS["cannibal"]
    return got


def decay(current: Table, previous: Table | None, **kw):
    got = pack_gsc.decay(current, previous, **kw)
    if got is not None:
        got["evidence"] = C.EVIDENCE_TAGS["decay"]
    return got


# --- clustering ---------------------------------------------------------------------------------

def cluster(stats: list[QueryStat], *, max_queries: int = C.CLUSTER_MAX_QUERIES,
            volumes=None) -> dict:
    """Group queries whose content-token sets have Jaccard similarity >= 1/2 (union-find,
    so the grouping is transitive). Considers the ``max_queries`` highest-impression queries;
    a token shared by more than ``CLUSTER_MAX_TOKEN_FANOUT`` queries is not used to find
    candidate pairs (so a pair that shares only such tokens is not compared)."""
    ordered = sorted(stats, key=lambda s: (-s.impressions, -s.clicks, s.query))
    used = ordered[:max_queries]
    sets = [frozenset(text.content_tokens(s.query)) for s in used]
    parent = list(range(len(used)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    index: dict[str, list[int]] = {}
    for i, ts in enumerate(sets):
        for t in ts:
            index.setdefault(t, []).append(i)
    # No set of already-compared pairs: union-find makes a repeated comparison harmless, and
    # such a set would grow without bound. Work is capped by CLUSTER_MAX_PAIRS instead.
    budget = C.CLUSTER_MAX_PAIRS
    truncated = False
    num, den = C.CLUSTER_JACCARD_NUM, C.CLUSTER_JACCARD_DEN
    for members in index.values():
        if len(members) > C.CLUSTER_MAX_TOKEN_FANOUT:
            continue
        for a in range(len(members)):
            ia = members[a]
            x = sets[ia]
            for b in range(a + 1, len(members)):
                budget -= 1
                if budget < 0:
                    truncated = True
                    break
                ib = members[b]
                y = sets[ib]
                inter = len(x & y)
                union = len(x) + len(y) - inter
                if union and inter * den >= union * num:
                    rx, ry = find(ia), find(ib)
                    if rx != ry:
                        parent[max(rx, ry)] = min(rx, ry)
            if truncated:
                break
        if truncated:
            break
    groups: dict[int, list[int]] = {}
    for i in range(len(used)):
        groups.setdefault(find(i), []).append(i)
    clusters = []
    singletons = 0
    for members in groups.values():
        if len(members) < 2:
            singletons += 1
            continue
        ms = [used[i] for i in members]
        label = min(ms, key=lambda s: (-s.impressions, len(s.query), s.query)).query
        intents: dict[str, int] = {}
        for s in ms:
            k = intent(s.query)
            intents[k] = intents.get(k, 0) + 1
        item = {
            "label": label, "size": len(ms), "impressions": sum(s.impressions for s in ms),
            "clicks": sum(s.clicks for s in ms),
            "queries": [s.query for s in sorted(
                ms, key=lambda s: (-s.impressions, s.query))][:C.CLUSTER_MEMBER_LIMIT],
            "intents": dict(sorted(intents.items())), "evidence": C.EVIDENCE}
        if volumes is not None:
            vs = [volumes.get(norm_query(s.query)) for s in ms]
            item["supplied_volume_total"] = sum(v[0] for v in vs if v) if any(vs) else None
            item["supplied_volume_coverage"] = f"{sum(1 for v in vs if v)}/{len(ms)}"
        clusters.append(item)
    clusters.sort(key=lambda c: (-c["impressions"], -c["size"], c["label"]))
    return {"clusters": clusters, "singletons": singletons, "considered": len(used),
            "skipped_beyond_cap": len(ordered) - len(used), "evidence": C.EVIDENCE,
            "truncated": truncated,
            "thresholds": {"token_jaccard": f"{C.CLUSTER_JACCARD_NUM}/{C.CLUSTER_JACCARD_DEN}",
                           "max_queries": max_queries,
                           "max_token_fanout": C.CLUSTER_MAX_TOKEN_FANOUT,
                           "max_pairs": C.CLUSTER_MAX_PAIRS},
            "method": "content-token Jaccard + union-find; transitive, so a chain of "
                      "similar queries can merge queries that are not themselves similar"}


# --- whole report -------------------------------------------------------------------------------

def analyse(table: Table, *, modes=MODES, previous: Table | None = None,
            min_impressions: int = C.DEFAULT_MIN_IMPRESSIONS, volumes=None,
            max_queries: int = C.CLUSTER_MAX_QUERIES, volume_info: dict | None = None,
            decay_window: int = 90) -> dict:
    notes: list[str] = []
    rep: dict = {"notice": C.NOTICE_NO_VOLUME, "modes": list(modes),
                 "rows": len(table.rows), "columns": table.columns,
                 "lists_reviewed_on": C.LISTS_REVIEWED_ON, "notes": notes,
                 "evidence_tags": {m: C.EVIDENCE_TAGS[m] for m in (*modes, "intent")
                                   if m in C.EVIDENCE_TAGS}}
    if table.bad_rows:
        notes.append(f"{table.bad_rows} row(s) skipped (non-numeric or short rows); first "
                     f"problem: {table.bad_sample or 'short row'}")
    if table.truncated:
        if table.delimiter == "api":
            notes.append(f"the Search Analytics pull stopped at the {source.API_MAX_ROWS:,}-row "
                         "cap; the data is incomplete")
        else:
            notes.append(f"only the first {pack_gsc.MAX_ROWS:,} rows were read")
    if len(table.rows) + table.bad_rows == pack_gsc.EXPORT_ROW_LIMIT:
        notes.append("the export has exactly 1,000 rows, Search Console's web-UI export "
                     "limit; it is probably truncated")
    if volume_info is not None:
        rep["volumes"] = volume_info
    needs_query = any(m in modes for m in ("striking", "cluster", "questions"))
    stats = aggregate_queries(table) if "query" in table.columns else None
    if needs_query and stats is None:
        raise KeywordsError(f"{table.path} has no 'Query' column; {', '.join(modes)} need one")
    rep["queries"] = len(stats) if stats is not None else 0
    if "striking" in modes:
        rep["striking"] = striking(stats, min_impressions=min_impressions, volumes=volumes)
        if rep["striking"] is None:
            notes.append("striking distance skipped: the export has no Position column")
    if "cannibal" in modes:
        rep["cannibalization"] = cannibalization(table, min_impressions=min_impressions)
        if rep["cannibalization"] is None:
            notes.append("cannibalization skipped: the export needs Query and Page columns "
                         "together")
    if "decay" in modes:
        try:
            rep["decay"] = decay(table, previous, window_days=decay_window)
        except GscError as exc:
            rep["decay"] = None
            notes.append(f"decay skipped: {exc}")
        else:
            if rep["decay"] is None:
                notes.append("decay skipped: it needs a second, earlier export "
                             "(--gsc-prev-csv or --property's previous window) or a Date "
                             f"column covering two {decay_window}-day windows "
                             f"({2 * decay_window} days)")
    if "questions" in modes:
        rep["questions"] = questions(stats, min_impressions=min_impressions, volumes=volumes)
    if "cluster" in modes:
        rep["clusters"] = cluster(stats, max_queries=max_queries, volumes=volumes)
        if rep["clusters"]["truncated"]:
            notes.append("clustering truncated: pair budget reached "
                         f"({C.CLUSTER_MAX_PAIRS:,} comparisons); some similar queries may be "
                         "unmerged")
    return rep
