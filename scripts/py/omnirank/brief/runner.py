"""CLI handler for `omnirank brief <keyword|url>`.

Exit codes: 0 brief written; 1 the paid SERP call was declined; 2 usage error, refusal,
missing key, API failure or unreadable input. Messages go through ``redact()`` and have
control characters removed.

Paid SERP providers (Serper.dev, DataForSEO; the owner's own key, read from the
environment only):

1. The cost estimate is ALWAYS printed first; ``--estimate`` stops there (no key needed).
2. An unknown price (DataForSEO without ``--price-per-query``) or an estimate above
   ``--max-cost`` is refused before any question.
3. ``[y/N]`` (``--yes`` skips it); a non-terminal stdin without ``--yes`` is REFUSED.
   Decisions go to ``.omnirank/connect-log.jsonl`` (``connect.confirm.ActionLog``);
   ``approved`` is written BEFORE the call, so an unwritable log blocks spending.
4. The call is sent once (no retries). The raw response is saved, redacted, under
   ``.omnirank/brief/`` so the brief can be re-made offline with ``--serp-file``.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets as pysecrets
import sys
from datetime import UTC, datetime
from pathlib import Path

from .. import clock
from ..connect.confirm import ActionLog, ConfirmError, state_dir
from ..connect.http import ApiError
from ..connect.secrets import env_secret, redact, redact_obj
from ..track.analysis import printable
from . import analyze, cost, render, serp
from . import constants as C
from .fetchpages import PageFetcher
from .text import parse_html

_ENV_NAME = re.compile(r"[A-Z_][A-Z0-9_]{0,63}")
# An env-var NAME that looks like a pasted key: a long run without separators, or a known
# key prefix. Refused without echoing it (a key must never reach the terminal or a log).
_KEYLIKE = re.compile(r"[A-Z0-9]{20,}|(?:SK|AIZA|YA29|BEARER|GHP|GHO|XOX[A-Z])[_A-Z0-9]*|.{49,}")
_LANG = re.compile(r"[a-z]{2}(?:-[A-Za-z]{2})?")
_DENIED_OUT = re.compile(
    r"(?i)\.env.*|.*\.(?:pem|key|p12|pfx|crt|lock)|package-lock\.json|yarn\.lock"
    r"|pnpm-lock\.yaml|poetry\.lock|uv\.lock|cargo\.lock|composer\.lock|gemfile\.lock")
_OUT_EXT = (".md", ".json", ".txt")
_OWNER_EXT = (".html", ".htm", ".md", ".txt")
BRIEF_SUBDIR = "brief"


class UsageError(Exception):
    pass


def _err(message: object) -> None:
    print(f"omnirank: {printable(redact(message), limit=4000)}", file=sys.stderr)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_url(text: str) -> bool:
    return text.lower().startswith(("http://", "https://"))


# --- inputs ---------------------------------------------------------------------------------

def _validate(args) -> None:
    if not (1 <= args.top <= C.MAX_TOP):
        raise UsageError(f"--top must be 1..{C.MAX_TOP}")
    if args.serp_key is not None:
        if not _ENV_NAME.fullmatch(args.serp_key):
            raise UsageError("--serp-key is the NAME of an environment variable (A-Z, 0-9, _),"
                             " not the key itself (the value given is not shown)")
        if any(_KEYLIKE.fullmatch(part) or _KEYLIKE.match(part)
               for part in (args.serp_key, *args.serp_key.split("_"))):
            raise UsageError("--serp-key looks like a key, not the NAME of an environment "
                             "variable; pass the variable's name (the value given is not "
                             "shown)")
    for flag, value in (("--gl", args.gl), ("--hl", args.hl)):
        if value is not None and not _LANG.fullmatch(value):
            raise UsageError(f"{flag} must look like 'us' or 'en' / 'pt-BR'")
    if not 1 <= args.location_code <= 99_999_999:
        raise UsageError("--location-code must be a positive DataForSEO location code")


def _provider(args) -> str:
    if args.serp_provider:
        if args.serp_provider == "file" and not args.serp_file:
            raise UsageError("--serp-provider file needs --serp-file FILE")
        if args.serp_provider != "file" and args.serp_file:
            raise UsageError("--serp-file is only for --serp-provider file")
        return args.serp_provider
    if args.serp_file:
        return "file"
    raise UsageError("pass --serp-file FILE (offline SERP JSON) or --serp-provider "
                     "serper|dataforseo (your own key; the cost is estimated first)")


def _read_owner_file(path: str) -> str:
    p = Path(path)
    if p.suffix.lower() not in _OWNER_EXT:
        raise UsageError(f"--page file must be one of {', '.join(_OWNER_EXT)}")
    try:
        if p.stat().st_size > C.MAX_PAGE_BYTES:
            raise UsageError(f"--page file is larger than {C.MAX_PAGE_BYTES} bytes")
        return p.read_bytes().decode("utf-8-sig", errors="replace")
    except OSError as exc:
        raise UsageError(f"cannot read --page file: {exc.strerror or exc}") from None


def _out_path(root: Path, name: str) -> Path:
    rel = Path(name)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        raise UsageError("--out must be a relative path inside the project root")
    if any(_DENIED_OUT.fullmatch(part) or part.casefold() in (".git", ".omnirank")
           for part in rel.parts):
        raise UsageError(f"--out {name}: refusing to write a protected file name")
    if rel.suffix.lower() not in _OUT_EXT:
        raise UsageError(f"--out must end in {', '.join(_OUT_EXT)}")
    root_r = root.resolve()
    cur = root
    for part in rel.parts[:-1]:
        cur = cur / part
        if cur.is_symlink():
            raise UsageError(f"--out {name}: {part} is a symlink; refusing to write through it")
    target = root / rel
    if target.is_symlink() or target.exists():
        raise UsageError(f"--out {name} already exists; choose a new file name")
    if not target.parent.resolve().is_relative_to(root_r) and target.parent.exists():
        raise UsageError(f"--out {name} resolves outside the project root")
    return target


def _write_out(root: Path, target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.parent.resolve().is_relative_to(root.resolve()):
        raise UsageError("--out resolves outside the project root")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(target, flags, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


# --- paid SERP ------------------------------------------------------------------------------

def _paid_serp(args, root: Path, provider: str, query: str, info) -> serp.SerpData | int:
    price = (cost.parse_usd(args.price_per_query, "--price-per-query")
             if args.price_per_query else None)
    max_cost = cost.parse_usd(args.max_cost, "--max-cost")
    est = cost.estimate(provider, top=args.top, price_per_query=price)
    print(cost.format_estimate(est), file=info)
    if args.estimate:
        print("Estimate only: nothing was sent.", file=info)
        return 0
    if est["usd"] is None:
        raise UsageError(f"the price of this call is unknown; {C.DATAFORSEO_PRICE_NOTE} "
                         "(--price-per-query USD)")
    if est["usd"] > max_cost:
        raise UsageError(f"the estimate ${est['usd']:.4f} is above --max-cost "
                         f"${max_cost:.4f}; raise --max-cost to allow it")
    env_name = args.serp_key or C.DEFAULT_KEY_ENV[provider]
    secret = env_secret(env_name)
    if not secret:
        where = (f"the environment variable {env_name}" if args.serp_key is None
                 else "the environment variable named by --serp-key")
        fmt = " (as login:password)" if provider == "dataforseo" else ""
        # No "key:"/"token:" wording here: redact() would mask the text after it.
        raise UsageError(f"no API credentials: {where} is not set{fmt}; credentials are "
                         "read from the environment only")
    if provider == "dataforseo":
        login, password = serp.split_credentials(secret)
    log = ActionLog(root)
    summary = (f"brief SERP query to {provider} for {query!r}: 1 paid call, estimate "
               f"${est['usd']:.4f}, ceiling ${max_cost:.4f}")

    def entry(outcome: str, **extra) -> dict:
        return {"ts": _now(), "connector": "brief-serp", "action": "serp", "method": "POST",
                "url": est["endpoint"], "summary": summary, "body": {"query": query},
                "outcome": outcome, **extra}

    print(f"\nAbout to send 1 paid SERP query: POST {est['endpoint']} (key from ${env_name}, "
          "no retries).", file=info)
    if not args.yes:
        if not sys.stdin.isatty():
            log.append(entry("refused", reason="stdin is not a terminal and --yes was not given"))
            raise UsageError("refusing to spend: stdin is not a terminal, so there is no one "
                             "to confirm. Re-run interactively, or pass --yes.")
        print("Send it? [y/N] ", end="", flush=True, file=info)
        if sys.stdin.readline().strip().lower() not in ("y", "yes"):
            log.append(entry("declined"))
            print("Nothing was sent.", file=info)
            return 1
    log.append(entry("approved"))
    sent = False
    try:
        if provider == "serper":
            raw = serp.request_serper(query, key=secret, num=args.top, gl=args.gl, hl=args.hl)
        else:
            raw = serp.request_dataforseo(query, login=login, password=password,
                                          depth=args.top, location_code=args.location_code,
                                          language_code=args.hl or "en")
        sent = True
        _save_raw(root, provider, raw, info)          # paid for: keep it before parsing
        parse = serp.parse_serper if provider == "serper" else serp.parse_dataforseo
        data = parse(raw, fallback_query=query)
    except BaseException as exc:
        log.append(entry("failed", sent=sent, error=redact(f"{type(exc).__name__}: {exc}")[:500]))
        raise
    log.append(entry("sent", status="ok"))
    return data


def _save_raw(root: Path, provider: str, raw: dict | None, info) -> None:
    try:
        d = state_dir(root) / BRIEF_SUBDIR
        if d.is_symlink():
            raise ConfirmError(f"{d} is a symlink")
        d.mkdir(mode=0o700, exist_ok=True)
        name = f"serp-{clock.today().isoformat()}-{provider}-{pysecrets.token_hex(4)}.json"
        fd = os.open(d / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                     | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(redact(json.dumps(redact_obj(raw or {}), ensure_ascii=False)))
        print(f"Raw SERP response saved (redacted) to {d / name}; re-use it with "
              f"--serp-file to re-make the brief offline.", file=info)
    except (OSError, ConfirmError) as exc:
        _err(f"note: the raw SERP response could not be saved ({exc})")


# --- main -----------------------------------------------------------------------------------

def run(args) -> int:
    root = Path(args.root or ".")
    if not root.is_dir():
        raise UsageError(f"--root {args.root} is not a directory")
    _validate(args)
    target = (args.target or "").strip()
    if not target or len(target) > serp.MAX_QUERY_CHARS:
        raise UsageError(f"give a keyword or a URL (1..{serp.MAX_QUERY_CHARS} characters)")
    owner_url = None
    keyword = args.keyword
    if _is_url(target):
        owner_url = serp._url_ok(target)
        if owner_url is None:
            raise UsageError("the target URL must be an http(s) URL without user info")
        if args.page:
            raise UsageError("a URL target is your page; do not also pass --page")
    else:
        keyword = keyword or target
    provider = _provider(args)
    out_target = _out_path(root, args.out) if args.out else None
    info = sys.stderr if args.format == "json" else sys.stdout

    if provider == "file":
        data = serp.load_serp_file(args.serp_file)
        if keyword:
            data.query = serp.clean(keyword)[:serp.MAX_QUERY_CHARS]
    else:
        if not keyword:
            raise UsageError("with a URL target and a paid provider, pass --keyword")
        result = _paid_serp(args, root, provider, keyword, info)
        if isinstance(result, int):
            return result
        data = result
    if not data.query:
        raise UsageError("no keyword: pass one, or use a SERP file that has a query")

    sitemap = analyze.load_sitemap(args.sitemap) if args.sitemap else None
    pages: list[analyze.Page] = []
    skipped: list[dict] = []
    owner_doc = None
    owner_html = _read_owner_file(args.page) if args.page and not _is_url(args.page) else None
    if args.page and _is_url(args.page):
        owner_url = serp._url_ok(args.page)
        if owner_url is None:
            raise UsageError("--page URL must be an http(s) URL without user info")
    if not args.no_fetch or owner_url:
        with PageFetcher() as fetcher:
            if not args.no_fetch:
                for r in data.results[:args.top]:
                    if owner_url and analyze._same_url(r.url, owner_url):
                        skipped.append({"url": r.url, "reason": "your own page"})
                        continue
                    got = fetcher.get_page(r.url)
                    if got.ok:
                        pages.append(analyze.Page(r.url, parse_html(got.html)))
                    else:
                        skipped.append({"url": r.url, "reason": got.reason})
            if owner_url:
                got = fetcher.get_page(owner_url)
                if not got.ok:
                    raise UsageError(f"could not fetch your page {owner_url}: {got.reason}")
                owner_html = got.html
    if owner_html is not None:
        owner_doc = parse_html(owner_html)
    print(f"Analysed {len(pages)} page(s); skipped {len(skipped)}.", file=sys.stderr)

    brief = analyze.build_brief(data, pages, owner=owner_doc, owner_url=owner_url,
                                sitemap_urls=sitemap, skipped=skipped)
    text = render.to_json(brief) if args.format == "json" else render.markdown(brief)
    text = redact(text)              # no secret-shaped text leaves, even from SERP data
    if out_target is not None:
        _write_out(root, out_target, text + "\n")
        print(f"Brief written to {out_target}", file=sys.stderr)
    else:
        print(printable(text, keep_newlines=True, limit=5_000_000))
    return 0


def run_brief(args: argparse.Namespace) -> int:
    try:
        return run(args)
    except (UsageError, serp.SerpError, analyze.BriefError, cost.CostError, ApiError,
            ConfirmError, ValueError) as exc:
        _err(exc)
        return 2
    except KeyboardInterrupt:
        _err("interrupted")
        return 130
    except Exception as exc:  # noqa: BLE001 - never let a traceback carry a secret out
        _err(f"unexpected error ({type(exc).__name__}): {exc}")
        return 2


def add_parser(sub) -> None:
    p = sub.add_parser(
        "brief", help="Content brief and page score from SERP data (offline file or your own "
                      "Serper/DataForSEO key) and the result pages [experimental heuristics]")
    p.add_argument("target", help="Keyword, or the URL of your own page to score")
    p.add_argument("--keyword", help="Keyword when the target is a URL (default: the SERP "
                                     "file's query)")
    p.add_argument("--serp-provider", choices=("serper", "dataforseo", "file"),
                   help="Where SERP data comes from (default: file when --serp-file is given)")
    p.add_argument("--serp-file", metavar="FILE",
                   help="Offline SERP JSON (Serper or DataForSEO response, or "
                        "{query, results, questions})")
    p.add_argument("--serp-key", metavar="ENV",
                   help="Name of the environment variable holding the key (default "
                        "SERPER_API_KEY / DATAFORSEO_CREDENTIALS as login:password)")
    p.add_argument("--top", type=int, default=C.DEFAULT_TOP,
                   help=f"Result pages to fetch and analyse (1..{C.MAX_TOP}, default "
                        f"{C.DEFAULT_TOP})")
    p.add_argument("--gl", help="Serper country code, e.g. us")
    p.add_argument("--hl", help="Language code, e.g. en or bn")
    p.add_argument("--location-code", type=int, default=C.DATAFORSEO_DEFAULT_LOCATION,
                   help="DataForSEO location code (default 2840)")
    p.add_argument("--no-fetch", action="store_true",
                   help="Do not fetch result pages (questions and results only)")
    p.add_argument("--page", metavar="FILE|URL", help="Your page to score (HTML/Markdown file "
                                                     "or URL)")
    p.add_argument("--sitemap", metavar="FILE",
                   help="Your sitemap.xml (local file) for internal-link targets")
    p.add_argument("--format", choices=("md", "json"), default="md")
    p.add_argument("--out", metavar="FILE",
                   help="Write the brief to a NEW file inside --root (default: stdout)")
    p.add_argument("--estimate", action="store_true",
                   help="Print the cost estimate of the paid SERP call only")
    p.add_argument("--yes", action="store_true",
                   help="Confirm the paid call in advance (the estimate is still printed)")
    p.add_argument("--max-cost", default=f"{C.DEFAULT_MAX_COST_USD:.2f}", metavar="USD",
                   help=f"Refuse a paid call estimated above this (default "
                        f"{C.DEFAULT_MAX_COST_USD:.2f})")
    p.add_argument("--price-per-query", metavar="USD",
                   help="Your provider price for one query (required for DataForSEO)")
    p.add_argument("--root", default=".", help="Project root (logs, saved SERP data, --out)")
