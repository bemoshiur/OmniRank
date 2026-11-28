"""CLI handlers for `omnirank connect ...` and `omnirank doctor`.

Exit codes: 0 done; 1 work left undone (a declined write, inspection stopped at --max or the
local quota, per-URL errors) or doctor found a problem; 2 usage, refusal, authentication or
API failure. Every message printed here goes through ``redact()``; data output (rows, URLs)
is scrubbed of registered credential values.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .. import __version__
from . import cloud_setup, doctor, google_auth, runner_more, runner_regional
from .confirm import ActionLog, ConfirmError, confirm_and_run
from .constants import (
    GOOGLE_API_HOSTS,
    SCOPE_GA4_READONLY,
    SCOPE_GSC_READONLY,
    SCOPE_GSC_WRITE,
    SCOPE_SITE_VERIFICATION,
    URL_INSPECTION_DAILY_LIMIT_PER_SITE,
)
from .gsc import (
    GscClient,
    GscError,
    IndexingApiRefused,
    InspectionQuota,
    assert_indexing_api_allowed,
    inspect_batch,
    normalize_rows,
    validate_property,
    verification_guidance,
    verification_instructions,
)
from .gsc_reports import build_report
from .http import ApiClient, ApiError
from .secrets import redact, redact_obj, scrub_registered

MAX_INPUT_FILE = 200_000_000
MAX_URLS_FILE = 10_000_000


class UsageError(Exception):
    pass


def _err(message: object) -> None:
    print(f"omnirank: {redact(message)}", file=sys.stderr)


def _emit(data: object) -> None:
    print(scrub_registered(json.dumps(data, indent=2, ensure_ascii=False)))


def _api(root: Path, scopes: list[str]) -> GscClient:
    source = google_auth.resolve_token_source(scopes, project_root=root)
    return GscClient(ApiClient(source.token, allowed_hosts=GOOGLE_API_HOSTS))


def _read_json(path: str, what: str) -> dict:
    p = Path(path)
    try:
        if p.stat().st_size > MAX_INPUT_FILE:
            raise UsageError(f"{what} {path} is larger than {MAX_INPUT_FILE} bytes")
        data = json.loads(p.read_text(encoding="utf-8"))
    except OSError as exc:
        raise UsageError(f"cannot read {what} {path}: {exc.strerror or exc}") from None
    except (ValueError, UnicodeDecodeError):
        raise UsageError(f"{what} {path} is not valid JSON") from None
    if not isinstance(data, dict):
        raise UsageError(f"{what} {path} is not a JSON object")
    return data


# --- gsc ----------------------------------------------------------------------------------------

def _login(args, root: Path) -> int:
    scopes = [SCOPE_GSC_READONLY]
    if args.write_scope:
        scopes.append(SCOPE_GSC_WRITE)
    if args.verification_scope:
        scopes.append(SCOPE_SITE_VERIFICATION)
    if args.analytics_scope:
        scopes.append(SCOPE_GA4_READONLY)
    if args.device:
        client_id, client_secret = google_auth.load_client_file(args.client_file, root)
        # refuses Search Console scopes before any request (Google's device flow lacks them)
        import time

        import httpx
        google_auth.device_flow(client_id, client_secret, scopes, http=httpx.Client(),
                                sleep=time.sleep, now=time.time, out=sys.stdout)
        return 2
    opener = None
    if args.open_browser:
        import webbrowser
        opener = webbrowser.open
    google_auth.loopback_login(args.client_file, scopes, project_root=root,
                               open_browser=opener)
    return 0


def _logout(args, root: Path) -> int:
    cache = google_auth.TokenCache(project_root=root)
    if cache.delete():
        print(f"Deleted the saved login {cache.path}. To revoke OmniRank's access at Google "
              "too, use https://myaccount.google.com/permissions")
    else:
        print(f"No saved login at {cache.path}.")
    return 0


def _sites(args, root: Path) -> int:
    sites = _api(root, [SCOPE_GSC_READONLY]).list_sites()
    if args.json:
        _emit({"sites": sites})
        return 0
    if not sites:
        print("No Search Console properties are visible to this credential.")
    for s in sites:
        print(scrub_registered(f"  {s['siteUrl']}  ({s['permissionLevel'] or 'unknown'})"))
    return 0


def _sitemaps(args, root: Path) -> int:
    validate_property(args.site)
    if args.sitemaps_command in ("submit", "delete"):
        action = GscClient(None).sitemap_action(args.site, args.sitemap, args.sitemaps_command)
        client = _api(root, [SCOPE_GSC_WRITE]) if args.send else None
        return confirm_and_run(action, send=args.send, yes=args.yes, log=ActionLog(root),
                               execute=lambda: client.execute(action))
    client = _api(root, [SCOPE_GSC_READONLY])
    if args.sitemaps_command == "get":
        data = client.get_sitemap(args.site, args.sitemap)
        if args.json:
            _emit(data)
        else:
            _print_sitemaps([data])
        return 0
    maps = client.list_sitemaps(args.site)
    if args.json:
        _emit({"site": args.site, "sitemaps": maps})
    else:
        _print_sitemaps(maps)
    return 0


def _print_sitemaps(maps: list[dict]) -> None:
    if not maps:
        print("No sitemaps are submitted for this property.")
    for m in maps:
        counts = "; ".join(f"{c['type']}: {c['submitted']} submitted" for c in m["contents"])
        print(scrub_registered(f"  {m['path']}  last submitted {m['lastSubmitted'] or '?'}  "
                               f"errors {m['errors'] or '?'} warnings {m['warnings'] or '?'}"
                               + (f"  ({counts})" if counts else "")))


def _query(args, root: Path) -> int:
    validate_property(args.site)
    if args.top < 0:
        raise UsageError("--top must be 0 or more")
    client = _api(root, [SCOPE_GSC_READONLY])
    res = client.query(args.site, args.start, args.end, args.dimensions,
                       search_type=args.type, max_rows=args.max_rows,
                       data_state=args.data_state)
    rows = [{"keys": [r.dims[d] for d in args.dimensions], "clicks": r.clicks,
             "impressions": r.impressions, "ctr": r.ctr, "position": r.position}
            for r in res.rows]
    if args.json:
        _emit({"site": args.site, "startDate": args.start, "endDate": args.end,
               "type": args.type, "dimensions": args.dimensions, "rows": rows,
               "skippedRows": res.skipped, "truncated": res.truncated,
               "requests": res.requests})
        return 0
    print(f"OmniRank {__version__} — Search Console {args.site} {args.start}..{args.end} "
          f"({args.type}; dimensions: {', '.join(args.dimensions)})")
    print(f"  {len(rows)} row(s) in {res.requests} request(s)"
          + (f"; {res.skipped} malformed row(s) skipped" if res.skipped else "")
          + ("; TRUNCATED at --max-rows, more rows may exist" if res.truncated else ""))
    for row in rows[:args.top]:
        print(scrub_registered(f"  {' | '.join(row['keys'])}  clicks {row['clicks']:g}  "
                               f"impressions {row['impressions']:g}  ctr {row['ctr']:.3f}  "
                               f"position {row['position']:.1f}"))
    if len(rows) > args.top:
        print(f"  …and {len(rows) - args.top} more (use --json for every row)")
    return 0


def _read_urls(args) -> list[str]:
    urls = list(args.url or [])
    if args.urls_file:
        p = Path(args.urls_file)
        try:
            if p.stat().st_size > MAX_URLS_FILE:
                raise UsageError(f"{args.urls_file} is larger than {MAX_URLS_FILE} bytes")
            urls += [line.strip() for line in p.read_text(encoding="utf-8").splitlines()]
        except OSError as exc:
            raise UsageError(f"cannot read {args.urls_file}: {exc.strerror or exc}") from None
        except UnicodeDecodeError:
            raise UsageError(f"{args.urls_file} is not UTF-8 text") from None
    urls = [u for u in urls if u and not u.startswith("#")]
    if not urls:
        raise UsageError("give at least one URL (--url or --urls-file)")
    return urls


def _inspect(args, root: Path) -> int:
    validate_property(args.site)
    urls = _read_urls(args)
    if not 1 <= args.max <= URL_INSPECTION_DAILY_LIMIT_PER_SITE:
        raise UsageError(f"--max must be 1..{URL_INSPECTION_DAILY_LIMIT_PER_SITE}")
    quota = InspectionQuota(root)
    quota.remaining(args.site)               # fail closed on an unreadable quota file first
    client = _api(root, [SCOPE_GSC_READONLY])
    res = inspect_batch(client, args.site, urls, quota=quota, max_urls=args.max)
    data = {"site": args.site, "results": res.results, "errors": res.errors,
            "not_inspected": res.not_inspected, "outside_property": res.outside_property,
            "stopped_reason": res.stopped_reason or None,
            "quota_used_today_locally": quota.used(args.site), "quota_limit": quota.limit}
    if args.json:
        _emit(data)
    else:
        print(f"OmniRank {__version__} — URL Inspection {args.site}")
        for r in res.results:
            print(scrub_registered(f"  {r['url']}  {r['verdict'] or '?'}  "
                                   f"{r['coverageState'] or '?'}"))
        for e in res.errors:
            print(redact(f"  ERROR {e['url']}: {e['error']}"))
        if res.outside_property:
            print(f"  {len(res.outside_property)} URL(s) not under the property were skipped")
        if res.stopped_reason:
            print(redact(f"  stopped: {res.stopped_reason}"))
        if res.not_inspected:
            print(f"  {len(res.not_inspected)} URL(s) not inspected (see --json)")
        print(f"  local count today: {quota.used(args.site)}/{quota.limit}")
    if res.stopped_reason and not res.stopped_reason.startswith(("reached --max",
                                                                 "the daily URL")):
        return 2
    return 1 if (res.not_inspected or res.errors) else 0


def _report(args, root: Path) -> int:
    data = _read_json(args.rows, "--rows file")
    dims = data.get("dimensions")
    raw = data.get("rows")
    if not isinstance(dims, list) or not all(isinstance(d, str) for d in dims):
        raise UsageError("--rows file has no 'dimensions' list (use the output of "
                         "`omnirank connect gsc query --json`)")
    if not isinstance(raw, list):
        raise UsageError("--rows file has no 'rows' list")
    rows, skipped = normalize_rows(raw, dims)
    inspections = None
    if args.inspections:
        ins = _read_json(args.inspections, "--inspections file").get("results")
        if not isinstance(ins, list):
            raise UsageError("--inspections file has no 'results' list (use the output of "
                             "`omnirank connect gsc inspect --json`)")
        inspections = ins
    report = build_report(rows, dims, inspections)
    report["rows_used"], report["rows_skipped"] = len(rows), skipped
    if args.json:
        _emit(report)
        return 0
    _print_report(report)
    return 0


def _print_report(rep: dict) -> None:
    print(f"OmniRank {__version__} — Search Console report (offline, from saved rows; "
          f"{rep['rows_used']} rows, {rep['rows_skipped']} skipped)")
    if rep["striking_distance"] is not None:
        print(f"\n  STRIKING DISTANCE (position 8-20): {len(rep['striking_distance'])}")
        for s in rep["striking_distance"][:20]:
            print(scrub_registered(f"    {s['page']}  {s['query'] or ''}  pos {s['position']}  "
                                   f"impressions {s['impressions']:g}"))
    if rep["low_ctr"] is not None:
        flagged = rep["low_ctr"]["flagged"]
        print(f"\n  LOW CTR FOR ITS POSITION [heuristic]: {len(flagged)}")
        print(f"    rule: {rep['low_ctr']['rule']}")
        for f in flagged[:20]:
            print(scrub_registered(f"    {f['query']}  ctr {f['ctr']:.3f} vs band "
                                   f"{f['band']} median {f['band_median_ctr']:.3f}"))
    if rep["cannibalization"] is not None:
        print(f"\n  SEVERAL PAGES FOR ONE QUERY: {len(rep['cannibalization'])} (not an error "
              "in itself; check intent)")
        for c in rep["cannibalization"][:20]:
            print(scrub_registered(f"    {c['query']}: "
                                   + ", ".join(p["page"] for p in c["pages"])))
    for key, label in (("top_countries", "country"), ("top_devices", "device")):
        if rep[key] is not None:
            print(f"\n  TOP {label.upper()}S")
            for t in rep[key]:
                print(scrub_registered(f"    {t[label]}  clicks {t['clicks']:g}  "
                                       f"impressions {t['impressions']:g}"))
    if rep["coverage_by_template"] is not None:
        print("\n  INDEX COVERAGE BY TEMPLATE (from URL Inspection)")
        for tpl, cell in rep["coverage_by_template"].items():
            states = ", ".join(f"{k}: {v}" for k, v in cell["coverageState"].items())
            print(scrub_registered(f"    {tpl}  {cell['urls']} URL(s)  {states}"))
    if rep["not_run"]:
        print("\n  NOT RUN")
        for n in rep["not_run"]:
            print(f"    {n}")


def _verify_token(args, root: Path) -> int:
    validate_property(args.site)
    if args.method in ("ANALYTICS", "TAG_MANAGER"):
        print(verification_guidance(args.site, args.method))
        return 0
    client = _api(root, [SCOPE_SITE_VERIFICATION])
    token = client.verification_token(args.site, args.method)
    print(scrub_registered(verification_instructions(args.site, args.method, token)))
    return 0


def _indexing_api(args, root: Path) -> int:
    assert_indexing_api_allowed(args.content_type)
    _err(f"{args.content_type.strip()} pages are allowed to use the Indexing API, but "
         "OmniRank does not implement Indexing API publishing (not built in this release); "
         "nothing was sent. Use a sitemap, or Google's own Indexing API client.")
    return 2


GSC = {"login": _login, "logout": _logout, "sites": _sites, "sitemaps": _sitemaps,
       "query": _query, "inspect": _inspect, "report": _report,
       "verify-token": _verify_token, "indexing-api": _indexing_api}


def run_connect(args: argparse.Namespace) -> int:
    root = Path(getattr(args, "root", ".") or ".")
    try:
        if args.connect_command == "google-cloud":
            print(cloud_setup.steps())
            return 0
        if not root.is_dir():
            raise UsageError(f"--root {root} is not a directory")
        if args.connect_command in ("ga4", "bing", "indexnow"):
            return runner_more.dispatch(args, root)
        if args.connect_command in ("yandex", "naver"):
            return runner_regional.dispatch(args, root)
        return GSC[args.gsc_command](args, root)
    except IndexingApiRefused as exc:
        _err(exc)
        return 2
    except (UsageError, GscError, google_auth.AuthError, ApiError, ConfirmError,
            *runner_more.ERRORS, *runner_regional.ERRORS) as exc:
        _err(exc)
        return 2
    except KeyboardInterrupt:
        _err("interrupted")
        return 130
    except Exception as exc:  # noqa: BLE001 - never let a traceback carry a secret out
        _err(f"unexpected error ({type(exc).__name__}): {exc}")
        return 2


def _fix_gitignore(args) -> int:
    root = Path(args.root)
    if doctor.gitignore_has_entry(root):
        print(f"{root / '.gitignore'} already ignores .omnirank/; nothing to change.")
        return 0
    action, addition = doctor.gitignore_fix_action(root)
    # --fix-gitignore is the explicit request to write; the y/N (or --yes) still applies.
    return confirm_and_run(action, send=True, yes=args.yes, log=ActionLog(root),
                           execute=lambda: doctor.append_gitignore(root, addition))


def run_doctor(args: argparse.Namespace) -> int:
    fix_code = 0
    if args.fix_gitignore:
        try:
            fix_code = _fix_gitignore(args)
        except (ConfirmError, OSError) as exc:
            _err(exc)
            return 2
    try:
        result = doctor.run(args.root, config_path=args.config, offline=args.offline)
    except Exception as exc:  # noqa: BLE001
        _err(f"doctor failed ({type(exc).__name__}): {exc}")
        return 2
    if args.json:
        print(json.dumps(redact_obj(result), indent=2, ensure_ascii=False))
    else:
        print(doctor.format_text(result, __version__))
    if fix_code:
        return fix_code
    return 1 if result["problems"] else 0


def add_parsers(sub) -> None:
    connect = sub.add_parser(
        "connect", help="Connectors: Google Search Console, GA4, Bing Webmaster, IndexNow, "
                        "Yandex Webmaster, Naver checklist "
                        "(read-only by default; writes are dry runs unless --send, and need "
                        "y/N or --yes)")
    csub = connect.add_subparsers(dest="connect_command", required=True)
    csub.add_parser("google-cloud", help="Print the guided Google Cloud setup steps")

    gsc = csub.add_parser("gsc", help="Google Search Console")
    gsub = gsc.add_subparsers(dest="gsc_command", required=True)

    def p(name, help_text):
        parser = gsub.add_parser(name, help=help_text)
        parser.add_argument("--root", default=".",
                            help="Project root: the action log and quota count go in "
                                 "<root>/.omnirank/, and credentials inside it are refused "
                                 "(default: .)")
        return parser

    login = p("login", "Log in with a Desktop OAuth client (loopback redirect, PKCE); saves a "
                       "refresh token outside the project, mode 0600")
    login.add_argument("--client-file", required=True, metavar="PATH",
                       help="Desktop app OAuth client JSON, stored outside the project")
    login.add_argument("--write-scope", action="store_true",
                       help="Also request the read/write Search Console scope (sitemap "
                            "submit/delete)")
    login.add_argument("--verification-scope", action="store_true",
                       help="Also request siteverification.verify_only (verify-token)")
    login.add_argument("--analytics-scope", action="store_true",
                       help="Also request analytics.readonly (GA4 reports)")
    login.add_argument("--device", action="store_true",
                       help="Use the OAuth device flow (refused: Google's device flow does not "
                            "accept Search Console scopes)")
    login.add_argument("--open-browser", action="store_true",
                       help="Open the consent URL in the default browser")
    p("logout", "Delete the saved login (the token cache)")
    sites = p("sites", "List the properties this credential can see")
    sites.add_argument("--json", action="store_true")

    sm = p("sitemaps", "List, get, submit or delete sitemaps")
    smsub = sm.add_subparsers(dest="sitemaps_command", required=True)
    for name, help_text in (("list", "List submitted sitemaps"),
                            ("get", "Show one sitemap"),
                            ("submit", "Submit a sitemap (WRITE: dry run unless --send)"),
                            ("delete", ("Remove a sitemap from Search Console (WRITE: dry "
                                        "run unless --send)"))):
        s = smsub.add_parser(name, help=help_text)
        s.add_argument("--site", required=True,
                       help="Property: https://host/ (with trailing slash) or sc-domain:host")
        s.add_argument("--root", default=".", help="Project root (default: .)")
        if name != "list":
            s.add_argument("--sitemap", required=True, metavar="URL",
                           help="Full sitemap URL under the property")
        if name in ("submit", "delete"):
            s.add_argument("--send", action="store_true",
                           help="Actually send it (after y/N). Without it: dry run")
            s.add_argument("--yes", action="store_true",
                           help="Confirm in advance (non-interactive). The request is still "
                                "printed first")
        else:
            s.add_argument("--json", action="store_true")

    q = p("query", "Search Analytics query, paginated with startRow")
    q.add_argument("--site", required=True)
    q.add_argument("--start", required=True, metavar="YYYY-MM-DD")
    q.add_argument("--end", required=True, metavar="YYYY-MM-DD")
    q.add_argument("--dimensions", nargs="+", default=["query"],
                   help="query, page, country, device, date, searchAppearance (default: query)")
    q.add_argument("--type", default="web",
                   help="web, image, video, news, discover, googleNews (default: web)")
    q.add_argument("--data-state", choices=["final", "all"], default=None)
    q.add_argument("--max-rows", type=int, default=100_000,
                   help="Stop after this many rows (default 100000)")
    q.add_argument("--top", type=int, default=25, help="Rows shown in text mode (default 25)")
    q.add_argument("--json", action="store_true",
                   help="Every row as JSON (input for `connect gsc report --rows`)")

    i = p("inspect", "URL Inspection, with a local per-property daily quota count")
    i.add_argument("--site", required=True)
    i.add_argument("--url", action="append", metavar="URL", help="A URL (repeatable)")
    i.add_argument("--urls-file", metavar="PATH",
                   help="One URL per line, highest priority first")
    i.add_argument("--max", type=int, default=20,
                   help="Inspect at most this many URLs this run (default 20)")
    i.add_argument("--json", action="store_true")

    r = p("report", "Derived reports from saved rows (offline): striking distance, low CTR, "
                    "cannibalization, countries/devices, coverage by template")
    r.add_argument("--rows", required=True, metavar="PATH",
                   help="Output of `omnirank connect gsc query --json`")
    r.add_argument("--inspections", metavar="PATH",
                   help="Output of `omnirank connect gsc inspect --json`")
    r.add_argument("--json", action="store_true")

    v = p("verify-token", "Get a verification token from Google and print exact placement "
                          "instructions (does not verify)")
    v.add_argument("--site", required=True)
    v.add_argument("--method", required=True,
                   choices=["FILE", "META", "DNS_TXT", "ANALYTICS", "TAG_MANAGER"],
                   help="FILE, META (URL-prefix) or DNS_TXT (sc-domain:) get a token from "
                        "Google; ANALYTICS and TAG_MANAGER print guidance only (URL-prefix)")

    ix = p("indexing-api", "Check whether a content type may use the Google Indexing API "
                           "(only JobPosting and BroadcastEvent; nothing is sent)")
    ix.add_argument("--content-type", required=True, metavar="TYPE")

    runner_more.add_parsers(csub)
    runner_regional.add_parsers(csub)

    doc = sub.add_parser("doctor", help="Check Python, dependencies, config, credentials and "
                                        "connector access. Never prints a secret")
    doc.add_argument("--root", default=".", help="Project root (default: .)")
    doc.add_argument("--config", help="Path to omnirank.config.json")
    doc.add_argument("--offline", action="store_true",
                     help="Make no network request, even when credentials exist")
    doc.add_argument("--json", action="store_true")
    doc.add_argument("--fix-gitignore", action="store_true",
                     help="Append the line `.omnirank/` to <root>/.gitignore after printing "
                          "the change and asking y/N (logged to .omnirank/connect-log.jsonl)")
    doc.add_argument("--yes", action="store_true",
                     help="With --fix-gitignore: confirm in advance (non-interactive)")
