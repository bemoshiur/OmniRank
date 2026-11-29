"""Fill the cost-comparison page from MEASURED `omnirank track ai` run records.

    python scripts/state-of-geo/cost_comparison.py                      # no data: "not measured yet"
    python scripts/state-of-geo/cost_comparison.py --runs RUN_DIR       # fill from saved results
    python scripts/state-of-geo/cost_comparison.py --check              # exit 1 if the page differs

RUN_DIR is a run folder written by ``omnirank track ai`` (``.omnirank/ai-runs/<run id>/``):
one JSON result per call. Only a call that succeeded AND was priced from the token usage the
API reported (``cost_basis: "usage"``) counts as measured. A call priced from an estimate, or
one that failed, is counted separately and never added to the measured cost. The page shows
what a run cost; it never states a saving and never copies another product's price: with no
records every cell reads "not measured yet" (spec section 13.7 forbids invented savings).

Only the region between the ``cost-table`` markers of the page is rewritten. No network.
"""
from __future__ import annotations

import argparse
import html
import json
import math
import re
import sys
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "py"))

from omnirank.track import constants as C

DEFAULT_PAGE = ROOT / "docs" / "site" / "cost-comparison.html"
RESULT_SCHEMA = "omnirank.track.ai-result"
START, END = "<!-- cost-table:start -->", "<!-- cost-table:end -->"
REGION = re.compile(re.escape(START) + r"(.*?)" + re.escape(END), re.DOTALL)
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,79}")
_PROMPT = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
MAX_RECORD_BYTES = 20_000_000
SIX = Decimal("0.000001")
NOT_MEASURED = "not measured yet"


class UsageError(Exception):
    pass


def _count(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 10**12


def _valid(rec) -> bool:
    if not (isinstance(rec, dict) and rec.get("schema") == RESULT_SCHEMA
            and rec.get("engine") in C.ENGINES and isinstance(rec.get("model"), str)
            and _MODEL.fullmatch(rec["model"]) and isinstance(rec.get("prompt_id"), str)
            and _PROMPT.fullmatch(rec["prompt_id"]) and _count(rec.get("run"))
            and rec.get("status") in ("ok", "error")
            and rec.get("cost_basis") in ("usage", "estimate")):
        return False
    usd = rec.get("cost_usd")
    if isinstance(usd, bool) or not isinstance(usd, int | float) \
            or not math.isfinite(usd) or not 0 <= usd <= 10_000:
        return False
    if rec["cost_basis"] == "usage":
        u = rec.get("usage")
        if not (isinstance(u, dict) and _count(u.get("input_tokens"))
                and _count(u.get("output_tokens")) and _count(u.get("searches", 0))):
            return False
    return True


def load_records(run_dir: Path) -> tuple[list[dict], int]:
    """(valid records, number of unreadable or invalid files). Symlinks are not followed."""
    if not run_dir.is_dir():
        raise UsageError(f"{run_dir} is not a directory")
    records, invalid, seen = [], 0, set()
    for p in sorted(run_dir.glob("*.json")):
        if p.name == "manifest.json":
            continue
        try:
            if p.is_symlink() or p.stat().st_size > MAX_RECORD_BYTES:
                raise ValueError("refused")
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError, MemoryError):
            invalid += 1
            continue
        if not _valid(rec):
            invalid += 1
            continue
        key = (rec["engine"], rec["model"], rec["prompt_id"], rec["run"])
        if key in seen:
            invalid += 1
            continue
        seen.add(key)
        records.append(rec)
    return records, invalid


def _usd(value: Decimal) -> str:
    return str(value.quantize(SIX, rounding=ROUND_HALF_UP))


def summarize(records: list[dict], invalid: int = 0) -> dict:
    groups: dict[tuple[str, str], dict] = {}
    for r in records:
        g = groups.setdefault((r["engine"], r["model"]), {
            "engine": r["engine"], "model": r["model"], "measured_calls": 0,
            "input_tokens": 0, "output_tokens": 0, "searches": 0,
            "usd": Decimal(0), "unmeasured_calls": 0})
        if r["status"] == "ok" and r["cost_basis"] == "usage":
            u = r["usage"]
            g["measured_calls"] += 1
            g["input_tokens"] += u["input_tokens"]
            g["output_tokens"] += u["output_tokens"]
            g["searches"] += u.get("searches", 0)
            g["usd"] += Decimal(str(r["cost_usd"]))
        else:
            g["unmeasured_calls"] += 1
    rows, total = [], Decimal(0)
    for key in sorted(groups):
        g = groups[key]
        total += g["usd"]
        n = g["measured_calls"]
        rows.append({
            "engine": g["engine"], "model": g["model"], "measured_calls": n,
            "input_tokens": g["input_tokens"], "output_tokens": g["output_tokens"],
            "searches": g["searches"], "measured_usd": _usd(g["usd"]),
            "mean_usd_per_call": _usd(g["usd"] / n) if n else None,
            "unmeasured_calls": g["unmeasured_calls"]})
    return {
        "rows": rows, "total_measured_usd": _usd(total),
        "measured_calls": sum(r["measured_calls"] for r in rows),
        "unmeasured_calls": sum(r["unmeasured_calls"] for r in rows),
        "prompts": len({r["prompt_id"] for r in records}),
        "invalid_records": invalid}


def _e(v) -> str:
    return html.escape(str(v))


def render_table(summary: dict) -> str:
    pointer = ('Subscription prices of other products are not compared here; see the '
               '<a href="comparison.html">comparison page</a> for their pricing links and dates.')
    if summary["measured_calls"] == 0:
        rows = "\n".join(
            f'<tr><th scope="row">{label}</th><td>{NOT_MEASURED}</td></tr>' for label in (
                "Prompts in the fixed set", "Total API cost of the run (US dollars)",
                "Mean cost per call (US dollars)", "Input and output tokens"))
        return (
            "<h2>Measured cost of one tracker run</h2>\n"
            '<table>\n<caption>OmniRank with your own API keys</caption>\n'
            '<thead><tr><th scope="col">Measure</th><th scope="col">Value</th></tr></thead>\n'
            f"<tbody>\n{rows}\n</tbody></table>\n"
            f"<p>No tracker run has been recorded and published, so there is nothing to "
            f"report. {pointer}</p>")
    body = []
    for r in summary["rows"]:
        mean = r["mean_usd_per_call"] if r["mean_usd_per_call"] is not None else "n/a"
        body.append(
            f'<tr><th scope="row">{_e(r["engine"])}</th><td>{_e(r["model"])}</td>'
            f'<td>{r["measured_calls"]}</td><td>{r["input_tokens"]}</td>'
            f'<td>{r["output_tokens"]}</td><td>{r["searches"]}</td>'
            f'<td>{r["measured_usd"]}</td><td>{mean}</td><td>{r["unmeasured_calls"]}</td></tr>')
    heads = ("Engine", "Model", "Measured calls", "Input tokens", "Output tokens", "Searches",
             "Measured cost (US dollars)", "Mean per call (US dollars)",
             "Calls not counted")
    head = "".join(f'<th scope="col">{h}</th>' for h in heads)
    return (
        "<h2>Measured cost of one tracker run</h2>\n"
        "<table>\n<caption>OmniRank with your own API keys, measured from saved run "
        "records</caption>\n"
        f"<thead><tr>{head}</tr></thead>\n<tbody>\n" + "\n".join(body) + "\n</tbody></table>\n"
        f"<p>{summary['prompts']} distinct prompts; {summary['measured_calls']} measured "
        f"calls costing {summary['total_measured_usd']} US dollars in total. "
        f"{summary['unmeasured_calls']} calls are not counted because they failed or were "
        f"priced from an estimate rather than reported token usage, and "
        f"{summary['invalid_records']} files were ignored as invalid. {pointer}</p>")


def region(page: str) -> str:
    m = REGION.search(page)
    if not m:
        raise UsageError("the page has no cost-table markers")
    return m.group(1).strip("\n")


def apply(page: str, fragment: str) -> str:
    if not REGION.search(page):
        raise UsageError("the page has no cost-table markers")
    return REGION.sub(lambda _m: f"{START}\n{fragment}\n{END}", page, count=1)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--page", type=Path, default=DEFAULT_PAGE)
    ap.add_argument("--runs", type=Path, help="run folder written by `omnirank track ai`")
    ap.add_argument("--check", action="store_true", help="write nothing; exit 1 if stale")
    args = ap.parse_args(argv)
    try:
        records, invalid = load_records(args.runs) if args.runs else ([], 0)
        fragment = render_table(summarize(records, invalid))
        if not args.page.is_file():
            raise UsageError(f"{args.page} is not a file")
        page = args.page.read_text(encoding="utf-8")
        new = apply(page, fragment)
        if args.check:
            if new != page:
                print(f"out of date: {args.page}", file=sys.stderr)
                return 1
            return 0
        if new != page:
            args.page.write_text(new, encoding="utf-8", newline="\n")
    except UsageError as exc:
        print(f"cost_comparison: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
