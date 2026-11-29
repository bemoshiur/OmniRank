"""CLI handlers for `omnirank connect yandex|naver` (same conventions as `connect bing`).

Yandex talks to the official Webmaster API v4 (token from OMNIRANK_YANDEX_TOKEN; writes are
dry runs unless --send, then y/N or --yes). Naver has no API OmniRank could verify: `naver`
prints a checklist and runs an offline readiness report; it sends nothing anywhere.

Exit codes: 0 done; 1 work left undone (a declined write, readiness warnings or errors);
2 usage, refusal, authentication or API failure.
"""
from __future__ import annotations

from pathlib import Path

from .. import __version__
from . import naver, yandex
from .confirm import ActionLog, confirm_and_run
from .constants import YANDEX_VERIFICATION_TYPES
from .runner_more import UsageError, _emit, _line, _root, _write_flags

# --- yandex -----------------------------------------------------------------------------------

def _yandex_client() -> yandex.YandexClient:
    return yandex.make_client(yandex.token_from_env())


def _uid(args, client: yandex.YandexClient) -> int:
    if args.user_id is not None:
        return yandex.validate_user_id(args.user_id)
    return client.user_id()


def _y_user(args, root: Path) -> int:
    uid = _yandex_client().user_id()
    if args.json:
        _emit({"user_id": uid})
    else:
        print(f"  Yandex user id: {uid}")
    return 0


def _y_hosts(args, root: Path) -> int:
    client = _yandex_client()
    report = client.hosts_report(_uid(args, client))
    hosts, dropped = report["hosts"], report["dropped"]
    if args.json:
        _emit({"hosts": hosts, "dropped": dropped})
        return 0
    if not hosts:
        print("No sites in this Yandex Webmaster account.")
    for h in hosts:
        mirror = f"  main mirror {h['main_mirror']}" if h["main_mirror"] else ""
        _line(f"  {h['host_id']}  {h['url'] or ''}  verified (as listed by Yandex): "
              f"{h['verified']}{mirror}")
    if dropped:
        print(f"  NOTE: {dropped} entr{'y' if dropped == 1 else 'ies'} in Yandex's answer "
              "were skipped (no valid host id, a non-boolean 'verified' or an unexpected "
              "shape), so this list may be incomplete.")
    return 0


def _y_summary(args, root: Path) -> int:
    yandex.validate_host_id(args.host_id)
    client = _yandex_client()
    data = client.summary(_uid(args, client), args.host_id)
    if args.json:
        _emit({"host_id": args.host_id, **data})
        return 0
    print(f"OmniRank {__version__} — Yandex Webmaster summary for {args.host_id}")
    print(f"  SQI {data['sqi']}  searchable pages {data['searchable_pages']}  "
          f"excluded pages {data['excluded_pages']}")
    for level, n in data["problems"].items():
        print(f"  problems {level}: {n}")
    return 0


def _y_sitemaps(args, root: Path) -> int:
    yandex.validate_host_id(args.host_id)
    client = _yandex_client()
    data = client.sitemaps(_uid(args, client), args.host_id)
    if args.json:
        _emit({"host_id": args.host_id, **data})
    else:
        print(f"OmniRank {__version__} — sitemaps added in Yandex Webmaster for "
              f"{args.host_id} ({len(data['sitemaps'])} of {data['count']})")
        for s in data["sitemaps"]:
            _line(f"  {s['url']}  added {s['added']}  id {s['sitemap_id']}")
        if data["truncated"]:
            print("  TRUNCATED: the list did not finish; stopped at the paging limit.")
    return 1 if data["truncated"] else 0


def _y_verification(args, root: Path) -> int:
    yandex.validate_host_id(args.host_id)
    client = _yandex_client()
    data = client.verification(_uid(args, client), args.host_id)
    if args.json:
        _emit({"host_id": args.host_id, **data})
        return 0
    _line(yandex.state_line(data))
    if data["fail_reason"]:
        _line(f"  Yandex failure reason: {data['fail_reason']}"
              + (f" ({data['fail_message']})" if data["fail_message"] else ""))
    if data["applicable"]:
        print(f"  Methods Yandex lists for this site: {', '.join(data['applicable'])}")
    if data["code"]:
        print()
        print(yandex.verification_instructions(data["code"], args.host_id))
    else:
        print("Yandex returned no usable verification code.")
    return 0


def _y_write(args, root: Path, build) -> int:
    """Resolve the user id BEFORE printing when --send, so the printed request is exactly
    what is sent; a dry run shows `<user-id>` unless --user-id is given."""
    client = None
    uid = yandex.validate_user_id(args.user_id) if args.user_id is not None else None
    build(None)                       # validate every argument before any network request
    if args.send:
        client = _yandex_client()
        uid = uid if uid is not None else client.user_id()
    action = build(uid)
    if uid is None:
        print("(dry run: the user id is looked up with GET /v4/user when you use --send, or "
              "pass --user-id)")
    return confirm_and_run(action, send=args.send, yes=args.yes, log=ActionLog(root),
                           execute=lambda: yandex.execute(client, action))


def _y_add_host(args, root: Path) -> int:
    yandex.validate_host_url(args.host_url)
    print("Adding a site does NOT verify it: run `connect yandex verification` for the code, "
          "place it, then `connect yandex verify`.")
    return _y_write(args, root, lambda uid: yandex.add_host_action(uid, args.host_url))


def _y_verify(args, root: Path) -> int:
    print("Place the verification code first (see `connect yandex verification`); this only "
          "asks Yandex to check. OmniRank cannot tell whether the check succeeds.")
    return _y_write(args, root,
                    lambda uid: yandex.verify_action(uid, args.host_id, args.method))


def _y_add_sitemap(args, root: Path) -> int:
    return _y_write(args, root, lambda uid: yandex.add_sitemap_action(
        uid, args.host_id, args.sitemap))


YANDEX = {"user": _y_user, "hosts": _y_hosts, "summary": _y_summary,
          "sitemaps": _y_sitemaps, "verification": _y_verification,
          "add-host": _y_add_host, "verify": _y_verify, "add-sitemap": _y_add_sitemap}


# --- naver ------------------------------------------------------------------------------------

def _n_checklist(args, root: Path) -> int:
    c = naver.checklist(args.site)
    if args.json:
        _emit(c)
    else:
        _line(naver.format_checklist(c))
    return 0


def _n_check(args, root: Path) -> int:
    res = naver.readiness(root, sitemap=args.sitemap, robots=args.robots, files=args.file,
                          confine=args.confine)
    problems = [f for f in res["findings"] if f["severity"] in ("error", "warning")]
    if args.json:
        _emit(res)
    else:
        print(f"OmniRank {__version__} — Naver readiness (offline; local files only)")
        sm, rb, html = (res["facts"]["sitemap"], res["facts"]["robots"],
                        res["facts"]["html"])
        if sm:
            print(f"  sitemap {sm['path']}: {sm['kind']}, {sm['urls']} entr(y/ies)")
        for t in (rb or {}).get("tokens", []):
            label = "" if t.get("token_verified") else " (UNVERIFIED token)"
            print(f"  robots.txt for {t['token']} {t['evidence']}{label}: "
                  f"{'allows' if t['allowed'] else 'blocks'} '/' (via {t['rule']} rule)")
        print(f"  html files read: {html['files_scanned']}; "
              f"lang ko: {html['lang_ko']}; hreflang ko (pages or sitemap): "
              f"{res['facts']['hreflang_ko']}; "
              f"feed links: {len(html['feeds'])}")
        for f in res["findings"]:
            _line(f"  {f['severity'].upper():7} {f['id']} {f['evidence']}  {f['path'] or ''}")
            _line(f"          {f['message']}")
        print(f"\n  {len(problems)} warning(s)/error(s). {res['note']}")
    return 1 if problems else 0


NAVER = {"checklist": _n_checklist, "check": _n_check}


def dispatch(args, root: Path) -> int:
    if args.connect_command == "yandex":
        return YANDEX[args.yandex_command](args, root)
    return NAVER[args.naver_command](args, root)


ERRORS = (UsageError, yandex.YandexError, naver.NaverError)


# --- parsers ----------------------------------------------------------------------------------

def add_parsers(csub) -> None:
    y = csub.add_parser("yandex", help=f"Yandex Webmaster API v4 (OAuth token from "
                                       f"{yandex.ENV_YANDEX_TOKEN}; writes are dry runs "
                                       "unless --send)")
    ysub = y.add_subparsers(dest="yandex_command", required=True)

    def yp(name, help_text, *, host=False, json_flag=False):
        sp = ysub.add_parser(name, help=help_text)
        _root(sp)
        sp.add_argument("--user-id", metavar="ID",
                        help="Your Yandex user id (default: looked up with GET /v4/user)")
        if host:
            sp.add_argument("--host-id", required=True, metavar="ID",
                            help="Site id as Yandex lists it, e.g. https:example.com:443 "
                                 "(see `connect yandex hosts`)")
        if json_flag:
            sp.add_argument("--json", action="store_true")
        return sp

    yp("user", "Show the user id of the token's owner", json_flag=True)
    yp("hosts", "List the sites in the account", json_flag=True)
    yp("summary", "Site summary (SQI, pages, problem counts)", host=True, json_flag=True)
    yp("sitemaps", "List sitemaps added in Yandex Webmaster", host=True, json_flag=True)
    yp("verification", "Read the verification state and print where to place the code "
                       "(does not verify)", host=True, json_flag=True)
    ah = yp("add-host", "Add a site to the account (WRITE; does not verify it)")
    ah.add_argument("--host-url", required=True, metavar="URL",
                    help="https://example.com (no path)")
    _write_flags(ah)
    ve = yp("verify", "Ask Yandex to check the placed code (WRITE)", host=True)
    ve.add_argument("--method", required=True, choices=list(YANDEX_VERIFICATION_TYPES))
    _write_flags(ve)
    asm = yp("add-sitemap", "Add a sitemap to a site (WRITE)", host=True)
    asm.add_argument("--sitemap", required=True, metavar="URL")
    _write_flags(asm)

    n = csub.add_parser("naver", help="Naver Search Advisor: guided checklist and offline "
                                      "readiness report (no Naver API is used)")
    nsub = n.add_subparsers(dest="naver_command", required=True)
    c = nsub.add_parser("checklist", help="Print the console steps: verification, sitemap, "
                                          "RSS, robots.txt")
    _root(c)
    c.add_argument("--site", metavar="URL", help="https://example.com (fills in example URLs)")
    c.add_argument("--json", action="store_true")
    k = nsub.add_parser("check", help="Offline readiness: sitemap validity, robots.txt for "
                                      "Naver's crawler tokens, feed and Korean signals")
    _root(k)
    k.add_argument("--sitemap", metavar="PATH")
    k.add_argument("--robots", metavar="PATH")
    k.add_argument("--file", action="append", metavar="PATH",
                   help="HTML file to read (repeatable; default: every .html under --root)")
    k.add_argument("--confine", action="store_true",
                   help="Refuse --sitemap/--robots/--file paths outside --root or reached "
                        "through a symlink (without it any local path is read)")
    k.add_argument("--json", action="store_true")
