"""CLI handler for `omnirank connect ga4 ai-referrals` (same conventions as runner_more:
exit 0 done, 1 TRUNCATED, 2 usage/auth/API failure; inputs are validated before any
credential is resolved or request is sent)."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from .. import __version__
from . import ga4, ga4_ai


def run(args, root: Path, make_client: Callable[[Path], ga4.Ga4Client],
        emit: Callable[[object], None]) -> int:
    days = ga4_ai.parse_since(args.since)
    ga4.validate_property_id(args.property)
    referrers = ga4.load_ai_referrers()
    data = ga4_ai.ai_vs_organic(make_client(root), args.property, days, referrers)
    code = 1 if data["truncated"] else 0
    if args.json:
        emit(data)
        return code
    print(f"OmniRank {__version__} — GA4 AI-assistant referrals vs organic search "
          f"{data['property']} {data['startDate']}..{data['endDate']} (read-only Data API)")
    ai, org = data["ai"]["totals"], data["organic"]["totals"]
    print(f"  AI ASSISTANT REFERRALS: at least {ai['sessions']:g} session(s), "
          f"{ai['engagedSessions']:g} engaged, {ai['keyEvents']:g} key event(s)")
    for a in data["ai"]["by_assistant"]:
        print(f"    {a['name']}: at least {a['sessions']:g} session(s), "
              f"{a['engagedSessions']:g} engaged, {a['keyEvents']:g} key event(s)")
    print(f"  Organic Search: {org['sessions']:g} session(s), {org['engagedSessions']:g} "
          f"engaged, {org['keyEvents']:g} key event(s)")
    if data["ai_sessions_per_100_organic"] is not None:
        print(f"  At least {data['ai_sessions_per_100_organic']:g} AI-referred session(s) per "
              "100 Organic Search sessions")
    if data["trend"]:
        for label, part in (("first half", data["trend"]["first_half"]),
                            ("second half", data["trend"]["second_half"])):
            print(f"  {label} {part['start']}..{part['end']}: AI at least "
                  f"{part['ai_sessions']:g}, organic {part['organic_sessions']:g} session(s)")
    if data["skipped_rows"]:
        print(f"  {data['skipped_rows']} row(s) skipped (malformed, unlisted source or a date "
              "outside the window)")
    if data["thresholded"]:
        print("  Google applied thresholding to this report: small numbers may be hidden.")
    if data["truncated"]:
        print(f"  TRUNCATED at {ga4_ai.MAX_ROWS} rows: the totals above are incomplete.")
    print(f"  {data['caveat']}")
    return code


def add_parser(gsub, add_root: Callable) -> None:
    p = gsub.add_parser("ai-referrals", help="AI-assistant referral sessions vs the Organic "
                                             "Search trend (read-only; a LOWER BOUND)")
    add_root(p)
    p.add_argument("--property", required=True, help="GA4 property ID (digits)")
    p.add_argument("--since", default="28d", metavar="Nd",
                   help=f"Days back from yesterday, 1d..{ga4_ai.MAX_DAYS}d (default 28d)")
    p.add_argument("--json", action="store_true")
