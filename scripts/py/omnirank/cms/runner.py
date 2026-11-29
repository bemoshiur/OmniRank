"""CLI handlers for `omnirank cms wordpress read|plan|apply|undo`.

Exit codes: 0 done; 1 work left undone (a declined write, a failed precondition, an undo
refused because a value was edited since); 2 usage, refusal, authentication or API failure.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from ..connect.confirm import ConfirmError
from ..connect.secrets import redact, scrub_registered
from . import wordpress as wp
from . import wordpress_apply as wpa
from . import wordpress_plan as wpp

MAX_INPUT_FILE = 50_000_000


def _err(message: object) -> None:
    print(f"omnirank: {wp.safe(redact(message))}", file=sys.stderr)


def _read_json(path: str, what: str) -> dict:
    p = Path(path)
    try:
        if p.stat().st_size > MAX_INPUT_FILE:
            raise wp.WpError(f"{what} {path} is larger than {MAX_INPUT_FILE} bytes")
        data = json.loads(p.read_text(encoding="utf-8"))
    except OSError as exc:
        raise wp.WpError(f"cannot read {what} {path}: {exc.strerror or exc}") from None
    except (ValueError, UnicodeDecodeError):
        raise wp.WpError(f"{what} {path} is not valid JSON") from None
    if not isinstance(data, dict):
        raise wp.WpError(f"{what} {path} is not a JSON object")
    return data


def _write_new(path: str, data: dict) -> None:
    """Create ``path`` (never overwrite, never through a symlink)."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError:
        raise wp.WpError(f"{path} already exists; OmniRank never overwrites a plan "
                         "(choose another --out)") from None
    except OSError as exc:
        raise wp.WpError(f"cannot create {path}: {exc.strerror or exc}") from None
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(scrub_registered(json.dumps(data, indent=2, ensure_ascii=False)) + "\n")


def _types(args) -> tuple[str, ...]:
    return tuple(dict.fromkeys(args.type)) if args.type else wp.POST_TYPES


def _read(args, client: wp.WpClient) -> int:
    data = wp.read_site(client, _types(args), max_items=args.max_items)
    if args.json:
        print(scrub_registered(json.dumps(data, indent=2, ensure_ascii=False)))
    else:
        print(wp.format_read(data))
    return 0


def _plan(args, client: wp.WpClient) -> int:
    if not args.report and not args.edits:
        raise wp.WpError("give --report (a sweep JSON report) and/or --edits")
    report = _read_json(args.report, "report") if args.report else {"findings": []}
    edits = _read_json(args.edits, "edits file") if args.edits else None
    if os.path.lexists(args.out):
        raise wp.WpError(f"{args.out} already exists; OmniRank never overwrites a plan "
                         "(choose another --out)")
    plan = wpp.build_plan(client, report, edits=edits, types=_types(args),
                          max_items=args.max_items)
    _write_new(args.out, plan)
    print(wpp.format_plan(plan))
    print(f"  plan: {args.out} (nothing was written to WordPress; review it, then "
          f"`omnirank cms wordpress apply --site {client.site.base} --plan {args.out}`)")
    return 0


def _apply(args, client: wp.WpClient) -> int:
    plan = _read_json(args.plan, "plan")
    return wpa.apply_plan(client, plan, root=args.root, send=args.send, yes=args.yes,
                          max_changes=args.max)


def _undo(args, client: wp.WpClient) -> int:
    if bool(args.journal_id) == bool(args.last):
        raise wp.WpError("give exactly one of JOURNAL_ID or --last")
    return wpa.undo(client, root=args.root, journal_id=args.journal_id, last=args.last,
                    send=args.send, yes=args.yes)


def run_cms(args: argparse.Namespace) -> int:
    handlers = {"read": _read, "plan": _plan, "apply": _apply, "undo": _undo}
    try:
        site = wp.parse_site(args.site)
        wp.load_credentials()            # refuse early: missing credentials send nothing
        return handlers[args.wp_command](args, wp.WpClient(site))
    except (wp.WpError, ConfirmError) as exc:
        _err(exc)
        return 2


def add_parsers(sub) -> None:
    cms = sub.add_parser("cms", help="CMS connectors (WordPress): read SEO fields, plan "
                                     "changes from sweep findings, apply them with "
                                     "confirmation, undo")
    csub = cms.add_subparsers(dest="cms_command", required=True)
    wpp_ = csub.add_parser("wordpress", help="WordPress REST API (Application Passwords, "
                                             "HTTPS only; credentials from OMNIRANK_WP_USER "
                                             "and OMNIRANK_WP_APP_PASSWORD)")
    wsub = wpp_.add_subparsers(dest="wp_command", required=True)

    def p(name, help_text):
        parser = wsub.add_parser(name, help=help_text)
        parser.add_argument("--site", required=True, metavar="URL",
                            help="The WordPress site, https only (e.g. https://example.com "
                                 "or https://example.com/blog)")
        return parser

    def typed(parser):
        parser.add_argument("--type", action="append", choices=wp.POST_TYPES,
                            help="Content type to read (repeatable; default: posts and pages)")
        parser.add_argument("--max-items", type=int, default=1000,
                            help=f"Cap per type (default 1000, at most {wp.MAX_ITEMS_HARD})")

    read = p("read", "List posts/pages with their SEO title, description, canonical, robots "
                     "and schema, and the detected SEO plugin (read-only)")
    typed(read)
    read.add_argument("--json", action="store_true")

    plan = p("plan", "Propose changes from a sweep report (mechanical, applicability-safe "
                     "fixes only) and/or a human-authored edits file; writes a plan file, "
                     "never WordPress")
    typed(plan)
    plan.add_argument("--report", metavar="PATH", help="sweep JSON report")
    plan.add_argument("--edits", metavar="PATH",
                      help='JSON {"edits": [{"url"|"type"+"id", "field": "title|'
                           'description|canonical", "value": "..."}]} written by a human')
    plan.add_argument("--out", required=True, metavar="PATH",
                      help="Plan file to create (never overwritten)")

    def writer(parser):
        parser.add_argument("--root", default=".",
                            help="Project root: the journal and action log go in "
                                 "<root>/.omnirank/ (default: .)")
        parser.add_argument("--send", action="store_true",
                            help="Actually send the writes (default: dry run)")
        parser.add_argument("--yes", action="store_true",
                            help="Confirm in advance (the exact requests are still printed)")

    apply = p("apply", "Apply a plan: dry run unless --send; each write is printed, "
                       "confirmed, precondition-checked, journaled and verified")
    apply.add_argument("--plan", required=True, metavar="PATH")
    apply.add_argument("--max", type=int, default=wpa.DEFAULT_MAX,
                       help=f"Refuse plans with more changes than this (default "
                            f"{wpa.DEFAULT_MAX})")
    writer(apply)

    undo = p("undo", "Restore the values a journal recorded, only if they are still exactly "
                     "what OmniRank wrote")
    undo.add_argument("journal_id", nargs="?", metavar="JOURNAL_ID")
    undo.add_argument("--last", action="store_true", help="Undo the latest applied journal")
    writer(undo)
