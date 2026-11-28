"""Derived Search Console reports, computed offline from rows already fetched (spec 10.1).

All functions are pure. Each returns ``None`` when the rows lack the dimension it needs,
rather than guessing. Thresholds are parameters with documented defaults, not benchmarks:

* striking distance: average position 8-20 inclusive (the spec's definition), at least
  ``min_impressions`` impressions;
* low CTR: a query's CTR is compared with the MEDIAN CTR of this property's own queries in
  the same position band (1-3, 4-7, 8-10, 11-20, 21+). No industry CTR curve is assumed; a
  band with fewer than ``min_band_size`` queries is reported as not evaluated. This is a
  ``[heuristic]`` to look at titles and snippets, not evidence of a problem;
* cannibalization reuses ``packs.gsc.cannibalization`` (the blog pack's CSV analysis).
"""
from __future__ import annotations

import statistics
from collections.abc import Iterable, Sequence
from urllib.parse import urlsplit

from ..packs import gsc as csv_gsc
from .gsc import GscRow

BANDS = (("1-3", 3.5), ("4-7", 7.5), ("8-10", 10.5), ("11-20", 20.5))


def position_band(position: float) -> str:
    for name, upper in BANDS:
        if position < upper:
            return name
    return "21+"


def _aggregate(rows: Iterable[GscRow], key_dims: Sequence[str]) -> dict[tuple, list[float]]:
    """key -> [clicks, impressions, position*impressions]."""
    agg: dict[tuple, list[float]] = {}
    for row in rows:
        key = tuple(row.dims.get(d) for d in key_dims)
        cell = agg.setdefault(key, [0.0, 0.0, 0.0])
        cell[0] += row.clicks
        cell[1] += row.impressions
        cell[2] += row.position * row.impressions
    return agg


def striking_distance(rows: Sequence[GscRow], dimensions: Sequence[str], *, low: float = 8.0,
                      high: float = 20.0, min_impressions: float = 10) -> list[dict] | None:
    if "page" not in dimensions:
        return None
    key_dims = ["page"] + (["query"] if "query" in dimensions else [])
    out = []
    for key, (clicks, imp, weighted) in _aggregate(rows, key_dims).items():
        if imp <= 0 or imp < min_impressions:
            continue
        pos = weighted / imp
        if low <= pos <= high:
            out.append({"page": key[0], "query": key[1] if len(key) > 1 else None,
                        "clicks": clicks, "impressions": imp, "position": round(pos, 2)})
    out.sort(key=lambda o: (-o["impressions"], o["position"], o["page"], o["query"] or ""))
    return out


def low_ctr(rows: Sequence[GscRow], dimensions: Sequence[str], *, min_impressions: float = 100,
            ratio: float = 0.5, min_band_size: int = 5) -> dict | None:
    if "query" not in dimensions:
        return None
    queries = []
    for (query,), (clicks, imp, weighted) in _aggregate(rows, ["query"]).items():
        if imp < min_impressions or imp <= 0:
            continue
        pos = weighted / imp
        queries.append({"query": query, "clicks": clicks, "impressions": imp,
                        "ctr": clicks / imp, "position": round(pos, 2),
                        "band": position_band(pos)})
    by_band: dict[str, list[dict]] = {}
    for q in queries:
        by_band.setdefault(q["band"], []).append(q)
    bands, not_evaluated, flagged = {}, [], []
    for band, members in by_band.items():
        if len(members) < min_band_size:
            not_evaluated.append(band)
            continue
        median = statistics.median(m["ctr"] for m in members)
        bands[band] = {"queries": len(members), "median_ctr": median}
        for m in members:
            if m["ctr"] < ratio * median:
                flagged.append({**m, "band_median_ctr": median})
    flagged.sort(key=lambda f: (-f["impressions"], f["query"]))
    return {"flagged": flagged, "bands": bands, "not_evaluated_bands": sorted(not_evaluated),
            "rule": (f"CTR below {ratio:g} x the median CTR of this property's queries in the "
                     f"same position band, at least {min_impressions:g} impressions, bands "
                     f"with at least {min_band_size} queries [heuristic]")}


def top_breakdown(rows: Sequence[GscRow], dimensions: Sequence[str], dimension: str,
                  limit: int = 10) -> list[dict] | None:
    if dimension not in dimensions:
        return None
    out = []
    for (value,), (clicks, imp, weighted) in _aggregate(rows, [dimension]).items():
        out.append({dimension: value, "clicks": clicks, "impressions": imp,
                    "ctr": clicks / imp if imp else None,
                    "position": round(weighted / imp, 2) if imp else None})
    out.sort(key=lambda o: (-o["clicks"], -o["impressions"], str(o[dimension])))
    return out[:limit]


def template_of(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        return "(unparseable)"
    if not parts.scheme or not parts.netloc:
        return "(unparseable)"
    segs = [s for s in parts.path.split("/") if s]
    if not segs:
        return "/"
    if len(segs) == 1:
        return "/*"
    return f"/{segs[0]}/*"


def coverage_by_template(inspections: Iterable[dict]) -> dict:
    out: dict[str, dict] = {}
    for item in inspections:
        if not isinstance(item, dict) or not isinstance(item.get("url"), str):
            continue
        cell = out.setdefault(template_of(item["url"]),
                              {"urls": 0, "verdict": {}, "coverageState": {}})
        cell["urls"] += 1
        for key in ("verdict", "coverageState"):
            value = item.get(key)
            value = value if isinstance(value, str) and value else "(missing)"
            cell[key][value] = cell[key].get(value, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: (-kv[1]["urls"], kv[0])))


def cannibalization(rows: Sequence[GscRow], dimensions: Sequence[str]) -> list[dict] | None:
    if "query" not in dimensions or "page" not in dimensions:
        return None
    table = csv_gsc.Table(path="Search Console API rows",
                          columns={"query": "query", "page": "page", "clicks": "clicks",
                                   "impressions": "impressions", "position": "position"})
    for row in rows:
        if not (row.clicks.is_integer() and row.impressions.is_integer()):
            table.bad_rows += 1           # the CSV analysis needs whole counts; never rounded
            continue
        table.rows.append(csv_gsc.Row(row.dims["query"], csv_gsc.norm_page(row.dims["page"]),
                                      int(row.clicks), int(row.impressions), row.position,
                                      row.dims.get("date")))
    return csv_gsc.cannibalization(table)


def build_report(rows: Sequence[GscRow], dimensions: Sequence[str],
                 inspections: Sequence[dict] | None = None) -> dict:
    report = {
        "striking_distance": striking_distance(rows, dimensions),
        "low_ctr": low_ctr(rows, dimensions),
        "cannibalization": cannibalization(rows, dimensions),
        "top_countries": top_breakdown(rows, dimensions, "country"),
        "top_devices": top_breakdown(rows, dimensions, "device"),
        "coverage_by_template": coverage_by_template(inspections) if inspections else None,
    }
    needs = {"striking_distance": "the 'page' dimension", "low_ctr": "the 'query' dimension",
             "cannibalization": "the 'query' and 'page' dimensions together",
             "top_countries": "the 'country' dimension", "top_devices": "the 'device' dimension",
             "coverage_by_template": "URL Inspection results (--inspections)"}
    report["not_run"] = [f"{name}: needs {need}" for name, need in needs.items()
                         if report[name] is None]
    return report
