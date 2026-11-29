"""CLI handler for `omnirank keywords`.

Exit codes: 0 done; 2 usage error, unreadable input, refusal or API/authentication failure.
Read-only: the only network access is the Search Analytics query endpoint through
``connect.gsc.GscClient`` (read-only scope); nothing is written except stdout."""
from __future__ import annotations

import sys
from pathlib import Path

from ..connect import google_auth
from ..connect.constants import GOOGLE_API_HOSTS, SCOPE_GSC_READONLY
from ..connect.gsc import GscClient, GscError, validate_property
from ..connect.http import ApiClient, ApiError
from ..connect.secrets import redact
from ..packs.gsc import GscError as CsvError
from . import constants as C
from . import engine, report, source

MODE_FLAGS = ("striking", "decay", "cannibal", "cluster", "questions")


class UsageError(Exception):
    pass


def _make_client(root: Path):
    src = google_auth.resolve_token_source([SCOPE_GSC_READONLY], project_root=root)
    return GscClient(ApiClient(src.token, allowed_hosts=GOOGLE_API_HOSTS))


def _err(msg: object) -> None:
    print(f"omnirank: {report.p(redact(str(msg)), 2000)}", file=sys.stderr)


def _positive(value: int, name: str, maximum: int = 1_000_000) -> int:
    if isinstance(value, bool) or not 1 <= value <= maximum:
        raise UsageError(f"{name} must be 1..{maximum}")
    return value


def run_keywords(args) -> int:
    try:
        return _run(args)
    except (UsageError, engine.KeywordsError, source.SourceError, GscError, CsvError,
            google_auth.AuthError, ApiError, ValueError) as exc:
        _err(exc)
        return 2
    except KeyboardInterrupt:
        _err("interrupted")
        return 130
    except Exception as exc:  # noqa: BLE001 - never let a traceback carry a secret out
        _err(f"unexpected error ({type(exc).__name__}): {exc}")
        return 2


def _run(args) -> int:
    if bool(args.gsc_csv) == bool(args.property):
        raise UsageError("give exactly one source: --gsc-csv FILE (a Search Console export) "
                         "or --property SITE (Search Console API, read-only), not both")
    if args.gsc_prev_csv and not args.gsc_csv:
        raise UsageError("--gsc-prev-csv goes with --gsc-csv")
    explicit = [m for m in MODE_FLAGS if getattr(args, m)]
    modes = tuple(explicit) or engine.MODES
    min_imp = _positive(args.min_impressions, "--min-impressions")
    limit = _positive(args.limit, "--limit")
    max_queries = _positive(args.max_queries, "--max-queries", C.CLUSTER_HARD_MAX_QUERIES)
    decay_window = _positive(args.decay_window, "--decay-window", 365)
    if args.format == "csv" and len(modes) != 1:
        raise UsageError("--format csv needs exactly one mode (for example --striking)")
    volumes = vinfo = None
    if args.volumes:
        volumes, vinfo = engine.load_volumes(args.volumes)

    previous = None
    if args.gsc_csv:
        from ..packs.gsc import load_export
        table = load_export(args.gsc_csv)
        if args.gsc_prev_csv:
            previous = load_export(args.gsc_prev_csv)
    else:
        site = validate_property(args.property)
        cur, prev = source.windows(args.days, args.end)
        client = _make_client(Path(args.root or "."))
        table = source.fetch_table(client, site, *cur)
        if "decay" in modes:
            previous = source.fetch_table(client, site, *prev)
    rep = engine.analyse(table, modes=modes, previous=previous, min_impressions=min_imp,
                         volumes=volumes, max_queries=max_queries, volume_info=vinfo,
                         decay_window=decay_window)
    if previous is not None and previous.bad_rows:
        rep["notes"].append(f"previous period: {previous.bad_rows} row(s) skipped")
    if previous is not None and previous.truncated:
        rep["notes"].append("previous period: the pull/read hit its row cap; decay may be "
                            "understated or overstated")
    if "decay" in explicit and rep.get("decay") is None:
        why = next((n for n in rep["notes"] if n.startswith("decay skipped")), "")
        raise UsageError("decay cannot run: a single undated export cannot show it; give an "
                         "earlier export with --gsc-prev-csv FILE, a Date column covering two "
                         f"--decay-window windows (default 90 days each, 180 in all), or "
                         f"--property. {why}")
    for key in ("striking", "questions", "cannibalization"):
        if isinstance(rep.get(key), list):
            rep[key] = rep[key][:limit]
    if rep.get("decay"):
        rep["decay"]["decayed"] = rep["decay"]["decayed"][:limit]
    if rep.get("clusters"):
        rep["clusters"]["clusters"] = rep["clusters"]["clusters"][:limit]
    if args.format == "json":
        print(report.to_json(rep))
    elif args.format == "csv":
        sys.stdout.write(report.to_csv(rep, modes[0]))
    else:
        print(report.to_text(rep, limit))
    return 0


def add_parsers(sub) -> None:
    kw = sub.add_parser(
        "keywords", help="First-party keyword engine over your own Search Console data: "
                         "striking distance, decay, cannibalization, query clusters, "
                         "questions (no paid index, no invented volume)")
    src = kw.add_argument_group("source (exactly one)")
    src.add_argument("--gsc-csv", metavar="FILE", help="Search Console export (Query/Page/"
                                                       "Clicks/Impressions/Position columns)")
    src.add_argument("--property", metavar="SITE",
                     help="Search Console property (https://host/ or sc-domain:host); "
                          "read-only API")
    kw.add_argument("--gsc-prev-csv", metavar="FILE",
                    help="Earlier export of the same length, for --decay with --gsc-csv")
    modes = kw.add_argument_group("analyses (default: all)")
    modes.add_argument("--striking", action="store_true",
                       help="Queries at average position 8-20")
    modes.add_argument("--decay", action="store_true", help="Pages whose clicks fell")
    modes.add_argument("--cannibal", action="store_true",
                       help="Queries with impressions on 2+ pages")
    modes.add_argument("--cluster", action="store_true",
                       help="Group similar queries [experimental]")
    modes.add_argument("--questions", action="store_true",
                       help="Questions found in your own queries [experimental]")
    kw.add_argument("--volumes", metavar="FILE",
                    help="Your own CSV: keyword,volume[,difficulty]; used as given, never "
                         "estimated")
    kw.add_argument("--min-impressions", type=int, default=C.DEFAULT_MIN_IMPRESSIONS,
                    help=f"Noise floor (default {C.DEFAULT_MIN_IMPRESSIONS})")
    kw.add_argument("--limit", type=int, default=25, help="Rows listed per analysis "
                                                          "(default 25)")
    kw.add_argument("--max-queries", type=int, default=C.CLUSTER_MAX_QUERIES,
                    help=f"Queries clustered, highest impressions first (default "
                         f"{C.CLUSTER_MAX_QUERIES}, at most {C.CLUSTER_HARD_MAX_QUERIES})")
    kw.add_argument("--decay-window", type=int, default=90, metavar="DAYS",
                    help="--decay with a Date column: length of each of the two windows "
                         "(default 90, so 180 days of data are needed)")
    kw.add_argument("--days", type=int, default=28,
                    help="--property: window length in days, 7..90 (default 28)")
    kw.add_argument("--end", metavar="YYYY-MM-DD",
                    help="--property: last day of the window (default 3 days before today)")
    kw.add_argument("--root", default=".", help="Project root (for stored credentials)")
    kw.add_argument("--format", choices=("text", "json", "csv"), default="text",
                    help="csv needs exactly one analysis flag")
