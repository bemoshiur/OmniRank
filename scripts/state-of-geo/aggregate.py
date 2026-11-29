"""Aggregate a directory of `omnirank sweep` JSON reports into the State-of-GEO dataset.

    python scripts/state-of-geo/aggregate.py --in COLLECTED_DIR --out PUBLISH_DIR

COLLECTED_DIR holds the sweep reports and a ``manifest.json`` naming each one::

    {"schema": "omnirank.state-of-geo.manifest", "version": 1,
     "collected": "YYYY-MM-DD", "frame": "who could opt in and how they were reached",
     "entries": [{"file": "a.json", "optIn": true, "category": "blog",
                  "publishHost": false}]}

Only entries with ``optIn: true`` count. A hostname is published only when the entry also
has ``publishHost: true``; every other row carries a sequential id. Reports that are not
sweep reports, entries with no opt-in and a second report for an already seen host are
excluded and counted, never silently dropped. The output is deterministic (no clock, sorted
rows, exact arithmetic), so the same input always gives the same bytes.

Writes dataset.csv, dataset.json, summary.json and summary.md. It reads files only inside
the input directory (names with a path separator or ``..`` and symlinks are refused) and
uses no network. There is no real data in this repository: see docs/state-of-geo/.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from pathlib import Path
from urllib.parse import urlsplit

MANIFEST_SCHEMA = "omnirank.state-of-geo.manifest"
LAYERS = ("overall", "seo", "aeo", "geo", "perf", "security")
TARGET_SITES = 500
MAX_REPORT_BYTES = 20_000_000
_FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,150}\.json")
_FINDING_ID = re.compile(r"[a-z][a-z0-9.\-]{0,100}")
_CATEGORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,40}")
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOST = re.compile(rf"{_LABEL}(?:\.{_LABEL}){{0,126}}")   # IDN hosts arrive as xn-- punycode
_UNREADABLE = (OSError, ValueError, RecursionError, MemoryError)
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
_VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+-]{0,30}")


class UsageError(Exception):
    pass


# --- output safety -----------------------------------------------------------------------------

def csv_cell(value):
    """Neutralise spreadsheet formula injection: a text cell that starts with = + - @ tab or
    carriage return gets a leading apostrophe. Numbers are returned unchanged."""
    if isinstance(value, str) and value.startswith(_FORMULA_START):
        return "'" + value
    return value


def md_cell(value) -> str:
    """Text safe inside a markdown table cell: one line, no pipe, no raw HTML."""
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value))
    text = text.replace("\\", "\\\\").replace("|", "\\|")
    return text.replace("<", "&lt;").replace(">", "&gt;").strip()


# --- exact statistics --------------------------------------------------------------------------

def fmt1(value) -> float:
    """One decimal place, half up (not banker's rounding), via exact decimal arithmetic."""
    if isinstance(value, Fraction):
        value = Decimal(value.numerator) / Decimal(value.denominator)
    return float(Decimal(str(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def percentile(values: list[int], p: int) -> float:
    """Linear interpolation between closest ranks (the "type 7" definition): the value at
    position (n - 1) * p / 100 of the sorted data, in exact fractions."""
    data = sorted(values)
    pos = Fraction(len(data) - 1) * p / 100
    lo = int(pos)
    hi = min(lo + 1, len(data) - 1)
    return float(data[lo] + (pos - lo) * (data[hi] - data[lo]))


def describe(values: list[int]) -> dict:
    data = sorted(values)
    return {
        "n": len(data),
        "mean": fmt1(Fraction(sum(data), len(data))),
        "median": fmt1(percentile(data, 50)),
        "min": fmt1(data[0]),
        "max": fmt1(data[-1]),
        "p25": fmt1(percentile(data, 25)),
        "p75": fmt1(percentile(data, 75)),
    }


# --- reading -----------------------------------------------------------------------------------

def _read_json(path: Path):
    if path.is_symlink():
        raise UsageError(f"{path.name} is a symlink; refusing to read it")
    if path.stat().st_size > MAX_REPORT_BYTES:
        raise ValueError("too large")
    return json.loads(path.read_text(encoding="utf-8"))


def _int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 100


def parse_report(data) -> dict | None:
    """The fields the dataset uses, or None if this is not a usable sweep report."""
    try:
        score = data["score"]
        site = data["site"]
        version = data["tool"]["version"]
        findings = data["findings"]
        urls = data["stats"]["urlsChecked"]
        if not (isinstance(site, str) and isinstance(version, str)
                and _VERSION.fullmatch(version) and isinstance(findings, list)
                and isinstance(urls, int) and not isinstance(urls, bool) and urls >= 0
                and isinstance(score, dict) and _int(score.get("overall"))):
            return None
        host = urlsplit(site).hostname
        if not host or len(host) > 253 or not _HOST.fullmatch(host):
            return None
        scores = {k: score[k] for k in LAYERS if k in score}
        if not all(_int(v) for v in scores.values()):
            return None
        counts: dict[str, int] = {}
        sev = {"error": 0, "warning": 0, "info": 0}
        for f in findings:
            fid, sv = f["id"], f["severity"]
            if not (isinstance(fid, str) and _FINDING_ID.fullmatch(fid) and sv in sev):
                return None
            counts[fid] = counts.get(fid, 0) + 1
            sev[sv] += 1
        return {"host": host.lower(), "version": version, "urls": urls, "scores": scores,
                "findings": counts, "severity": sev}
    except (KeyError, TypeError, AttributeError, ValueError, RecursionError):
        return None


def load_manifest(src: Path) -> dict:
    path = src / "manifest.json"
    try:
        m = _read_json(path)
    except _UNREADABLE as exc:
        raise UsageError(f"cannot read {path}: {type(exc).__name__}") from None
    if not (isinstance(m, dict) and m.get("schema") == MANIFEST_SCHEMA and m.get("version") == 1
            and isinstance(m.get("collected"), str)
            and re.fullmatch(r"\d{4}-\d{2}-\d{2}", m["collected"])
            and isinstance(m.get("entries"), list)):
        raise UsageError(f'{path} is not a version 1 "{MANIFEST_SCHEMA}" manifest with a '
                         "YYYY-MM-DD collected date and an entries list")
    for e in m["entries"]:
        if not (isinstance(e, dict) and isinstance(e.get("file"), str)
                and _FILE.fullmatch(e["file"]) and isinstance(e.get("optIn"), bool)):
            raise UsageError(f"manifest entry {str(e)[:80]!r}: file must be a plain *.json "
                             "name inside the input directory and optIn must be true/false")
        if e["file"] == "manifest.json":
            raise UsageError("manifest.json cannot list itself")
        cat = e.get("category", "uncategorised")
        if not (isinstance(cat, str) and _CATEGORY.fullmatch(cat)):
            raise UsageError(f"manifest entry {e['file']}: invalid category")
        if "publishHost" in e and not isinstance(e["publishHost"], bool):
            raise UsageError(f"manifest entry {e['file']}: publishHost must be true/false")
        if not (src / e["file"]).exists() and not (src / e["file"]).is_symlink():
            raise UsageError(f"manifest lists {e['file']} but it is not in the input directory")
    return m


def collect(src: Path) -> tuple[list[dict], dict, dict]:
    manifest = load_manifest(src)
    excluded = {"no-opt-in": 0, "invalid-report": 0, "duplicate-host": 0}
    included: list[dict] = []
    seen: set[str] = set()
    for entry in sorted(manifest["entries"], key=lambda e: e["file"]):
        if not entry["optIn"]:
            excluded["no-opt-in"] += 1
            continue
        try:
            parsed = parse_report(_read_json(src / entry["file"]))
        except UsageError:
            raise
        except _UNREADABLE:
            parsed = None
        if parsed is None:
            excluded["invalid-report"] += 1
            continue
        if parsed["host"] in seen:
            excluded["duplicate-host"] += 1
            continue
        seen.add(parsed["host"])
        parsed["category"] = entry.get("category", "uncategorised")
        parsed["publish_host"] = entry.get("publishHost") is True
        included.append(parsed)
    for i, row in enumerate(included, 1):
        row["site_id"] = f"site-{i:04d}"
    return included, excluded, manifest


# --- outputs -----------------------------------------------------------------------------------

def clean_text(value, limit: int = 300) -> str:
    """Free manifest text reduced to one printable line of at most ``limit`` characters."""
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", value if isinstance(value, str) else "")
    return re.sub(r" {2,}", " ", text).strip()[:limit]


def summarize(rows: list[dict], excluded: dict, manifest: dict) -> dict:
    n = len(rows)
    scores = {}
    for layer in LAYERS:
        vals = [r["scores"][layer] for r in rows if layer in r["scores"]]
        if vals:
            scores[layer] = describe(vals)
    ids = sorted({fid for r in rows for fid in r["findings"]})
    findings = []
    for fid in ids:
        with_it = [r for r in rows if fid in r["findings"]]
        findings.append({
            "id": fid, "sites": len(with_it),
            "share_percent": fmt1(Fraction(100 * len(with_it), n)),
            "findings": sum(r["findings"][fid] for r in with_it)})
    findings.sort(key=lambda f: (-f["sites"], f["id"]))
    versions = sorted({r["version"] for r in rows})
    categories: dict[str, int] = {}
    for r in rows:
        categories[r["category"]] = categories.get(r["category"], 0) + 1
    return {
        "schema": "omnirank.state-of-geo.summary", "version": 1,
        "collected": manifest["collected"], "frame": clean_text(manifest.get("frame", "")),
        "licence": "CC BY 4.0",
        "pilot": n < TARGET_SITES, "target_sites": TARGET_SITES,
        "sites": {"listed": len(manifest["entries"]), "included": n,
                  "excluded": dict(sorted(excluded.items()))},
        "categories": dict(sorted(categories.items())),
        "tool_versions": versions, "mixed_tool_versions": len(versions) > 1,
        "scores": scores, "findings": findings,
    }


def dataset_rows(rows: list[dict]) -> tuple[list[str], list[dict]]:
    ids = sorted({fid for r in rows for fid in r["findings"]})
    cols = (["site_id", "host", "category", "tool_version", "urls_checked", *LAYERS,
             "errors", "warnings", "infos"] + [f"f.{i}" for i in ids])
    out = []
    for r in rows:
        row = {"site_id": r["site_id"], "host": r["host"] if r["publish_host"] else "",
               "category": r["category"], "tool_version": r["version"],
               "urls_checked": r["urls"], "errors": r["severity"]["error"],
               "warnings": r["severity"]["warning"], "infos": r["severity"]["info"]}
        for layer in LAYERS:
            row[layer] = r["scores"].get(layer, "")
        for i in ids:
            row[f"f.{i}"] = r["findings"].get(i, 0)
        out.append(row)
    return cols, out


def render_csv(cols: list[str], rows: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
    w.writerow({c: csv_cell(c) for c in cols})
    for row in rows:
        w.writerow({c: csv_cell(v) for c, v in row.items()})
    return buf.getvalue()


def render_markdown(s: dict) -> str:
    n = s["sites"]["included"]
    lines = ["# State of GEO: summary tables", ""]
    if s["pilot"]:
        pilot = (f"> **Pilot, not a benchmark.** {n} sites are included; the published "
                 f"target is {s['target_sites']} or more. Read nothing here as a statement "
                 "about the web.")
        lines += [pilot, ""]
    bias = ("**Selection bias.** Only sites whose owners opted in are included, and owners "
            "who opt in are likely to care about readiness. These numbers describe the "
            "participants, not the web. Scores are readiness signals from one tool, not "
            "rankings, and no site is promised a rank or an AI citation.")
    excluded = ", ".join(f"{k} {v}" for k, v in s["sites"]["excluded"].items())
    lines += [
        f"Collected: {s['collected']}. Licence: {s['licence']}.", "",
        f"Sampling frame: {md_cell(s['frame']) or 'not stated'}.", "",
        bias, "",
        f"Sites listed: {s['sites']['listed']}; included: {n}. Excluded: {excluded}.", ""]
    if s["mixed_tool_versions"]:
        warn = ("**Warning:** reports come from several OmniRank versions "
                f"({md_cell(', '.join(s['tool_versions']))}); scores from different versions are "
                "not comparable.")
        lines += [warn, ""]
    else:
        lines += [f"OmniRank version: {md_cell(', '.join(s['tool_versions'])) or 'none'}.", ""]
    if n == 0:
        return "\n".join(lines) + "\nNo sites included.\n"
    lines += ["## Scores (0 to 100)", "",
              "| Layer | n | Mean | Median | Min | P25 | P75 | Max |",
              "|---|---|---|---|---|---|---|---|"]
    for layer, d in s["scores"].items():
        lines.append(f"| {md_cell(layer)} | {d['n']} | {d['mean']} | {d['median']} | {d['min']} | "
                     f"{d['p25']} | {d['p75']} | {d['max']} |")
    method = ("Quartiles use linear interpolation between closest ranks; means and "
              "percentages are rounded half up to one decimal.")
    lines += ["", method, "",
              "## Share of sites with each finding", "",
              "| Finding | Sites | Share of sites (%) | Findings in total |", "|---|---|---|---|"]
    for f in s["findings"]:
        lines.append(f"| {md_cell(f['id'])} | {f['sites']} | {f['share_percent']} | {f['findings']} |")
    return "\n".join(lines) + "\n"


def write_outputs(out: Path, rows: list[dict], summary: dict) -> None:
    out.mkdir(parents=True, exist_ok=True)
    cols, data = dataset_rows(rows)
    files = {
        "dataset.csv": render_csv(cols, data),
        "dataset.json": json.dumps({"schema": "omnirank.state-of-geo.dataset", "version": 1,
                                    "licence": "CC BY 4.0", "columns": cols, "rows": data},
                                   indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        "summary.json": json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        "summary.md": render_markdown(summary),
    }
    for name, text in files.items():
        (out / name).write_text(text, encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--in", dest="src", type=Path, required=True,
                    help="directory with manifest.json and the sweep reports")
    ap.add_argument("--out", type=Path, required=True, help="directory to write the dataset to")
    args = ap.parse_args(argv)
    try:
        if not args.src.is_dir():
            raise UsageError(f"{args.src} is not a directory")
        rows, excluded, manifest = collect(args.src)
        write_outputs(args.out, rows, summarize(rows, excluded, manifest))
    except UsageError as exc:
        print(f"aggregate: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
