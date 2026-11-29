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
