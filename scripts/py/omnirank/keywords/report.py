"""Text, JSON and CSV renderings. Untrusted text (queries, pages) is made terminal-safe in
text output and formula-safe in CSV output."""
from __future__ import annotations

import csv
import io
import json

from ..track.analysis import printable

CSV_DANGEROUS = ("=", "+", "-", "@", "\t", "\r")
NA = "n/a"      # a volume/difficulty the user did not supply (JSON: null)


def safe_cell(value: object) -> str:
    """A CSV cell that a spreadsheet will not evaluate: a leading ``= + - @`` (or tab/CR) gets
    a ``'`` in front."""
    if value is None:
        return ""
    s = str(value)
    return "'" + s if s.startswith(CSV_DANGEROUS) else s


def p(value: object, limit: int = 200) -> str:
    return printable("" if value is None else str(value), limit=limit)


def to_json(rep: dict) -> str:
    return json.dumps(rep, indent=2, ensure_ascii=False)


_CSV = {
    "striking": ("query", "position", "impressions", "clicks", "top_page", "intent",
                 "volume", "difficulty"),
    "questions": ("query", "impressions", "clicks", "position", "top_page", "intent",
                  "volume", "difficulty"),
    "clusters": ("label", "size", "impressions", "clicks", "queries"),
    "cannibalization": ("query", "total_impressions", "total_clicks", "pages"),
    "decay": ("page", "previous_clicks", "current_clicks", "drop_pct"),
}


def to_csv(rep: dict, mode: str) -> str:
    key = {"cluster": "clusters", "cannibal": "cannibalization"}.get(mode, mode)
    cols = [c for c in _CSV[key] if c not in ("volume", "difficulty")
            or "volumes" in rep]
    if key == "clusters":
        rows = rep["clusters"]["clusters"]
    elif key == "decay":
        rows = rep["decay"]["decayed"]
    else:
        rows = rep[key] or []
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(cols)
    for r in rows:
        cells = []
        for c in cols:
            v = r.get(c)
            if c == "queries":
                v = " | ".join(v)
            elif c == "pages":
                v = " | ".join(x["page"] for x in v)
            elif c in ("volume", "difficulty") and v is None:
                v = NA
            cells.append(safe_cell(v))
        w.writerow(cells)
    return buf.getvalue()


def _vol(r: dict) -> str:
    if "volume" not in r:
        return ""
    v, d = r["volume"], r["difficulty"]
    vs = f"{v} (supplied)" if v is not None else NA
    ds = f"{d:g} (supplied)" if d is not None else NA
    return f"  volume {vs}, difficulty {ds}"


def to_text(rep: dict, limit: int = 25) -> str:
    n_q = rep["queries"]
    head = (f"Keyword report: {rep['rows']} row(s), {n_q} distinct "
            f"quer{'y' if n_q == 1 else 'ies'}")
    out = [head, f"  {rep['notice']}"]
    if "volumes" in rep:
        v = rep["volumes"]
        out.append(f"  volumes file: {v['rows']} row(s) read, {v['bad_rows']} skipped")
    if rep.get("striking") is not None and "striking" in rep["modes"]:
        s = rep["striking"]
        out += ["", f"Striking distance (average position 8-20; {rep['evidence_tags']['striking']}): {len(s)}"]
        for r in s[:limit]:
            out.append(f"  {p(r['query'])}  pos {r['position']:g}, {r['impressions']} impr, "
                       f"{r['clicks']} clicks, intent {r['intent']}{_vol(r)}")
            if r["top_page"]:
                out.append(f"      top page {p(r['top_page'])}")
        if len(s) > limit:
            out.append(f"  ... {len(s) - limit} more (raise --limit or use --format json)")
    if rep.get("cannibalization") is not None and "cannibal" in rep["modes"]:
        c = rep["cannibalization"]
        out += ["", f"Cannibalization (one query, 2+ pages) [correlational]: {len(c)}"]
        for r in c[:limit]:
            out.append(f"  {p(r['query'])}  {len(r['pages'])} pages, "
                       f"{r['total_impressions']} impr")
            for pg in r["pages"][:5]:
                out.append(f"      {p(pg['page'])}  {pg['impressions']} impr, "
                           f"{pg['clicks']} clicks")
        out.append("  Several pages ranking for one query is not an error in itself.")
    if rep.get("decay") is not None and "decay" in rep["modes"]:
        d = rep["decay"]
        pct = int(d["thresholds"]["drop_ratio"] * 100)
        out += ["", (f"Decay ({d['mode']}) [correlational]: {len(d['decayed'])} page(s) lost >= {pct}% of "
                     "clicks")]
        for r in d["decayed"][:limit]:
            out.append(f"  {p(r['page'])}  {r['previous_clicks']} -> {r['current_clicks']} "
                       f"clicks (-{r['drop_pct']}%)")
        if d["absent_from_current"]:
            out.append(f"  {len(d['absent_from_current'])} page(s) absent from the current "
                       "data (exports are truncated; this is not evidence of decay)")
        out.append("  The cause is not known (seasonality, ranking, SERP changes).")
    if rep.get("clusters") is not None and "cluster" in rep["modes"]:
        c = rep["clusters"]
        sing = c["singletons"]
        out += ["", (f"Query clusters [experimental]: {len(c['clusters'])} cluster(s) of 2+ "
                     f"queries, {sing} single quer{'y' if sing == 1 else 'ies'} "
                     f"({c['considered']} considered, {c['skipped_beyond_cap']} beyond the "
                     "cap)")]
        for r in c["clusters"][:limit]:
            out.append(f"  {p(r['label'])}  {r['size']} queries, {r['impressions']} impr, "
                       f"{r['clicks']} clicks")
            for q in r["queries"][:8]:
                out.append(f"      {p(q)}")
        out.append(f"  Method: {c['method']}.")
    if rep.get("questions") is not None and "questions" in rep["modes"]:
        q = rep["questions"]
        out += ["", f"Questions in your own queries [experimental]: {len(q)}"]
        for r in q[:limit]:
            out.append(f"  {p(r['query'])}  {r['impressions']} impr, intent "
                       f"{r['intent']}{_vol(r)}")
    for n in rep["notes"]:
        out.append(f"  note: {p(n)}")
    out.append("  Intent labels and clusters are heuristic word-list results, not search-engine "
               "data.")
    return "\n".join(out)
