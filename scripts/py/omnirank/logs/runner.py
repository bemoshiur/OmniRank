"""`omnirank logs FILE...`: which AI crawlers fetched what, from your own access logs.

Exit codes: 0 report produced; 1 report produced but at least one file hit a budget and was
not read to the end (TRUNCATED); 2 usage error (unreadable or out-of-root file, undetectable
format, bad ranges file, bad number). Read-only: nothing is written and nothing is sent.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .. import __version__
from . import analyze, bots, parse
from .ipranges import IpRanges, RangesError
from .paths import PathError, confined
from .privacy import strip_controls as privacy_safe

NO_UA_NOTE = ("{path}: the {fmt} format has no user-agent field, so no crawler can be "
              "identified from it (its requests are counted as other hits)")
UA_CAVEAT = ("Every crawler count is CLAIMED BY USER-AGENT: anyone can send a crawler's "
             "user-agent, so these numbers are unverified unless an --ip-ranges check says "
             "'verified' (reverse DNS verification is not built).")
PRIVACY_NOTE = ("IP addresses are not printed. Query strings are dropped (use --keep-query "
                "to keep them; credential-like values are still redacted), e-mail "
                "addresses and token-like path segments are masked.")


def _taxonomy_block() -> dict:
    checked = bots.taxonomy_checked_on()
    table = bots.taxonomy()
    unverified = sorted(b.token for b in table if not b.verified)
    if not table:
        note = "no crawler tokens loaded"
    elif unverified:
        note = (f"table dated {checked}; {len(table) - len(unverified)} of {len(table)} "
                f"tokens verified on vendor pages, UNVERIFIED: {', '.join(unverified)}")
    else:
        note = f"table dated {checked}; all {len(table)} tokens verified on vendor pages"
    return {"source": "omnirank/data/ai_crawlers.json", "checked_on": checked,
            "unverified": unverified, "note": note}


def _format_sources(formats: set[str | None]) -> dict:
    out = {}
    if formats & {"cloudflare", "json"}:
        out["cloudflare"] = {"source": parse.CLOUDFLARE_FIELDS_SOURCE,
                             "checked_on": parse.FIELDS_CHECKED_ON}
    if formats & {"vercel", "json"}:
        out["vercel"] = {"source": parse.VERCEL_FIELDS_SOURCE,
                         "checked_on": parse.FIELDS_CHECKED_ON}
    return out


def run_logs(args: argparse.Namespace) -> int:
    try:
        if args.top < 0:
            raise ValueError("--top must be 0 or more")
        if args.max_lines < 1 or args.max_bytes < 1:
            raise ValueError("--max-lines and --max-bytes must be 1 or more")
        if not args.max_seconds > 0:
            raise ValueError("--max-seconds must be more than 0")
    except ValueError as exc:
        print(f"omnirank logs: {exc}", file=sys.stderr)
        return 2
    root = Path(args.root)
    budget = parse.Budget(max_bytes=args.max_bytes, max_lines=args.max_lines,
                          max_seconds=args.max_seconds)
    try:
        ranges = None
        if args.ip_ranges:
            ranges = IpRanges()
            for spec in args.ip_ranges:
                ranges.load(spec, root=root)
        paths = [confined(name, root) for name in args.files]
        agg = analyze.Aggregator(ranges=ranges, keep_query=args.keep_query, top=args.top)
        all_stats: list[parse.FileStats] = []
        for name, path in zip(args.files, paths, strict=True):
            stats = parse.FileStats(name)
            for rec in parse.iter_records(path, args.format, budget, stats):
                agg.add(rec)
            all_stats.append(stats)
    except (PathError, RangesError, parse.LogFormatError) as exc:
        print(f"omnirank logs: {privacy_safe(str(exc))}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"omnirank logs: cannot read: {exc.strerror or exc}", file=sys.stderr)
        return 2
    report = agg.report(all_stats)
    notes = [NO_UA_NOTE.format(path=s.path, fmt=s.format) for s in all_stats
             if s.format == "common"]
    notes += [f"{s.path}: more than {parse.MAX_DEDUPE_KEYS} distinct request ids; later "
              "repeats of a request may be counted again" for s in all_stats
              if s.dedupe_capped]
    data = {"tool": f"OmniRank {__version__}", "files": [s.as_dict() for s in all_stats],
            **report, "taxonomy": _taxonomy_block(),
            "format_sources": _format_sources({s.format for s in all_stats}), "notes": notes,
            "caveats": [UA_CAVEAT, PRIVACY_NOTE]}
    truncated = any(s.truncated for s in all_stats)
    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        _print_text(data)
    return 1 if truncated else 0


def _print_text(data: dict) -> None:
    print(f"{data['tool']} — AI crawler log analysis (read-only; nothing is sent)")
    for f in data["files"]:
        bad = sum(f["malformed"].values())
        line = (f"  {privacy_safe(f['path'])}: {f['format']}"
                + (" (gzip)" if f["compressed"] else "")
                + f", {f['lines']} line(s), {f['records']} request(s)")
        if bad:
            line += f", {bad} malformed (" + ", ".join(
                f"{k} {v}" for k, v in f["malformed"].items()) + ")"
        if f["non_request"]:
            line += f", {f['non_request']} non-request line(s)"
        if f["duplicates"]:
            line += f", {f['duplicates']} repeated line(s) of a request already counted"
        print(line)
        if f["truncated"]:
            print(f"    TRUNCATED: {f['truncated']}")
    for name, src in data["format_sources"].items():
        print(f"  {name} field names per {src['source']} (checked {src['checked_on']})")
    for note in data["notes"]:
        print(f"  NOTE: {privacy_safe(note)}")
    t = data["totals"]
    print(f"\n  AI crawler hits: {t['ai_hits']} (claimed by user-agent); other requests: "
          f"{t['other_hits']}")
    print("  By purpose: " + ", ".join(f"{k} {v}" for k, v in data["by_purpose"].items()))
    for b in data["bots"]:
        v = b["ip_verification"]
        w = b["wasted"]
        print(f"\n  {b['token']} ({b['vendor']}, {b['purpose']}): {b['hits']} hit(s) claimed "
              f"by user-agent; IP check: {v['verified']} verified, {v['mismatch']} "
              f"mismatch, {v['unverifiable']} unverifiable, {v['not_checked']} not checked")
        urls = (f">= {b['unique_urls']} unique URL(s) (capped), "
                f"{b['untracked_path_hits']} hit(s) on untracked paths"
                if b["unique_urls_capped"]
                else f"{b['unique_urls']} unique URL(s)")
        print(f"    {urls}; {b['active_days']} active day(s) "
              f"{b['first_day']}..{b['last_day']}, {b['avg_hits_per_active_day']:g} hit(s) "
              "per active day")
        print("    status: " + ", ".join(f"{k} {n}" for k, n in b["status_codes"].items()))
        print(f"    wasted crawl: {w['total']} ({w['share']:.0%}) — redirect "
              f"{w['redirect']}, 4xx {w['client_error']}, 5xx {w['server_error']}, "
              f"parameter URL {w['parameter']}")
        for p in b["top_paths"]:
            print(f"    {p['hits']:>6}  {privacy_safe(p['path'])}")
    tax = data["taxonomy"]
    print(f"\n  Crawler table: {tax['source']} — {tax['note']}.")
    for c in data["caveats"]:
        print(f"  {c}")


def add_parser(sub) -> None:
    p = sub.add_parser("logs", help="AI-crawler activity from your own access logs "
                                    "(nginx/Apache, Cloudflare, Vercel; read-only)")
    p.add_argument("files", nargs="+", metavar="FILE",
                   help="Log file(s) inside --root; gzip is detected automatically")
    p.add_argument("--bots", choices=["ai"], default="ai",
                   help="Which crawlers to report (only 'ai' for now)")
    p.add_argument("--format", choices=list(parse.FORMATS), default="auto",
                   help="Log format (default: detect from the first lines, conservatively)")
    p.add_argument("--root", default=".",
                   help="Files (and --ip-ranges files) must be inside this directory "
                        "(default: .)")
    p.add_argument("--ip-ranges", action="append", metavar="[TOKEN=]FILE",
                   help="Operator-published IP ranges to check user-agent claims against "
                        "(repeatable; see docs/logs.md)")
    p.add_argument("--keep-query", action="store_true",
                   help="Keep query strings in paths (credential-like values are redacted)")
    p.add_argument("--top", type=int, default=10, help="Most-crawled paths per bot")
    p.add_argument("--max-lines", type=int, default=parse.Budget.max_lines)
    p.add_argument("--max-bytes", type=int, default=parse.Budget.max_bytes)
    p.add_argument("--max-seconds", type=float, default=parse.Budget.max_seconds)
    p.add_argument("--json", action="store_true", help="Emit the report as JSON")
