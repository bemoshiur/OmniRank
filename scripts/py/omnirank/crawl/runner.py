"""`omnirank crawl <url>`: argument parsing, output files and the terminal summary.

Exit codes: 0 crawl finished (issues found or not); 1 the start page could not be crawled
(blocked by robots.txt, no response, or 4xx/5xx); 2 usage, policy or output-path errors
(nothing is fetched in that case).
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import time
from pathlib import Path

from ..mcp_server import EgressPolicy, GuardedTransport
from .analyze import build_report
from .crawler import CrawlConfig, CrawlError, crawl
from .custom import ExtractError, parse_extractor
from .export import to_csv_issues, to_csv_pages, to_sarif_report
from .render import RenderUnavailable, playwright_renderer
from .text import clean

DEFAULT_OUT = ".omnirank/crawl"


class OutputError(Exception):
    pass


def _make_policy(allow_private: bool) -> EgressPolicy:
    # The transport's own body cap is set to the largest --max-page-bytes so the crawl's
    # per-page cap (which records "truncated" instead of an error) is the one that applies.
    return EgressPolicy(allow_private=allow_private, max_response_bytes=50_000_001)


def _make_transport(policy: EgressPolicy):
    # The MCP server's transport: request-time URL check, connect-time address check
    # (DNS rebinding), body byte cap and per-request deadline.
    return GuardedTransport(policy)


_sleep = time.sleep


def _bounded_int(low: int, high: int):
    def parse(text: str) -> int:
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f"must be between {low} and {high}")
        return value
    return parse


def _bounded_float(low: float, high: float):
    def parse(text: str) -> float:
        try:
            value = float(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{text!r} is not a number") from None
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f"must be between {low:g} and {high:g}")
        return value
    return parse


def add_parser(sub) -> None:
    p = sub.add_parser(
        "crawl", help="Crawl a site politely (robots.txt, rate limit, same-site) and report "
                      "redirects, broken links, orphans, duplicates, hreflang and more")
    p.add_argument("url", help="Start URL, e.g. https://example.com/")
    p.add_argument("--max", type=_bounded_int(1, 100_000), default=500, metavar="N",
                   help="Maximum URLs to fetch (default 500)")
    p.add_argument("--depth", type=_bounded_int(0, 100), default=10, metavar="N",
                   help="Maximum link depth from the start URL (default 10)")
    p.add_argument("--render", action="store_true",
                   help="Render pages with JavaScript (needs the optional Playwright package)")
    p.add_argument("--extract", action="append", default=[], metavar="NAME=KIND:EXPR",
                   help="Custom extraction: name=css:SELECTOR, name=xpath:EXPR or "
                        "name=regex:PATTERN (repeatable)")
    p.add_argument("--out", default=DEFAULT_OUT, metavar="DIR",
                   help=f"Output directory inside the current directory (default {DEFAULT_OUT})")
    p.add_argument("--format", choices=("json", "csv", "sarif"), default="json",
                   help="json: crawl.json; csv: pages.csv + issues.csv; sarif: crawl.sarif")
    p.add_argument("--delay", type=_bounded_float(0, 60), default=1.0, metavar="SECONDS",
                   help="Minimum seconds between requests (default 1.0; a larger robots.txt "
                        "Crawl-delay wins, up to 30)")
    p.add_argument("--concurrency", type=_bounded_int(1, 8), default=2, metavar="N",
                   help="Parallel requests (default 2, max 8)")
    p.add_argument("--max-redirects", type=_bounded_int(0, 20), default=5, metavar="N",
                   help="Redirect hops followed per URL (default 5)")
    p.add_argument("--max-page-bytes", type=_bounded_int(100, 50_000_000), default=5_000_000,
                   metavar="BYTES", help="Per-response byte cap (default 5,000,000)")
    p.add_argument("--max-total-bytes", type=_bounded_int(100, 10_000_000_000),
                   default=500_000_000, metavar="BYTES",
                   help="Total download budget (default 500,000,000)")
    p.add_argument("--max-seconds", type=_bounded_float(1, 86_400), default=1800,
                   metavar="SECONDS", help="Total time budget (default 1800)")
    p.add_argument("--timeout", type=_bounded_float(1, 300), default=15, metavar="SECONDS",
                   help="Per-request timeout (default 15)")
    p.add_argument("--check-external", action="store_true",
                   help="Also request linked external URLs (robots.txt obeyed, at most "
                        "--external-per-host per host, 200 in total)")
    p.add_argument("--external-per-host", type=_bounded_int(1, 100), default=5, metavar="N",
                   help="External URLs checked per host (default 5)")
    p.add_argument("--regex-budget", type=_bounded_float(0.1, 60), default=2.0,
                   metavar="SECONDS", help="Time limit for each regex extraction on one page "
                                           "(default 2)")
    p.add_argument("--allow-private-network", action="store_true",
                   help="Allow loopback/private/link-local addresses (local development only)")


# --- output files ------------------------------------------------------------------------

def _out_dir(raw: str, *, create: bool) -> Path:
    """``raw`` resolved inside the current directory; no ``..`` escape, no symlinked
    component. Created (mode 0700) if missing and ``create``."""
    root = Path.cwd().resolve()
    target = (root / raw) if not Path(raw).is_absolute() else Path(raw)
    if not os.path.normpath(target).startswith(str(root) + os.sep) and \
            os.path.normpath(target) != str(root):
        raise OutputError(f"--out {raw!r} must be inside the current directory")
    rel = Path(os.path.normpath(target)).relative_to(root)
    current = root
    for part in rel.parts:
        current = current / part
        if current.is_symlink():
            raise OutputError(f"--out: {current} is a symlink; refusing to write through it")
        if current.exists() and not current.is_dir():
            raise OutputError(f"--out: {current} exists and is not a directory")
    if not create:
        return root.joinpath(*rel.parts)
    current = root
    for part in rel.parts:
        current = current / part
        if not current.exists():
            current.mkdir(mode=0o700)
        if current.is_symlink() or not current.is_dir():
            raise OutputError(f"--out: {current} is a symlink or not a directory")
    if not current.resolve().is_relative_to(root):
        raise OutputError(f"--out {raw!r} resolves outside the current directory")
    return current


def _write(directory: Path, name: str, text: str) -> Path:
    target = directory / name
    if target.is_symlink():
        raise OutputError(f"{target} is a symlink; refusing to write through it")
    tmp = directory / f".tmp-{secrets.token_hex(8)}"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return target


def _write_outputs(directory: Path, report: dict, fmt: str) -> list[Path]:
    if fmt == "csv":
        return [_write(directory, "pages.csv", to_csv_pages(report)),
                _write(directory, "issues.csv", to_csv_issues(report))]
    if fmt == "sarif":
        return [_write(directory, "crawl.sarif",
                       json.dumps(to_sarif_report(report), indent=2, ensure_ascii=False)
                       + "\n")]
    return [_write(directory, "crawl.json",
                   json.dumps(report, indent=1, ensure_ascii=False) + "\n")]


# --- summary -------------------------------------------------------------------------------

def summary_lines(report: dict) -> list[str]:
    s = report["summary"]
    statuses = " ".join(f"{k}x{v}" for k, v in s["status_counts"].items()) or "none"
    budget = report["budget"]["exhausted"]
    return [
        (f"omnirank crawl: {clean(report['start_url'], 300)} (public read-only scan; "
        "robots.txt obeyed for user-agent OmniRank)"),
        f"  pages fetched: {s['pages_fetched']}   statuses: {statuses}",
        "  budget: " + (f"STOPPED early ({budget}); counts cover only what was fetched"
                        if budget else "complete"),
        (f"  redirects: {s['redirects']} (chains {s['redirect_chains']}, loops "
        f"{s['redirect_loops']})   broken links: {s['broken_links']}   blocked by robots: "
        f"{s['blocked_by_robots']}"),
        (f"  sitemap URLs: {s['sitemap_urls']} (orphans {s['orphans']}, not linked "
        f"{s['sitemap_not_linked']}, not indexable {s['sitemap_url_not_ok']})   crawled but "
        f"not in sitemap: {s['crawled_not_in_sitemap']}"),
        (f"  duplicates: exact groups {s['exact_duplicate_groups']}, near pairs "
        f"{s['near_duplicate_pairs']}, titles {s['duplicate_title_groups']}, descriptions "
        f"{s['duplicate_description_groups']}"),
        (f"  hreflang: invalid {s['hreflang_invalid']}, non-reciprocal "
        f"{s['hreflang_non_reciprocal']}, bad target {s['hreflang_bad_target']}   "
        f"soft 404 (heuristic): {s['soft_404']}"),
        (f"  images: missing alt {s['images_missing_alt']}, missing width/height "
        f"{s['images_missing_dimensions']}   max depth {s['max_depth']}, unreachable "
        f"{s['unreachable']}"),
    ]


def run_crawl(args: argparse.Namespace) -> int:
    def fail(message: str, code: int = 2) -> int:
        print(f"omnirank: {clean(message, 600)}", file=sys.stderr)
        return code

    try:
        _out_dir(args.out, create=False)       # refuse a bad path before any request
        extractors = [parse_extractor(spec) for spec in args.extract]
        cfg = CrawlConfig(start_url=args.url, max_urls=args.max, max_depth=args.depth,
                          delay=args.delay, concurrency=args.concurrency,
                          max_redirects=args.max_redirects,
                          max_page_bytes=args.max_page_bytes,
                          max_total_bytes=args.max_total_bytes,
                          max_seconds=args.max_seconds, timeout=args.timeout,
                          check_external=args.check_external,
                          external_per_host=args.external_per_host)
    except (OutputError, ExtractError, ValueError, OSError) as exc:
        return fail(str(exc))

    policy = _make_policy(args.allow_private_network)
    renderer = None
    if args.render:
        try:
            renderer = playwright_renderer(policy, timeout=args.timeout)
        except RenderUnavailable as exc:
            return fail(str(exc))
    try:
        result = crawl(cfg, transport=_make_transport(policy), policy=policy,
                       renderer=renderer, extractors=extractors, sleep=_sleep,
                       regex_budget=args.regex_budget)
    except CrawlError as exc:
        return fail(str(exc))
    finally:
        if renderer is not None:
            renderer.close()

    report = build_report(result)
    try:
        written = _write_outputs(_out_dir(args.out, create=True), report, args.format)
    except (OutputError, OSError) as exc:
        return fail(f"could not write the report: {exc}")
    for line in summary_lines(report):
        print(line)
    for path in written:
        print(f"  report: {path}")

    start = result.records.get(result.start_url)
    if start is None:
        why = ("disallowed by robots.txt" if result.start_url in result.blocked_by_robots
               else "not fetched (budget)")
        return fail(f"the start page {result.start_url} was {why}", 1)
    if start["status"] == 0 or start["status"] >= 400:
        detail = start["error"] or f"HTTP {start['status']}"
        return fail(f"the start page {result.start_url} could not be crawled ({detail})", 1)
    return 0
