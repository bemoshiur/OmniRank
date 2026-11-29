"""CLI handlers for `omnirank connect ga4|bing|indexnow` (same conventions as `connect gsc`).

Exit codes: 0 done; 1 work left undone (a declined write, tag findings, stats truncated);
2 usage, refusal, authentication or API failure. Messages go through ``redact()``; data
output is scrubbed of registered credential values.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .. import __version__
from . import bing, ga4, google_auth, indexnow
from .confirm import ActionLog, confirm_and_run
from .constants import (
    BING_MAX_URLS_PER_BATCH,
    GA4_API_HOSTS,
    INDEXNOW_MAX_URLS_PER_REQUEST,
    SCOPE_GA4_READONLY,
    SCOPE_GSC_READONLY,
)
from .http import ApiClient
from .secrets import scrub_registered

ENV_INDEXNOW_KEY = "OMNIRANK_INDEXNOW_KEY"
MAX_URLS_FILE = 10_000_000


class UsageError(Exception):
    pass


def _emit(data: object) -> None:
    print(scrub_registered(json.dumps(data, indent=2, ensure_ascii=False)))


def _line(text: str) -> None:
    print(scrub_registered(text))


def read_urls(urls: list[str] | None, urls_file: str | None, *, required: bool = True
              ) -> list[str]:
    out = list(urls or [])
    if urls_file:
        p = Path(urls_file)
        try:
            if p.stat().st_size > MAX_URLS_FILE:
                raise UsageError(f"{urls_file} is larger than {MAX_URLS_FILE} bytes")
            out += [line.strip() for line in p.read_text(encoding="utf-8").splitlines()]
        except OSError as exc:
            raise UsageError(f"cannot read {urls_file}: {exc.strerror or exc}") from None
        except UnicodeDecodeError:
            raise UsageError(f"{urls_file} is not UTF-8 text") from None
    out = [u for u in out if u and not u.startswith("#")]
    if required and not out:
        raise UsageError("give at least one URL (--url or --urls-file)")
    return out


# --- ga4 ----------------------------------------------------------------------------------------

def _ga4_client(root: Path) -> ga4.Ga4Client:
    source = google_auth.resolve_token_source([SCOPE_GA4_READONLY], project_root=root)
    return ga4.Ga4Client(ApiClient(source.token, allowed_hosts=GA4_API_HOSTS))


def _ga4_login(args, root: Path) -> int:
    opener = None
    if args.open_browser:
        import webbrowser
        opener = webbrowser.open
    google_auth.loopback_login(args.client_file, [SCOPE_GSC_READONLY, SCOPE_GA4_READONLY],
                               project_root=root, open_browser=opener)
    return 0


def _ga4_tags(args, root: Path) -> int:
    try:
        if args.file:
            findings, scanned = [], 0
            for f in args.file:
                p = Path(f)
                if p.is_symlink():
                    raise UsageError(f"{f} is a symlink; not followed")
                if p.stat().st_size > ga4.MAX_HTML_BYTES:
                    raise UsageError(f"{f} is larger than {ga4.MAX_HTML_BYTES} bytes")
                html = p.read_text(encoding="utf-8", errors="replace")
                findings += ga4.analyze_tags(html, path=f, expect_id=args.expect_id)["findings"]
                scanned += 1
            res = {"files_scanned": scanned, "findings": findings, "skipped": []}
        else:
            res = ga4.scan_tags(root, expect_id=args.expect_id)
    except ValueError as exc:
        raise UsageError(str(exc)) from None
    except OSError as exc:
        raise UsageError(f"cannot read: {exc.strerror or exc}") from None
    problems = [f for f in res["findings"] if f["severity"] in ("error", "warning")]
    if args.json:
        _emit({**res, "note": ga4.TAGS_NOTE})
    else:
        print(f"OmniRank {__version__} — GA4 tag check (offline HTML analysis; "
              f"{res['files_scanned']} file(s))")
        for f in res["findings"]:
            _line(f"  {f['severity'].upper():7} {f['id']} {f['evidence']}  {f['path'] or ''}")
            _line(f"          {f['message']}")
        for s in res["skipped"]:
            _line(f"  skipped {s['path']}: {s['reason']}")
        print(f"\n  {len(problems)} problem(s). {ga4.TAGS_NOTE}")
    return 1 if problems else 0


def _ga4_report(args, root: Path) -> int:
    if args.top < 0:
        raise UsageError("--top must be 0 or more")
    referrers = ga4.load_ai_referrers() if args.preset == "ai-referrals" else None
    dims, metrics, flt = ga4.preset(args.preset, referrers)
    ga4.validate_property_id(args.property)
    client = _ga4_client(root)
    res = client.run_report(args.property, args.start, args.end, dims, metrics,
                            dimension_filter=flt, max_rows=args.max_rows)
    data = {"property": ga4.validate_property_id(args.property), "report": args.preset,
            "startDate": args.start, "endDate": args.end, "dimensions": dims,
            "metrics": metrics, "rows": res.rows, "rowCount": res.row_count,
            "skippedRows": res.skipped, "truncated": res.truncated, "requests": res.requests,
            "thresholded": res.thresholded}
    if referrers is not None:
        data["ai_referrals"] = ga4.ai_referral_summary(res.rows, referrers)
    if args.json:
        _emit(data)
        return 1 if res.truncated else 0
    print(f"OmniRank {__version__} — GA4 {args.preset} {data['property']} "
          f"{args.start}..{args.end} (read-only Data API runReport)")
    print(f"  {len(res.rows)} row(s) in {res.requests} request(s)"
          + (f"; {res.skipped} malformed row(s) skipped" if res.skipped else "")
          + ("; TRUNCATED at --max-rows" if res.truncated else ""))
    if res.thresholded:
        print("  Google applied thresholding to this report: small numbers may be hidden.")
    for row in res.rows[:args.top]:
        key = " | ".join(row["dimensions"].values())
        mets = "  ".join(f"{k} {v:g}" for k, v in row["metrics"].items())
        _line(f"  {key}  {mets}")
    if len(res.rows) > args.top:
        print(f"  …and {len(res.rows) - args.top} more (use --json for every row)")
    if referrers is not None:
        s = data["ai_referrals"]
        print(f"\n  AI ASSISTANT REFERRALS: at least {s['total_sessions_at_least']:g} session(s)")
        for a in s["by_assistant"]:
            print(f"    {a['name']}: at least {a['sessions']:g} session(s)")
        print(f"  {s['caveat']}")
    return 1 if res.truncated else 0


def _ga4_streams(args, root: Path) -> int:
    ga4.validate_property_id(args.property)
    streams = _ga4_client(root).list_data_streams(args.property)
    if args.json:
        _emit({"property": ga4.validate_property_id(args.property), "dataStreams": streams})
        return 0
    if not streams:
        print("No data streams on this property.")
    for s in streams:
        _line(f"  {s['type'] or '?'}  {s['displayName'] or ''}  {s['measurementId'] or '-'}  "
              f"{s['defaultUri'] or ''}")
    return 0


def _ga4_key_events(args, root: Path) -> int:
    ga4.validate_property_id(args.property)
    events = _ga4_client(root).list_key_events(args.property)
    if args.json:
        _emit({"property": ga4.validate_property_id(args.property), "keyEvents": events})
        return 0
    if not events:
        print("No key events are configured on this property.")
    for e in events:
        _line(f"  {e['eventName'] or '?'}  ({e['countingMethod'] or 'counting method ?'})")
    return 0


def _ga4_sc_link(args, root: Path) -> int:
    print(ga4.search_console_link_guidance(args.property))
    return 0


def _ga4_ai_referrals(args, root: Path) -> int:
    from .runner_ga4_ai import run
    return run(args, root, _ga4_client, _emit)


GA4 = {"login": _ga4_login, "tags": _ga4_tags, "report": _ga4_report,
       "streams": _ga4_streams, "key-events": _ga4_key_events,
       "search-console-link": _ga4_sc_link, "ai-referrals": _ga4_ai_referrals}


# --- bing ---------------------------------------------------------------------------------------

def _bing_client() -> bing.BingClient:
    return bing.make_client(bing.api_key_from_env())


def _bing_read(args, root: Path) -> int:
    cmd = args.bing_command
    if getattr(args, "top", 0) < 0:
        raise UsageError("--top must be 0 or more")
    if cmd == "sites":
        data = _bing_client().sites()
        if args.json:
            _emit({"sites": data})
        else:
            if not data:
                print("No sites are visible to this API key.")
            for s in data:
                _line(f"  {s['url']}  verified: {s['verified']}")
        return 0
    bing.validate_site(args.site)
    client = _bing_client()
    if cmd == "quota":
        data = client.url_quota(args.site)
        if args.json:
            _emit({"site": args.site, **data})
        else:
            print(f"  URL submission quota for {args.site}: {data['daily']} today, "
                  f"{data['monthly']} this month")
        return 0
    if cmd == "backlinks":
        data = client.link_counts(args.site, max_pages=args.max_pages)
        if args.json:
            _emit({"site": args.site, **data})
        else:
            print(f"OmniRank {__version__} — Bing inbound links for {args.site} "
                  f"(pages with links; {len(data['links'])} row(s))")
            for link in data["links"][:args.top]:
                _line(f"  {link['url']}  {link['count']}")
            if data["truncated"]:
                print(f"  TRUNCATED at --max-pages {args.max_pages} of {data['total_pages']}")
        return 1 if data["truncated"] else 0
    method = {"crawl-stats": client.crawl_stats, "query-stats": client.query_stats,
              "page-stats": client.page_stats, "crawl-issues": client.crawl_issues}[cmd]
    rows = method(args.site)
    if args.json:
        _emit({"site": args.site, cmd.replace("-", "_"): rows})
        return 0
    print(f"OmniRank {__version__} — Bing {cmd} for {args.site} ({len(rows)} row(s))")
    for row in rows[:args.top]:
        _line("  " + "  ".join(f"{k} {v}" for k, v in row.items() if v is not None))
    if len(rows) > args.top:
        print(f"  …and {len(rows) - args.top} more (use --json)")
    return 0


def _bing_submit_sitemap(args, root: Path) -> int:
    action = bing.submit_feed_action(args.site, args.sitemap)
    client = _bing_client() if args.send else None
    return confirm_and_run(action, send=args.send, yes=args.yes, log=ActionLog(root),
                           execute=lambda: client.execute(action))


def _bing_submit_urls(args, root: Path) -> int:
    urls = read_urls(args.url, args.urls_file)
    action = bing.submit_urls_action(args.site, urls)
    client = None
    if args.send:
        client = _bing_client()
        quota = client.check_quota(args.site, len(action.body["urlList"]))
        print(f"Bing URL submission quota for {args.site}: {quota['daily']} today, "
              f"{quota['monthly']} this month; this request uses "
              f"{len(action.body['urlList'])}.")
    return confirm_and_run(action, send=args.send, yes=args.yes, log=ActionLog(root),
                           execute=lambda: client.execute(action))


def _bing_import_gsc(args, root: Path) -> int:
    print(bing.gsc_import_guidance())
    return 0


BING = {"sites": _bing_read, "crawl-stats": _bing_read, "query-stats": _bing_read,
        "page-stats": _bing_read, "crawl-issues": _bing_read, "backlinks": _bing_read,
        "quota": _bing_read, "submit-sitemap": _bing_submit_sitemap,
        "submit-urls": _bing_submit_urls, "import-gsc": _bing_import_gsc}


# --- indexnow -----------------------------------------------------------------------------------

def _indexnow_key(args, root: Path) -> int:
    key = indexnow.generate_key()
    print(f"New IndexNow key (public by design; it is served from your site): {key}")
    print("Next steps:")
    print(f"  1. Create the key file: omnirank connect indexnow key-file --key {key} "
          "--dir <the directory your site serves from, e.g. public> [--send]")
    print(f"  2. Deploy, then check https://<your-host>/{key}.txt shows exactly the key.")
    print(f"  3. Keep the key for submissions: export {ENV_INDEXNOW_KEY}={key} (or --key).")
    print(indexnow.GOOGLE_NOTE)
    return 0


def _indexnow_key_file(args, root: Path) -> int:
    action, state = indexnow.key_file_action(root, args.dir, args.key)
    if state == "present":
        print(f"{action.url} already contains this key; nothing to write.")
        return 0
    return confirm_and_run(action, send=args.send, yes=args.yes, log=ActionLog(root),
                           execute=lambda: indexnow.write_key_file(root, action.url, args.key))


def _indexnow_submit(args, root: Path) -> int:
    key = args.key or os.environ.get(ENV_INDEXNOW_KEY, "").strip()
    if not key:
        raise UsageError(f"give --key or set {ENV_INDEXNOW_KEY} (run `omnirank connect "
                         "indexnow key` to make one)")
    indexnow.validate_key(key)
    indexnow.validate_host(args.host)
    if not 1 <= args.max <= INDEXNOW_MAX_URLS_PER_REQUEST:
        raise UsageError(f"--max must be 1..{INDEXNOW_MAX_URLS_PER_REQUEST}")
    if args.changed_since:
        if args.url or args.urls_file:
            raise UsageError("use either --changed-since (with --sitemap) or --url/--urls-file")
        if not args.sitemap:
            raise UsageError("--changed-since needs --sitemap PATH (a local <urlset> sitemap "
                             "used to map changed files to URLs)")
        mapping = indexnow.changed_urls(root, args.changed_since, args.sitemap, args.host)
        urls = mapping["urls"]
        print(f"Changed since {args.changed_since} (framework: {mapping['framework']}): "
              f"{len(urls)} URL(s) mapped through the locator.")
        for u in mapping["unmapped"]:
            _line(f"  skipped {u['path']}: {u['reason']}")
        if mapping["off_host_sitemap_urls"]:
            print(f"  {mapping['off_host_sitemap_urls']} sitemap URL(s) not on {args.host} "
                  "were ignored")
        if not urls:
            print("Nothing to submit.")
            print(indexnow.GOOGLE_NOTE)
            return 0
    else:
        urls = read_urls(args.url, args.urls_file)
    ok, rejected = indexnow.check_urls(args.host, urls)
    if rejected:
        raise UsageError(f"{len(rejected)} URL(s) are not on {args.host} (first: "
                         f"{rejected[0][:200]}); nothing was sent")
    indexnow.enforce_cap(len(ok), args.max, all_confirmed=args.all_confirmed)
    actions = indexnow.submit_actions(args.host, key, args.key_location, ok)
    print(indexnow.GOOGLE_NOTE)
    print(f"Make sure {args.key_location or indexnow.default_key_location(args.host, key)} "
          "serves exactly the key, or engines answer 403.")
    client = indexnow.make_client() if args.send else None
    log = ActionLog(root)
    for action in actions:
        code = confirm_and_run(action, send=args.send, yes=args.yes, log=log,
                               execute=lambda a=action: indexnow.execute(client, a))
        if code != 0:
            return code
    return 0


INDEXNOW = {"key": _indexnow_key, "key-file": _indexnow_key_file, "submit": _indexnow_submit}


def dispatch(args, root: Path) -> int:
    if args.connect_command == "ga4":
        return GA4[args.ga4_command](args, root)
    if args.connect_command == "bing":
        return BING[args.bing_command](args, root)
    return INDEXNOW[args.indexnow_command](args, root)


ERRORS = (UsageError, ga4.Ga4Error, bing.BingError, indexnow.IndexNowError)


# --- parsers ------------------------------------------------------------------------------------

def _root(parser) -> None:
    parser.add_argument("--root", default=".",
                        help="Project root: the action log goes in <root>/.omnirank/ "
                             "(default: .)")


def _write_flags(parser) -> None:
    parser.add_argument("--send", action="store_true",
                        help="Actually send/write it (after y/N). Without it: dry run")
    parser.add_argument("--yes", action="store_true",
                        help="Confirm in advance (non-interactive). The request is still "
                             "printed first")


def add_parsers(csub) -> None:
    g = csub.add_parser("ga4", help="Google Analytics 4: offline tag check and read-only "
                                    "Data/Admin API reports")
    gsub = g.add_subparsers(dest="ga4_command", required=True)
    login = gsub.add_parser("login", help="Log in (Desktop OAuth client, loopback) with the "
                                          "read-only Analytics and Search Console scopes")
    _root(login)
    login.add_argument("--client-file", required=True, metavar="PATH")
    login.add_argument("--open-browser", action="store_true")
    tags = gsub.add_parser("tags", help="Offline check of gtag.js/GTM tags in HTML files "
                                        "(duplicates, IDs, page_view, Consent Mode)")
    _root(tags)
    tags.add_argument("--file", action="append", metavar="PATH",
                      help="HTML file to check (repeatable; default: every .html under --root)")
    tags.add_argument("--expect-id", metavar="G-XXXXXXXXXX",
                      help="The measurement ID the pages should use")
    tags.add_argument("--json", action="store_true")
    rep = gsub.add_parser("report", help="Data API runReport preset (read-only)")
    _root(rep)
    rep.add_argument("--property", required=True, help="GA4 property ID (digits)")
    rep.add_argument("--start", required=True, metavar="YYYY-MM-DD")
    rep.add_argument("--end", required=True, metavar="YYYY-MM-DD")
    rep.add_argument("--preset", required=True, choices=list(ga4.PRESETS))
    rep.add_argument("--max-rows", type=int, default=10_000)
    rep.add_argument("--top", type=int, default=25)
    rep.add_argument("--json", action="store_true")
    for name, help_text in (("streams", "List data streams (Admin API, read-only)"),
                            ("key-events", "List key events (Admin API, read-only)"),
                            ("search-console-link", ("Where to check the linked Search "
                                                    "Console property (guidance only)"))):
        sp = gsub.add_parser(name, help=help_text)
        _root(sp)
        sp.add_argument("--property", required=True)
        if name != "search-console-link":
            sp.add_argument("--json", action="store_true")
    from .runner_ga4_ai import add_parser as add_ai_referrals_parser
    add_ai_referrals_parser(gsub, _root)

    b = csub.add_parser("bing", help=f"Bing Webmaster Tools (API key from "
                                     f"{bing.ENV_BING_KEY}; writes are dry runs unless --send)")
    bsub = b.add_subparsers(dest="bing_command", required=True)
    sites = bsub.add_parser("sites", help="Sites visible to the API key")
    _root(sites)
    sites.add_argument("--json", action="store_true")
    for name, help_text in (("crawl-stats", "Crawl statistics"),
                            ("query-stats", "Top query traffic statistics"),
                            ("page-stats", "Top page traffic statistics"),
                            ("crawl-issues", "URLs with crawl issues"),
                            ("backlinks", "Pages with inbound links and their counts"),
                            ("quota", "Remaining URL submission quota")):
        sp = bsub.add_parser(name, help=help_text)
        _root(sp)
        sp.add_argument("--site", required=True, help="Site URL as Bing lists it")
        sp.add_argument("--json", action="store_true")
        sp.add_argument("--top", type=int, default=25)
        if name == "backlinks":
            sp.add_argument("--max-pages", type=int, default=5,
                            help=f"Result pages to read (1..{bing.MAX_LINK_PAGES}, default 5)")
    sm = bsub.add_parser("submit-sitemap", help="Submit a sitemap/feed (WRITE)")
    _root(sm)
    sm.add_argument("--site", required=True)
    sm.add_argument("--sitemap", required=True, metavar="URL")
    _write_flags(sm)
    su = bsub.add_parser("submit-urls", help=f"Submit up to {BING_MAX_URLS_PER_BATCH} URLs "
                                             "within the live quota (WRITE)")
    _root(su)
    su.add_argument("--site", required=True)
    su.add_argument("--url", action="append", metavar="URL")
    su.add_argument("--urls-file", metavar="PATH")
    _write_flags(su)
    ig = bsub.add_parser("import-gsc", help="Steps to import sites from Google Search "
                                            "Console (guidance only)")
    _root(ig)

    x = csub.add_parser("indexnow", help="IndexNow: key, key file and changed-URL "
                                         "submission (Google does not use IndexNow)")
    xsub = x.add_subparsers(dest="indexnow_command", required=True)
    k = xsub.add_parser("key", help="Generate a new random key and print the next steps")
    _root(k)
    kf = xsub.add_parser("key-file", help="Create <dir>/<key>.txt inside the project (WRITE: "
                                          "dry run unless --send)")
    _root(kf)
    kf.add_argument("--key", required=True)
    kf.add_argument("--dir", default="",
                    help="Directory your site serves from, relative to --root (default: root)")
    _write_flags(kf)
    s = xsub.add_parser("submit", help="POST changed URLs to api.indexnow.org (WRITE)")
    _root(s)
    s.add_argument("--host", required=True, help="Bare host name, e.g. example.com")
    s.add_argument("--key", help=f"The key (default: ${ENV_INDEXNOW_KEY})")
    s.add_argument("--key-location", metavar="URL",
                   help="Full URL of the key file (default: https://<host>/<key>.txt)")
    s.add_argument("--url", action="append", metavar="URL")
    s.add_argument("--urls-file", metavar="PATH")
    s.add_argument("--changed-since", metavar="GIT_REF",
                   help="Submit the pages whose files changed in GIT_REF..HEAD")
    s.add_argument("--sitemap", metavar="PATH",
                   help="Local <urlset> sitemap used to map changed files to URLs")
    s.add_argument("--max", type=int, default=indexnow.DEFAULT_CAP,
                   help=f"Refuse more URLs than this (default {indexnow.DEFAULT_CAP})")
    s.add_argument("--all-confirmed", action="store_true",
                   help="Every URL above the cap really changed; send them anyway")
    _write_flags(s)

