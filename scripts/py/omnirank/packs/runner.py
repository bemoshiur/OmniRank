"""``omnirank pack blog`` / ``omnirank pack product``.

Exit codes: 0 no errors or warnings (advice does not count); 1 findings reported;
2 usage or configuration error (bad path, unusable CSV, invalid --robots-snippet).
Neither command writes a file. Everything is printed to stdout.
"""
from __future__ import annotations

import json
import sys

from ..schema.core import dump_jsonld
from .model import PackError, has_findings
from .textsafe import clean


def _err(message: str) -> None:
    print(f"omnirank: {message}", file=sys.stderr)


def _finding_lines(findings) -> list[str]:
    lines = []
    for f in findings:
        where = f"  {f.location}" if f.location else ""
        lines.append(f"  [{f.severity}] {f.evidence} {f.id}{where}")
        lines.append(f"      {f.message}")
    return lines


def _counts(findings) -> str:
    n = {s: sum(1 for f in findings if f.severity == s) for s in ("error", "warning", "advice")}
    return f"{n['error']} error(s), {n['warning']} warning(s), {n['advice']} advice"


def run_blog_pack(args) -> int:
    from .blog import run_blog

    try:
        rep = run_blog(args.root, gsc_csv=args.gsc_csv, gsc_prev_csv=args.gsc_prev_csv,
                       use_git=not args.no_git)
    except PackError as exc:
        _err(str(exc))
        return 2
    if args.json:
        print(json.dumps(rep.to_dict(), indent=2, ensure_ascii=False))
        return 1 if has_findings(rep.findings) else 0
    drafts = sum(1 for p in rep.posts if p["draft"])
    unparsed = sum(1 for p in rep.posts if p["status"] != "ok")
    out = [f"omnirank pack blog: {rep.root}",
           (f"  {len(rep.posts)} post(s) ({drafts} draft, {unparsed} unparsed); reads "
            "files, writes nothing"),
           f"  findings: {_counts(rep.findings)}"]
    out += _finding_lines(rep.findings)
    if rep.clusters:
        out.append("  topic clusters (tag, hub, spokes):")
        for c in rep.clusters:
            out.append(f"    {c['tag']}: hub {c['hub']} <- {', '.join(c['spokes'][:8])}"
                       + (" ..." if len(c["spokes"]) > 8 else ""))
    if rep.link_suggestions:
        out.append(f"  internal-link suggestions ({len(rep.link_suggestions)}; first 20, "
                   "[guideline]):")
        for s in rep.link_suggestions[:20]:
            anchor = f" anchor {s['anchor']!r}" if s["anchor"] else " (no anchor text on the page)"
            out.append(f"    {s['from']} -> {s['to']}  via {', '.join(s['via_tags'])};{anchor}")
    if rep.gsc:
        out.append(f"  Search Console: {len(rep.gsc.get('cannibalization') or [])} "
                   "cannibalization candidate(s), "
                   f"{len((rep.gsc.get('decay') or {}).get('decayed', []))} decayed page(s)")
    for n in rep.notes:
        out.append(f"  note: {n}")
    print("\n".join(out))
    return 1 if has_findings(rep.findings) else 0


def parse_choices(pairs: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise PackError(f"--robots-snippet expects CATEGORY=allow|block, got {pair!r}")
        cat, _, choice = pair.partition("=")
        out[cat.strip()] = choice.strip()
    return out


def run_product_pack(args) -> int:
    from .product import run_product

    try:
        choices = parse_choices(args.robots_snippet)
        rep = run_product(args.root, choices=choices, llms_preview=args.llms_preview)
    except PackError as exc:
        _err(str(exc))
        return 2
    if args.json:
        print(json.dumps(rep.to_dict(), indent=2, ensure_ascii=False))
        return 1 if has_findings(rep.findings) else 0
    s = rep.schema
    out = [f"omnirank pack product: {rep.root}", "  reads files, writes nothing"]
    graph = s["jsonld"]["@graph"]
    out.append("")
    out.append("SoftwareApplication JSON-LD (every value comes from a project file; sources "
               "listed below)" if graph else "SoftwareApplication JSON-LD: not generated")
    if graph:
        out.append(dump_jsonld(s["jsonld"]))
        out.append("  sources:")
        out += [f"    {k} <- {v}" for k, v in s["sources"].items()]
    required = [g for g in s["omitted"] if g["required"]]
    out.append(f"  omitted {len(s['omitted'])} propert(ies) with no real source "
               f"({len(required)} required); nothing was invented:")
    out += [f"    {g['property']}: {g['reason']}" for g in s["omitted"]
            if "no value found" not in g["reason"]]
    absent = [g["property"].split(".", 1)[-1] for g in s["omitted"]
              if "no value found" in g["reason"]]
    if absent:
        out.append("    not stated in any project file: " + ", ".join(absent))
    if s.get("validation"):
        v = s["validation"]
        out.append(f"  validation: {'valid' if v['valid'] else 'INVALID'}; "
                   f"{len(v['notEligible'])} eligibility note(s) (tables dated "
                   f"{v['eligibilityCheckedOn']}; no rich result is promised)")
    out += [f"  note: {n}" for n in s["notes"]]
    out.append("")
    out.append(f"findings: {_counts(rep.findings)}")
    out += _finding_lines(rep.findings)
    cr = rep.crawlers
    out += ["", "AI crawler policy (training vs search vs user-triggered fetch)",
            f"  {cr['disclaimer']}",
            f"  crawler table: {cr['table_note']}"]
    for c in cr["categories"]:
        out.append(f"  {c['id']}: {c['label']} ({c['what']})")
        out.append(f"      If allowed: {c['if_allowed']}")
        out.append(f"      If blocked: {c['if_blocked']}")
        out.append(f"      Caveats: {c['caveats']}")
        for t in c["tokens"]:
            out.append(f"      - {t['token']} ({t['vendor']}; {t['marker']}): {t['state']}")
    if rep.snippet:
        out += ["", "robots.txt snippet from your choices (stdout only; nothing was written):",
                rep.snippet]
    if rep.llms_preview:
        out += ["", "llms.txt preview ([experimental], not a ranking or citation lever; stdout only):", rep.llms_preview_notice, "",
                rep.llms_preview]
    out += [f"  note: {n}" for n in rep.notes]
    print("\n".join(out))
    return 1 if has_findings(rep.findings) else 0


# --- backlink import, entity footprint and local SEO packs (slice 5, "local") ---------------------


def add_local_parsers(sub, pack_sub) -> None:
    """Register ``backlinks import`` (top level) and ``pack entity`` / ``pack local``."""
    bl = sub.add_parser(
        "backlinks", help="Summarise a link export you already have (GSC, Bing, Ahrefs "
                          "Webmaster Tools, CSV). No link index, no network, writes nothing.")
    bl_sub = bl.add_subparsers(dest="backlinks_command", required=True)
    imp = bl_sub.add_parser("import", help="Import and summarise a link export file")
    imp.add_argument("file", help="CSV export (UTF-8 or UTF-16; comma, semicolon or tab)")
    imp.add_argument("--format", default="auto",
                     choices=["auto", "gsc", "bing", "ahrefs-wmt", "csv"],
                     help="Input format (default: detect from the header)")
    imp.add_argument("--brand", metavar="TEXT",
                     help="Brand word for anchor classification (default: derived from the "
                          "most-linked target domain)")
    imp.add_argument("--top", type=int, default=20, help="Rows per table (default 20)")
    imp.add_argument("--json", action="store_true", help="Emit the summary as JSON")
    imp.add_argument("--anchors-csv", action="store_true",
                     help="Print only the anchor table as CSV (formula-injection safe)")
    ent = pack_sub.add_parser(
        "entity", help="Entity-footprint checklist: sameAs coverage, name/description "
                       "consistency, manual presence steps, outreach starting list")
    ent.add_argument("--root", default=".", help="Site/project directory (default: .)")
    ent.add_argument("--backlinks", metavar="FILE",
                     help="A link export; adds an outreach starting list grouped by TLD")
    ent.add_argument("--backlinks-format", default="auto",
                     choices=["auto", "gsc", "bing", "ahrefs-wmt", "csv"])
    ent.add_argument("--outreach-csv", action="store_true",
                     help="Print only the outreach starting list as CSV (needs --backlinks)")
    ent.add_argument("--json", action="store_true", help="Emit the report as JSON")
    loc = pack_sub.add_parser(
        "local", help="Local SEO: NAP consistency, LocalBusiness markup from real NAP data, "
                      "hours, review-markup safety, manual Google Business Profile checklist")
    loc.add_argument("--root", default=".", help="Site/project directory (default: .)")
    loc.add_argument("--json", action="store_true", help="Emit the report as JSON")


def _bl_text(s: dict, path: str) -> str:
    out = [f"omnirank backlinks import: {path}",
           (f"  format {s['format']}; {s['links']} link(s) from {s['rows']} row(s); "
            "no own link index, nothing fetched, nothing written")]
    if s["referringDomains"]:
        rd = s["referringDomains"]
        out.append(f"  referring domains: {rd['count']}")
        for d in rd["top"]:
            pages = f", {d['pages']} page(s)" if d["pages"] else ""
            out.append(f"    {clean(d['domain'])}  {d['links']} link(s){pages}")
    if s["topLinkedPages"]:
        out.append("  top linked pages:")
        out += [f"    {clean(p['page'])}  {p['links']}" for p in s["topLinkedPages"]]
    if s["anchors"]:
        a = s["anchors"]
        out.append(f"  anchor text ({a['total']} link(s); classes are [experimental] "
                   "heuristics):")
        out.append("    " + ", ".join(f"{k} {v}" for k, v in a["classes"].items()))
        for x in a["top"]:
            label = x["anchor"] or "(empty)"
            out.append(f"    {clean(label)}  {x['links']} ({x['share']:.0%}, {x['class']})")
    if s["rel"]:
        r = s["rel"]
        out.append(f"  link attributes: nofollow {r['nofollow']}, ugc {r['ugc']}, sponsored "
                   f"{r['sponsored']}, none of these {r['followed']}, unreadable {r['unknown']}")
    if s["riskyAnchors"]:
        out.append("  anchors to look at ([experimental] heuristic; not a verdict, no action "
                   "implied):")
        for r in s["riskyAnchors"]:
            out.append(f"    {clean(r['anchor'])}  {r['links']} link(s): {r['reason']} "
                       f"{r['evidence']}")
    out += [f"  note: {n}" for n in s["notes"]]
    out.append("  note: BYOK Ahrefs/Semrush API import is not built; export a CSV from the "
               "tool instead.")
    return "\n".join(out)


def run_backlinks(args) -> int:
    from . import backlinks as bl

    try:
        res = bl.import_links(args.file, args.format)
        s = bl.summarise(res, top=max(1, args.top), brand=args.brand)
    except PackError as exc:
        _err(str(exc))
        return 2
    s.pop("_allDomains", None)
    if args.anchors_csv:
        print(bl.anchors_csv(s), end="")
        return 0
    if args.json:
        print(json.dumps(s, indent=2, ensure_ascii=False))
    else:
        print(_bl_text(s, clean(args.file)))
    return 0


def run_entity_pack(args) -> int:
    from .entity import run_entity

    try:
        rep = run_entity(args.root, backlinks=args.backlinks,
                         backlinks_format=args.backlinks_format)
    except PackError as exc:
        _err(str(exc))
        return 2
    if args.outreach_csv:
        if not args.backlinks:
            _err("--outreach-csv needs --backlinks FILE")
            return 2
        print(rep.outreach_csv(), end="")
        return 0
    if args.json:
        print(json.dumps(rep.to_dict(), indent=2, ensure_ascii=False))
        return 1 if has_findings(rep.findings) else 0
    print(rep.to_text())
    return 1 if has_findings(rep.findings) else 0


def run_local_pack(args) -> int:
    from .local import run_local

    try:
        rep = run_local(args.root)
    except PackError as exc:
        _err(str(exc))
        return 2
    if args.json:
        print(json.dumps(rep.to_dict(), indent=2, ensure_ascii=False))
        return 1 if has_findings(rep.findings) else 0
    print(rep.to_text())
    return 1 if has_findings(rep.findings) else 0
