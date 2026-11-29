from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from . import __version__
from .audit import audit_site, default_config
from .config import Config, ConfigError, load_config
from .fixes import GENERATORS, FixOutcome, generate
from .framework import Detection, detect
from .locator import blast_radius, locate
from .report import Report

SEVERITY_MARK = {"error": "FAIL", "warning": "WARN", "info": "INFO"}
SEVERITY_RANK = {"error": 0, "warning": 1, "info": 2}
SEVERITY_SECTION = {"error": "ERRORS", "warning": "WARNINGS", "info": "INFO"}
MAX_EXAMPLE_URLS = 3

WRITE_UNAVAILABLE = (
    "omnirank fix has no --write path. This release locates findings and prints "
    "the diff it would apply; it writes nothing. Writing ships once the locator "
    "has been proven against real repositories and the write guarantees in "
    "docs/research/2026-08-04-automation-architecture.md section 2.5 are "
    "implemented and tested -- not on a release number. Shipping --write as a "
    "no-op, or before those guarantees exist, would be worse than not shipping it."
    " To write fixes, use `omnirank apply --write` (see docs/apply.md); "
    "prescribe stays preview-only."
)
NOTHING_WRITTEN = "This release writes nothing; --write is not available."


def _group_findings(findings: list) -> list[dict]:
    """Collapse findings that share an id into one group.

    Grouping is by ``id`` (never by ``gate`` — several ids can share a gate
    but mean different things). ``expected`` and ``fix`` are identical across
    every finding in a group, so the first occurrence is kept as the
    representative value.
    """
    groups: dict[str, dict] = {}
    order: list[str] = []
    for f in findings:
        g = groups.get(f.id)
        if g is None:
            g = {"id": f.id, "severity": f.severity, "expected": f.expected,
                 "fix": f.fix, "urls": []}
            groups[f.id] = g
            order.append(f.id)
        g["urls"].append(f.url)
    ordered = [groups[i] for i in order]
    ordered.sort(key=lambda g: (SEVERITY_RANK.get(g["severity"], 99), -len(g["urls"])))
    return ordered


def _format_group(g: dict) -> list[str]:
    urls = g["urls"]
    examples = urls[:MAX_EXAMPLE_URLS]
    remainder = len(urls) - len(examples)
    example_line = "        e.g. " + ", ".join(examples)
    if remainder > 0:
        example_line += f", …and {remainder} more"
    return [
        f"  [{len(urls)}×] {g['id']} — expected: {g['expected']}",
        f"        fix: {g['fix']}",
        example_line,
    ]


def _group_not_evaluated(entries: list) -> list[dict]:
    """Collapse notEvaluated entries that share a target (url or site) and reason.

    A page that could not be fetched flags several gates (seo, aeo, perf) at once —
    without grouping, that would print as three near-identical lines instead of one.
    """
    groups: dict[tuple[str | None, str], dict] = {}
    order: list[tuple[str | None, str]] = []
    for e in entries:
        target = e.url if e.url is not None else e.site
        key = (target, e.reason)
        g = groups.get(key)
        if g is None:
            g = {"target": target, "reason": e.reason, "gates": []}
            groups[key] = g
            order.append(key)
        g["gates"].append(e.gate)
    return [groups[k] for k in order]


def _format_not_evaluated(report: Report) -> list[str]:
    """A short "what could not be checked" section — a silent gate is the one
    thing this tool must never produce, so it must be visible in the console
    summary, not only in the JSON report.
    """
    if not report.not_evaluated:
        return []
    groups = _group_not_evaluated(report.not_evaluated)
    lines = [
        "",
        (f"  NOT EVALUATED ({len(report.not_evaluated)} gate(s) across "
         f"{len(groups)} target(s) — see the JSON report for the reason enum)"),
    ]
    for g in groups:
        gates = ", ".join(sorted(set(g["gates"])))
        lines.append(f"    {gates} — {g['target']}  [{g['reason']}]")
    return lines


def _summarise(report: Report, fail_on: list[str], *,
                detail: bool = False, top: int | None = None) -> str:
    score = report.score()
    lines = [
        f"OmniRank {__version__} — {report.site}",
        f"  overall {score['overall']}/100  "
        + "  ".join(f"{k} {v}" for k, v in sorted(score.items()) if k != "overall"),
    ]

    if detail:
        lines.append(f"  {report.urls_checked} URLs checked, {len(report.findings)} findings")
        for f in report.findings[:25]:
            lines.append(f"  [{SEVERITY_MARK[f.severity]}] {f.id}  {f.url}")
            lines.append(f"         observed: {f.observed}")
            lines.append(f"         fix: {f.fix}")
        if len(report.findings) > 25:
            lines.append(f"  ... {len(report.findings) - 25} more findings in the JSON report")
    else:
        groups = _group_findings(report.findings)
        summary = f"  {report.urls_checked} URLs checked · {len(report.findings)} findings"
        if groups:
            summary += f" in {len(groups)} groups"
        lines.append(summary)

        shown = groups[:top] if top is not None else groups
        current_section: str | None = None
        for g in shown:
            section = SEVERITY_SECTION.get(g["severity"], "OTHER")
            if section != current_section:
                lines.append("")
                lines.append(f"  {section}")
                current_section = section
            lines.extend(_format_group(g))

        hidden = len(groups) - len(shown)
        if hidden > 0:
            lines.append("")
            lines.append(f"  …and {hidden} more groups in the JSON report")

    lines.extend(_format_not_evaluated(report))

    if report.crawler_policy is not None:
        from . import crawlers

        analysis = {"robots_present": report.crawler_policy["robotsTxtPresent"],
                    "truncated": report.crawler_policy["truncated"],
                    "truncated_by": report.crawler_policy.get("truncatedBy"),
                    "unparseable": report.crawler_policy.get("notEvaluatedReason"),
                    "categories": [], "reference": []}
        for c in report.crawler_policy["categories"]:
            toks = [{"token": t["token"], "marker": (f"verified {t['checkedOn']}"
                                                     if t["verified"] else "UNVERIFIED")}
                    for t in c["tokens"]]
            analysis["categories"].append({"id": c["id"], "state": c["state"], "tokens": toks})
        analysis["reference"] = [
            {"token": t["token"], "marker": (f"verified {t['checkedOn']}" if t["verified"]
                                             else "UNVERIFIED")}
            for t in report.crawler_policy["reference"]]
        lines.append("")
        lines.extend("  " + ln if i else ln for i, ln in enumerate(
            crawlers.format_text(analysis, report.crawler_policy["configured"])))

    if fail_on:
        lines.append(f"  failOn gates: {', '.join(fail_on)}")
    return "\n".join(lines)


def fix_plan(config: Config, root: str) -> tuple[Detection, list[FixOutcome]]:
    """Audit, locate, and generate a diff per mechanical finding. Writes nothing.

    Only MECHANICAL findings are even considered: every other tier ceilings at
    unsafe or display-only, so calling a generator for one could not produce an
    applicable fix and would only add noise to the skip list.
    """
    report = audit_site(config)
    detection = detect(root)
    outcomes: list[FixOutcome] = []
    for finding in report.findings:
        if finding.fix_tier != "mechanical":
            continue
        location = locate(finding.url, detection=detection, root=root)
        outcomes.append(generate(
            finding, location, root=root,
            routes_served=blast_radius(location, detection=detection, root=root),
            findings=report.findings))
    return detection, outcomes


def _group_skipped(outcomes: list[FixOutcome]) -> list[dict]:
    """Collapse NOT-FIXED outcomes that share an identical reason into one group.

    audit's console summary solved the identical problem in v0.2.1 (see
    `_group_findings` above): a real run against a large site can print the
    same reason string dozens of times, once per URL, which reads as noise --
    a danluu.com-sized run printed 293 lines, 142 of them one repeated reason.
    """
    groups: dict[str, dict] = {}
    order: list[str] = []
    for o in outcomes:
        g = groups.get(o.reason)
        if g is None:
            g = {"reason": o.reason, "outcomes": []}
            groups[o.reason] = g
            order.append(o.reason)
        g["outcomes"].append(o)
    ordered = [groups[key] for key in order]
    ordered.sort(key=lambda g: -len(g["outcomes"]))
    return ordered


def _format_skipped_group(g: dict) -> list[str]:
    entries = g["outcomes"]
    examples = entries[:MAX_EXAMPLE_URLS]
    remainder = len(entries) - len(examples)
    example_line = "        e.g. " + ", ".join(
        f"{o.finding_id} {o.url}" for o in examples)
    if remainder > 0:
        example_line += f", …and {remainder} more"
    return [f"  [{len(entries)}×] {g['reason']}", example_line]


def _format_fix(detection: Detection, outcomes: list[FixOutcome], *,
                top: int | None = None) -> str:
    fixed = [o for o in outcomes if o.fixed]
    skipped = [o for o in outcomes if not o.fixed]
    lines = [
        f"OmniRank {__version__} — fix preview (writes nothing)",
        (f"  framework: {detection.framework} (confidence {detection.confidence}; "
         f"evidence: {', '.join(detection.evidence)})"),
        f"  {len(fixed)} diff(s) ready · {len(skipped)} finding(s) not fixable here",
    ]
    for outcome in fixed:
        lines.append("")
        lines.append(outcome.diff.rstrip("\n"))
    if skipped:
        groups = _group_skipped(skipped)
        lines.append("")
        lines.append(f"  NOT FIXED ({len(skipped)} finding(s) in {len(groups)} group(s))")
        shown = groups[:top] if top is not None else groups
        for g in shown:
            lines.extend(_format_skipped_group(g))
        hidden = len(groups) - len(shown)
        if hidden > 0:
            lines.append("")
            lines.append(f"  …and {hidden} more groups in the JSON report")
    lines.append("")
    lines.append(f"  {NOTHING_WRITTEN}")
    return "\n".join(lines)


def _fix_json(config: Config, detection: Detection,
              outcomes: list[FixOutcome]) -> dict:
    return {
        "tool": {"name": "omnirank", "version": __version__},
        "site": config.site_url,
        "framework": {
            "name": detection.framework,
            "confidence": detection.confidence,
            "evidence": list(detection.evidence),
        },
        # Machine-readable proof, not prose: this release wrote no files.
        "wrote": [],
        "fixes": [o.to_dict() for o in outcomes if o.fixed],
        "skipped": [o.to_dict() for o in outcomes if not o.fixed],
    }


def _run_apply(args: argparse.Namespace, config: Config) -> int:
    """`omnirank apply`: dry run by default, journaled write behind --write.

    Exit 0: nothing outstanding (everything writable was written, or there was
    nothing to write). Exit 1: work left undone -- a dry run with a diff, a
    write that was refused or aborted, or any fix the engine refused or
    deferred (dirty file, unsafe path, ambiguity, overlap). Exit 2: usage or
    config error, a page that could not be fetched (the audit is incomplete) with
    nothing else to write, or a failure after files were written. Exit 130:
    interrupted.
    """
    from .apply import engine

    root = Path(args.root)
    if not root.is_dir():
        print(f"omnirank: --root {args.root} is not a directory", file=sys.stderr)
        return 2
    refusal = engine.preflight(root, force=args.force)
    if args.write and refusal is not None:
        print(f"omnirank: {refusal}", file=sys.stderr)
        return 1

    audited: list = []

    def audit(cfg):
        report = audit_site(cfg)
        audited.append(report)
        return report

    detection, candidates = engine.plan(
        config, args.root, audit=audit, only=args.only,
        allow_inferred=args.allow_inferred)
    unreachable = sorted({f.url for r in audited for f in r.findings
                          if f.id == "seo.page.unreachable" and f.url})
    decision = engine.decide(root, candidates, force=args.force,
                             allow_inferred=args.allow_inferred)
    blocked = any(skip.blocked for skip in decision.skipped)
    mode = "write" if args.write else "dry run: writes nothing; pass --write to apply"
    lines = [
        f"OmniRank {__version__} — apply ({mode})",
        (f"  framework: {detection.framework} (confidence {detection.confidence}; "
         f"evidence: {', '.join(detection.evidence)})"),
        (f"  {len(decision.changes)} file(s) to change · "
         f"{len(decision.skipped)} finding(s) skipped"),
    ]
    for change in decision.changes:
        lines.append("")
        lines.append(change.diff.rstrip("\n"))
    if decision.skipped:
        groups = _group_skipped(decision.skipped)
        lines.append("")
        lines.append(f"  SKIPPED ({len(decision.skipped)} finding(s) in "
                     f"{len(groups)} group(s))")
        for group in groups:
            lines.extend(_format_skipped_group(group))
    lines.append("")
    if unreachable:
        shown = ", ".join(unreachable[:5]) + (" ..." if len(unreachable) > 5 else "")
        lines.append(f"  note: {len(unreachable)} page(s) could not be fetched, so they were "
                     f"not audited and nothing was planned for them: {shown}")
    targets = [change.path for change in decision.changes] + [
        skip.path for skip in decision.skipped if skip.path]
    if engine.dirty_elsewhere(root, targets):
        lines.append("  note: the working tree has uncommitted changes elsewhere; "
                     "apply leaves them alone")

    if not decision.changes:
        if unreachable:
            lines.append("  Nothing to write, but the audit is incomplete: it is not a clean "
                         "result.")
            print("\n".join(lines))
            return 2
        lines.append("  Nothing to write.")
        print("\n".join(lines))
        return 1 if blocked else 0
    if not args.write:
        if refusal is not None:
            lines.append(f"  note: --write would be {refusal}")
        lines.append("  Dry run: nothing was written. Re-run with --write to apply.")
        print("\n".join(lines))
        return 1

    print("\n".join(lines))
    undo_hint = f"omnirank undo --last --root {args.root}"
    try:
        result = engine.write(root, decision.changes, site=config.site_url,
                              force=args.force)
    except engine.ApplyAborted as exc:
        print(f"omnirank: apply aborted: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt as exc:
        print(f"omnirank: {_interrupted_message(exc, 'apply', args.root)}",
              file=sys.stderr)
        return 130
    except OSError as exc:
        print(f"omnirank: apply failed after writing files ({exc}); the journal was "
              f"left pending. Check the files, and run `{undo_hint}` to restore "
              "them.", file=sys.stderr)
        return 2
    by_path = {change.path: change for change in decision.changes}
    for rel in result.files:
        ids = ", ".join(fid for fid, _ in by_path[rel].fixes)
        print(f"  wrote {rel} ({ids})")
    for note in result.notes:
        print(f"  {note}")
    print(f"  journal: {result.journal_path}")
    print(f"  undo: omnirank undo {result.journal_id} --root {args.root}")
    print("  Applied is not verified: rebuild/deploy, then re-run `omnirank sweep` "
          "to confirm the rendered page.")
    return 1 if blocked else 0


def _interrupted_message(exc: BaseException, action: str, root: str) -> str:
    """What Ctrl-C actually left on disk -- never claims a rollback that did
    not happen. `exc` is an `apply.engine.Interrupted` when the engine knew the
    state; a bare KeyboardInterrupt means no file was touched yet."""
    state = getattr(exc, "state", "nothing")
    journal_id = getattr(exc, "journal_id", None)
    detail = getattr(exc, "detail", "")
    again = f"omnirank undo {journal_id} --root {root}" if journal_id \
        else f"omnirank undo --last --root {root}"
    if state == "rolled-back":
        note = f" ({detail.strip()})" if detail else ""
        return ("interrupted; every file already replaced was rolled back and "
                f"verified, so nothing changed.{note}")
    if state == "partial":
        return (f"interrupted, and the rollback did not complete ({detail}). Some "
                f"files may still be changed; run `{again}`.")
    if state == "written":
        if action == "undo":
            return (f"interrupted after every file was restored; the journal may not "
                    f"say so yet. Run `{again}` to update it.")
        return (f"interrupted after every file was written (journal {journal_id}); "
                f"undo with `{again}`.")
    if action == "undo":
        return "interrupted before any file was restored; nothing changed."
    return "interrupted before any file was replaced; nothing was written."


def _run_undo(args: argparse.Namespace) -> int:
    from .apply import engine

    if (args.journal_id is None) == (not args.last):
        print("omnirank: undo needs exactly one of --last or a JOURNAL_ID",
              file=sys.stderr)
        return 2
    root = Path(args.root)
    if not root.is_dir():
        print(f"omnirank: --root {args.root} is not a directory", file=sys.stderr)
        return 2
    try:
        result = engine.undo(root, args.journal_id, last=args.last, force=args.force)
    except engine.UndoRefused as exc:
        print(f"omnirank: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt as exc:
        print(f"omnirank: {_interrupted_message(exc, 'undo', args.root)}",
              file=sys.stderr)
        return 130
    except engine.UndoIncomplete as exc:
        restored = "; ".join(f"restored {rel}" for rel in exc.restored) or "no file changed"
        print(f"omnirank: undo {restored}, but the journal could not be marked undone "
              f"({exc.error}). Running `omnirank undo --last --root {args.root}` again "
              "finds the files already restored and updates the journal.",
              file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"omnirank: undo failed ({exc}); nothing was restored. Fix the cause "
              f"and run `omnirank undo --last --root {args.root}` again.",
              file=sys.stderr)
        return 2
    print(f"OmniRank {__version__} — undo {result.journal_id}")
    for rel in result.restored:
        print(f"  restored {rel}")
    for rel in result.already:
        print(f"  {rel} already matches its pre-apply content")
    return 0


DEPRECATED_ALIASES = {"audit": "sweep", "fix": "prescribe"}


def _write_text(path: str, text: str) -> None:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")


def _add_sweep_args(audit: argparse.ArgumentParser) -> None:
    audit.add_argument("url", nargs="?", help="Site root. Omit when using --config.")
    audit.add_argument("--config", help="Path to omnirank.config.json")
    audit.add_argument("--out", help="Report path (default .omnirank/reports/<date>-audit.json)")
    audit.add_argument("--fail-on", nargs="*", default=None,
                       help="Gate ids that force exit code 1. Overrides config.")
    audit.add_argument("--detail", action="store_true",
                       help="Print every finding individually instead of the grouped "
                            "summary (capped at 25, same as before v0.2.1).")
    audit.add_argument("--top", type=int, default=None,
                       help="Limit the grouped summary to the top N groups "
                            "(default: all). Ignored with --detail.")
    audit.add_argument("--sarif", metavar="PATH", default=None,
                       help="Also write the report as SARIF 2.1.0 to PATH.")
    audit.add_argument("--junit", metavar="PATH", default=None,
                       help="Also write the report as JUnit XML to PATH.")
    audit.add_argument("--crawler-snippet", action="store_true",
                       help="Print a robots.txt snippet for the `crawlerPolicy` choices in "
                            "your config to stdout. Never writes a file; robots.txt is "
                            "advisory.")


def _add_prescribe_args(fix: argparse.ArgumentParser) -> None:
    fix.add_argument("url", nargs="?", help="Site root. Omit when using --config.")
    fix.add_argument("--config", help="Path to omnirank.config.json")
    fix.add_argument("--root", default=".",
                     help="Repository root to locate findings in (default: .)")
    fix.add_argument("--json", action="store_true",
                     help="Emit the fix plan as JSON instead of a unified diff")
    fix.add_argument("--top", type=int, default=None,
                     help="Limit the grouped NOT FIXED summary to the top N "
                          "groups (default: all). Ignored with --json.")
    fix.add_argument("--write", action="store_true",
                     help="Not available: exits 2 with an explanation. This "
                          "release previews diffs and modifies nothing.")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="omnirank")
    parser.add_argument("--version", action="version", version=f"omnirank {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    # sweep/prescribe are the primary names; audit/fix stay as deprecated aliases
    # that share the same arguments (registered once, by the helpers below).
    _add_sweep_args(sub.add_parser(
        "sweep", help="Score a site across SEO/AEO/GEO gates"))
    _add_sweep_args(sub.add_parser("audit", help='Deprecated alias of "sweep"'))

    # [experimental] llms.txt / llms-full.txt are not a ranking or citation lever
    geo = sub.add_parser("geo", help="Generate [experimental] llms.txt / llms-full.txt "
                                     "and facts.json")
    geo.add_argument("url", nargs="?", help="Site root. Omit when using --config.")
    geo.add_argument("--config", help="Path to omnirank.config.json")
    geo.add_argument("--out", default="public", help="Output directory (default: public)")

    _add_prescribe_args(sub.add_parser(
        "prescribe", help="Show the diffs OmniRank could apply. Writes nothing."))
    _add_prescribe_args(sub.add_parser("fix", help='Deprecated alias of "prescribe"'))

    apply = sub.add_parser(
        "apply", help="Write the fixes prescribe previews. Dry run unless --write.")
    apply.add_argument("url", nargs="?", help="Site root. Omit when using --config.")
    apply.add_argument("--config", help="Path to omnirank.config.json")
    apply.add_argument("--root", default=".",
                       help="Project root to locate and edit files in (default: .)")
    apply.add_argument("--only", nargs="+", action="extend", metavar="ID",
                       help="Only apply fixes for these finding ids "
                            "(e.g. seo.canonical.missing)")
    apply.add_argument("--write", action="store_true",
                       help="Write the changes (journaled; undo with `omnirank undo`). "
                            "Without it, apply prints the diff and writes nothing.")
    apply.add_argument("--allow-inferred", action="store_true",
                       help="Also write fixes whose file was located with "
                            "`inferred` (not `exact`) confidence")
    apply.add_argument("--force", action="store_true",
                       help="Write files with uncommitted changes, and write in a "
                            "project that is not a git repository")

    undo = sub.add_parser(
        "undo", help="Restore the files an `apply --write` changed, from its journal")
    which = undo.add_mutually_exclusive_group()
    which.add_argument("journal_id", nargs="?", metavar="JOURNAL_ID",
                       help="The journal to undo (a file name under .omnirank/journal)")
    which.add_argument("--last", action="store_true",
                       help="Undo the most recent apply that is still applied")
    undo.add_argument("--root", default=".", help="Project root (default: .)")
    undo.add_argument("--force", action="store_true",
                      help="Restore even files edited since apply wrote them, "
                           "discarding those edits")

    schema = sub.add_parser(
        "schema", help="Generate and validate Schema.org JSON-LD. Writes nothing.")
    schema_sub = schema.add_subparsers(dest="schema_command", required=True)
    gen = schema_sub.add_parser(
        "generate", help="Build JSON-LD for a page from real sources; gaps are listed, never filled")
    gen.add_argument("type", help='A type from "omnirank schema list", for example Article, '
                                  "Product, LocalBusiness, Event, FAQPage or Recipe")
    src = gen.add_mutually_exclusive_group()
    src.add_argument("--page", metavar="URL", help="Fetch this page and read its HTML")
    src.add_argument("--file", metavar="PATH",
                     help="Read a local HTML file, or a markdown file's frontmatter")
    gen.add_argument("--config", help="Path to omnirank.config.json (site facts)")
    gen.add_argument("--data", metavar="PATH",
                     help="JSON file with real records for catalog types (prices, events, "
                          "jobs, reviews); every value is still gated")
    gen.add_argument("--json", action="store_true",
                     help="Emit {jsonld, omitted, sources, script, notes, evidence} as JSON")
    lst = schema_sub.add_parser(
        "list", help="List every type the generator supports, with evidence tag and "
                     "eligibility status")
    lst.add_argument("--json", action="store_true", help="Emit the catalog as JSON")
    val = schema_sub.add_parser(
        "validate", help="Check JSON-LD in a file (.json/.html) or URL")
    val.add_argument("target", metavar="PATH|URL")
    val.add_argument("--json", action="store_true", help="Emit the report as JSON")

    aeo = sub.add_parser(
        "aeo", help="Check a page against the 12 on-page AEO rules and propose sourced "
                    "diffs. Writes nothing.")
    aeo.add_argument("url", nargs="?", help="Page URL to fetch (or use --file)")
    aeo.add_argument("--file", metavar="PATH", help="Local HTML file to check")
    aeo.add_argument("--root", default=None,
                     help="Project root: findings then name the source file and line "
                          "(locator), and diffs are built against it")
    aeo.add_argument("--json", action="store_true",
                     help="Emit {target, intent, entity, findings, diff, ...} as JSON")
    pack = sub.add_parser(
        "pack", help="Read-only blog and AI-product packs. Write nothing.")
    pack_sub = pack.add_subparsers(dest="pack_command", required=True)
    blog = pack_sub.add_parser(
        "blog", help="Check a blog content directory: frontmatter, dates, links, feeds, "
                     "images, archives, refresh warnings, optional Search Console CSV")
    blog.add_argument("--root", default=".", help="Content directory (default: .)")
    blog.add_argument("--gsc-csv", metavar="PATH",
                      help="Search Console export (needs Clicks plus Query and/or Page "
                           "columns) for cannibalization and decay")
    blog.add_argument("--gsc-prev-csv", metavar="PATH",
                      help="An earlier export of the same kind, to compare clicks (decay)")
    blog.add_argument("--no-git", action="store_true",
                      help="Do not consult git history (skips the refresh check)")
    blog.add_argument("--json", action="store_true", help="Emit the report as JSON")
    prod = pack_sub.add_parser(
        "product", help="Check an AI/software product repo: SoftwareApplication markup from "
                        "the manifest, docs health, agent discovery, trust pages, AI-crawler "
                        "policy")
    prod.add_argument("--root", default=".", help="Project root (default: .)")
    prod.add_argument("--robots-snippet", nargs="+", metavar="CATEGORY=allow|block",
                      help="Print a robots.txt snippet to stdout for the categories you "
                           "choose (training, search, user); never written to a file")
    prod.add_argument("--llms-preview", action="store_true",
                      # [experimental] llms.txt: not a ranking or citation lever
                      help="Print an llms.txt preview to stdout ([experimental]; never "
                           "written to a file)")
    prod.add_argument("--json", action="store_true", help="Emit the report as JSON")

    from .connect.runner import add_parsers as add_connect_parsers
    add_connect_parsers(sub)
    from .track.runner import add_parsers as add_track_parsers
    add_track_parsers(sub)
    from .keywords.runner import add_parsers as add_keywords_parsers
    add_keywords_parsers(sub)
    from .mcp_server import add_parser as add_mcp_parser
    add_mcp_parser(sub)
    from .brief.runner import add_parser as add_brief_parser
    add_brief_parser(sub)
    from .logs.runner import add_parser as add_logs_parser
    add_logs_parser(sub)
    from .packs.runner import add_local_parsers
    add_local_parsers(sub, pack_sub)
    from .report_cmd.runner import add_parsers as add_report_parsers
    add_report_parsers(sub)
    from .cms.runner import add_parsers as add_cms_parsers
    add_cms_parsers(sub)
    from .scanner.cli import add_parser as add_scanner_parser
    add_scanner_parser(sub)
    from .crawl.runner import add_parser as add_crawl_parser
    add_crawl_parser(sub)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    # One dispatch path: normalise the deprecated names to the primary ones. The
    # notice goes to stderr first, so stdout and the exit code are untouched.
    if args.command in DEPRECATED_ALIASES:
        new = DEPRECATED_ALIASES[args.command]
        print(f'omnirank: "{args.command}" is now "{new}"; '
              "the old name still works for one more release.", file=sys.stderr)
        args.command = new

    if args.command == "schema":
        from .schema.runner import run_generate, run_list, run_validate

        return {"generate": run_generate, "validate": run_validate,
                "list": run_list}[args.schema_command](args)

    if args.command == "undo":
        return _run_undo(args)

    if args.command == "aeo":
        from .aeo.runner import run_aeo

        return run_aeo(args)

    if args.command == "connect":
        from .connect.runner import run_connect

        return run_connect(args)

    if args.command == "doctor":
        from .connect.runner import run_doctor

        return run_doctor(args)

    if args.command == "track":
        from .track.runner import run_track

        return run_track(args)

    if args.command == "keywords":
        from .keywords.runner import run_keywords

        return run_keywords(args)

    if args.command == "cms":
        from .cms.runner import run_cms

        return run_cms(args)

    if args.command == "scanner":
        from .scanner.cli import run_cli as run_scanner

        return run_scanner(args)

    if args.command == "mcp":
        from .mcp_server import run_cli

        return run_cli(args)

    if args.command == "crawl":
        from .crawl.runner import run_crawl

        return run_crawl(args)

    if args.command in {"report", "monitor", "portfolio"}:
        from .report_cmd.runner import run_command

        return run_command(args)

    if args.command == "brief":
        from .brief.runner import run_brief

        return run_brief(args)
    if args.command == "logs":
        from .logs.runner import run_logs

        return run_logs(args)

    if args.command == "backlinks":
        from .packs.runner import run_backlinks

        return run_backlinks(args)

    if args.command == "pack":
        from .packs.runner import (
            run_blog_pack,
            run_entity_pack,
            run_local_pack,
            run_product_pack,
        )

        return {"blog": run_blog_pack, "product": run_product_pack, "entity": run_entity_pack,
                "local": run_local_pack}[args.pack_command](args)

    if args.command not in {"sweep", "geo", "prescribe", "apply"}:
        return 2

    # Before load_config and before any network call, so the refusal is instant
    # and cannot be mistaken for a failure part-way through a run.
    if args.command == "prescribe" and args.write:
        print(f"omnirank: {WRITE_UNAVAILABLE}", file=sys.stderr)
        return 2
    if args.command == "apply" and args.force and args.allow_inferred:
        print("omnirank: --force and --allow-inferred cannot be combined: two risk "
              "dials must not multiply (see docs/apply.md)", file=sys.stderr)
        return 2
    if args.command == "apply" and args.only:
        unknown = sorted(set(args.only) - set(GENERATORS))
        if unknown:
            print(f"omnirank: --only: unknown fix id(s) {', '.join(unknown)}; "
                  f"apply can write: {', '.join(sorted(GENERATORS))}", file=sys.stderr)
            return 2

    try:
        config = load_config(args.config) if args.config else None
    except ConfigError as exc:
        print(f"omnirank: {exc}", file=sys.stderr)
        return 2

    if config is None:
        if not args.url:
            print("omnirank: provide a URL or --config", file=sys.stderr)
            return 2
        config = default_config(args.url.rstrip("/"))

    if args.command == "geo":
        from .geo_artifacts import LICENSE_ABSENT_NOTICE, generate, license_is_absent

        # An absent geo.license generates fine (it resolves to "grant nothing"), but
        # the owner didn't actually choose that -- unlike an explicit "none", which
        # is a deliberate choice and needs no notice. Say so on stderr so the choice
        # isn't made silently, without touching the generated files or exit code.
        if license_is_absent(config):
            print(f"omnirank: {LICENSE_ABSENT_NOTICE}", file=sys.stderr)

        try:
            written = generate(config, args.out)
        except ConfigError as exc:
            print(f"omnirank: {exc}", file=sys.stderr)
            return 2
        for path in written:
            print(f"  wrote {path}")
        print("  These must be physical files. Never serve them from a dynamic route.")
        print("  llms.txt and llms-full.txt are [experimental] agent/developer-convenience "
              "files, not a ranking or citation lever.")
        return 0

    if args.command == "apply":
        return _run_apply(args, config)

    if args.command == "prescribe":
        detection, outcomes = fix_plan(config, args.root)
        if args.json:
            print(json.dumps(_fix_json(config, detection, outcomes), indent=2))
        else:
            print(_format_fix(detection, outcomes, top=args.top))
        # Exit 1 when a diff exists so CI can gate on "there is an outstanding
        # mechanical fix". This is NOT audit's exit 1 (a failOn gate tripped) --
        # the two subcommands answer different questions.
        return 1 if any(o.fixed for o in outcomes) else 0

    report = audit_site(config)
    fail_on = args.fail_on if args.fail_on is not None else config.fail_on

    out = args.out or f".omnirank/reports/{datetime.now(UTC).date().isoformat()}-audit.json"
    written = report.write(out)

    print(_summarise(report, fail_on, detail=args.detail, top=args.top))
    print(f"  report: {written}")

    # Opt-in extra formats, written after the normal output so that stdout, stderr
    # and the exit code are identical with or without the flags.
    if args.sarif or args.junit:
        from .formats import to_junit, to_sarif

        data = report.to_dict()
        if args.sarif:
            _write_text(args.sarif, json.dumps(to_sarif(data), indent=2) + "\n")
        if args.junit:
            _write_text(args.junit, to_junit(data) + "\n")

    if args.crawler_snippet:
        from . import crawlers

        choices = crawlers.policy_from_config(config.crawler_policy)
        if not choices:
            print("omnirank: --crawler-snippet needs a `crawlerPolicy` in your config "
                  "(training/search/userFetch: allow|block); OmniRank will not pick one for "
                  "you, so nothing was generated.", file=sys.stderr)
        else:
            print()
            print(crawlers.render_snippet(choices, report.robots_text))

    return 1 if report.has_failures(fail_on) else 0


if __name__ == "__main__":
    sys.exit(main())
