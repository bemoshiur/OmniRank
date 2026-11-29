"""CLI handlers for `omnirank report`, `omnirank monitor` and `omnirank portfolio`.

Exit codes: 0 done (monitor: also when there is no regression); 1 only where the user asked
for it (`--fail-on-regression`) or a confirmed write was declined; 2 usage error, unusable
input, refused output path, missing converter or credential, or a failed write. Every
message passes through ``redact()`` and control-character stripping.
"""
from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

from .. import clock
from ..config import ConfigError, load_config
from ..connect.confirm import ActionLog, ConfirmError, confirm_and_run
from ..connect.secrets import redact
from . import delta as deltamod
from . import files, model, notify, pdf, portfolio, render
from .model import clean

FORMATS = ("html", "md", "pdf", "csv")
EXT = {"html": "html", "md": "md", "pdf": "pdf", "csv": "csv"}
MAX_WHITE_LABEL = 80


def _err(message: object) -> None:
    print(f"omnirank: {redact(clean(message, 600))}", file=sys.stderr)


def _positive_int(maximum: int):
    def parse(text: str) -> int:
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
        if not 1 <= value <= maximum:
            raise argparse.ArgumentTypeError(f"must be from 1 to {maximum}")
        return value
    return parse


def _positive_float(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number") from None
    if not 0 < value <= 86400:
        raise argparse.ArgumentTypeError("must be above 0 and at most 86400")
    return value


def add_parsers(sub) -> None:
    rep = sub.add_parser(
        "report", help="Render a sweep report as a single-file HTML, Markdown, PDF or "
                       "Looker-Studio CSV report (local; writes one file)")
    rep.add_argument("--input", default=".", metavar="DIR|report.json",
                     help="A sweep report JSON, or a directory holding them (default .; the "
                          "newest is used and the one before it is the 'before')")
    rep.add_argument("--previous", metavar="report.json",
                     help="Report to compare with (default: the next-newest in --input)")
    rep.add_argument("--format", choices=FORMATS, default="html",
                     help="html (default, print-optimized), md, pdf (needs weasyprint or "
                          "wkhtmltopdf) or csv (findings + scores for Looker Studio)")
    rep.add_argument("--out", metavar="PATH",
                     help="Output path inside --root, or - for stdout (default "
                          ".omnirank/reports/<date>-report.<ext>)")
    rep.add_argument("--root", default=".", help="Project root; output is confined to it")
    rep.add_argument("--config", help="Config file (default <root>/omnirank.config.json "
                                      "when present; reads report.cta)")
    brand = rep.add_mutually_exclusive_group()
    brand.add_argument("--white-label", metavar="NAME",
                       help="Show NAME instead of OmniRank branding (branding only; "
                            "findings and evidence are unchanged)")
    brand.add_argument("--no-branding", action="store_true",
                       help="Remove OmniRank branding entirely (findings are unchanged)")
    rep.add_argument("--no-cta", action="store_true",
                     help="Omit the consulting footer line")

    mon = sub.add_parser(
        "monitor", help="Compare the latest sweep with the previous one and, on a "
                        "regression, print an issue body or (with --send) open a GitHub "
                        "issue / post to a Slack webhook")
    mon.add_argument("--input", default=".", metavar="DIR|report.json")
    mon.add_argument("--previous", metavar="report.json")
    mon.add_argument("--root", default=".", help="Project root (action log, --issue-body)")
    mon.add_argument("--issue-body", metavar="PATH",
                     help="Write the issue body to PATH inside --root, or - for stdout")
    mon.add_argument("--github-issue", action="store_true",
                     help="Open a GitHub issue (GITHUB_TOKEN, GITHUB_REPOSITORY or --repo)")
    mon.add_argument("--repo", metavar="OWNER/NAME")
    mon.add_argument("--slack", action="store_true",
                     help="Post to the Slack incoming webhook in OMNIRANK_SLACK_WEBHOOK")
    mon.add_argument("--send", action="store_true",
                     help="Actually send (default is a dry run that prints the request)")
    mon.add_argument("--yes", action="store_true",
                     help="With --send: confirm in advance (required when stdin is not a "
                          "terminal, as in CI)")
    mon.add_argument("--fail-on-regression", action="store_true",
                     help="Exit 1 when a regression was found")
    mon.add_argument("--min-drop", type=_positive_int(100), default=1, metavar="N",
                     help="A layer score must fall by at least N points to count as a "
                          "regression by itself (default 1); new error/warning findings "
                          "always count")

    port = sub.add_parser(
        "portfolio", help="Roll up many sites into one table (config file: sweeps run one "
                          "after another under caps; directory: reads existing reports)")
    port.add_argument("source", metavar="DIR|CONFIG.json")
    port.add_argument("--format", choices=("table", "json", "csv"), default="table")
    port.add_argument("--root", help="Where per-site history is kept (default: the config "
                                     "file's directory)")
    port.add_argument("--max-sites", type=_positive_int(portfolio.MAX_SITES),
                      default=portfolio.DEFAULT_MAX_SITES)
    port.add_argument("--max-seconds", type=_positive_float,
                      default=portfolio.DEFAULT_MAX_SECONDS,
                      help="Total time budget for all sweeps")
    port.add_argument("--sample-size", type=_positive_int(portfolio.MAX_SAMPLE_SIZE),
                      default=portfolio.DEFAULT_SAMPLE_SIZE,
                      help="Pages sampled per site (ceiling 200)")
    port.add_argument("--min-drop", type=_positive_int(100), default=1, metavar="N",
                      help="Score points a layer must lose to count as a regression "
                           "(default 1)")
    port.add_argument("--fail-on-regression", action="store_true",
                      help="Exit 1 when any site regressed or broke its policy")


def _pair(args) -> model.PairInfo:
    """Load current/previous and tell the operator, on stderr, exactly which files were
    used and which were skipped (a silently skipped newest report must never look fine)."""
    info = model.load_pair_info(args.input, args.previous)
    if Path(args.input).is_dir():
        cur = info.current_path.name if info.current_path else "?"
        prev = info.previous_path.name if info.previous_path else "none"
        print(f"omnirank: using current={clean(cur, 120)} previous={clean(prev, 120)}",
              file=sys.stderr)
    for w in info.warnings():
        print(f"omnirank: WARNING: {w}", file=sys.stderr)
    return info


def run_command(args) -> int:
    try:
        return {"report": run_report, "monitor": run_monitor,
                "portfolio": run_portfolio}[args.command](args)
    except (model.ReportError, files.WriteRefused, pdf.PdfError, notify.NotifyError,
            portfolio.PortfolioError, ConfigError, ConfirmError) as exc:
        _err(exc)
        return 2


def _cta_enabled(args) -> bool:
    if args.no_cta:
        return False
    cfg_path = Path(args.config) if args.config else Path(args.root) / "omnirank.config.json"
    if args.config or cfg_path.is_file():
        cta = load_config(cfg_path).raw.get("report", {}).get("cta", render.CTA_DEFAULT_ON)
        return cta is not False
    return render.CTA_DEFAULT_ON


def run_report(args) -> int:
    name = args.white_label
    if name is not None and (not name or len(name) > MAX_WHITE_LABEL or clean(name) != name):
        _err(f"--white-label must be 1 to {MAX_WHITE_LABEL} printable characters")
        return 2
    info = _pair(args)
    current, previous = info.current, info.previous
    d = deltamod.compute(previous, current)
    today = clock.today().isoformat()
    options = render.Options(white_label=name, no_branding=args.no_branding,
                             cta=_cta_enabled(args), generated=today)
    fmt = args.format
    rel = args.out or f".omnirank/reports/{today}-report.{EXT[fmt]}"
    to_stdout = rel == "-"
    if fmt == "pdf":
        if to_stdout:
            _err("--format pdf cannot be written to stdout; give --out PATH")
            return 2
        target = files.checked_path(args.root, rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        html = render.to_html(current, d, options)
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "report.html"
            src.write_text(html, encoding="utf-8")
            used = pdf.convert(src, target)
        print(f"wrote {target} (via {used})")
        return 0
    if fmt == "csv":
        if to_stdout:
            print(render.to_csv_findings(current), end="")
            return 0
        findings_path = files.write_text(args.root, rel, render.to_csv_findings(current))
        scores_rel = str(Path(rel).with_name(Path(rel).stem + "-scores.csv"))
        scores_path = files.write_text(args.root, scores_rel, render.to_csv_scores(current))
        print(f"wrote {findings_path}\nwrote {scores_path}")
        return 0
    text = (render.to_html if fmt == "html" else render.to_markdown)(current, d, options)
    if to_stdout:
        print(text, end="")
        return 0
    print(f"wrote {files.write_text(args.root, rel, text)}")
    return 0


def run_monitor(args) -> int:
    info = _pair(args)
    if info.newest_broken:
        _err("the newest report could not be used, so this run was NOT compared; fix or "
             "remove it (see the warning above). Not reporting 'no regression'.")
        return 2
    current, previous = info.current, info.previous
    d = deltamod.compute(previous, current, args.min_drop)
    if previous is None:
        print("monitor: no previous run to compare with; this run is the baseline.")
        return 0
    if not d.has_regression:
        print("monitor: no regression since the previous run.")
        return 0
    body = notify.issue_body(d)
    print(f"monitor: regression detected: {len(d.regressions)} new error/warning "
          f"finding(s), {len(d.score_drops)} layer score drop(s).")
    channels = args.github_issue or args.slack
    actions = []
    if args.github_issue:       # validate every channel BEFORE anything is written
        repo = notify.validate_repo(args.repo) if args.repo else notify.repo_from_env()
        actions.append((notify.github_action(repo, notify.issue_title(d), body),
                        notify.execute_github))
    if args.slack:
        actions.append((notify.slack_action(notify.webhook_from_env(), notify.slack_text(d)),
                        notify.execute_slack))
    if args.issue_body == "-" or (not channels and not args.issue_body):
        print(body)
    elif args.issue_body:
        print(f"wrote {files.write_text(args.root, args.issue_body, body)}")
    rc = 0
    log = ActionLog(args.root)
    for action, execute in actions:
        rc = max(rc, confirm_and_run(action, send=args.send, yes=args.yes, log=log,
                                     execute=lambda a=action, e=execute: e(a)))
    if rc == 0 and args.fail_on_regression:
        return 1
    return rc


def run_portfolio(args) -> int:
    source = Path(args.source)
    if source.is_dir():
        rows = portfolio.from_directory(source, max_sites=args.max_sites,
                                        min_drop=args.min_drop)
    else:
        cfg = portfolio.load_config(source)
        rows = portfolio.run_sweeps(
            cfg, sweep=portfolio.default_sweep, state_root=args.root or cfg.base_dir,
            max_sites=args.max_sites, max_seconds=args.max_seconds,
            sample_size=args.sample_size, min_drop=args.min_drop)
    out = {"table": portfolio.to_table, "json": portfolio.to_json,
           "csv": portfolio.to_csv}[args.format](rows)
    print(out, end="")
    if args.fail_on_regression and any(r["status"] == "regression" or r["policy_failed"]
                                       for r in rows):
        return 1
    return 0



