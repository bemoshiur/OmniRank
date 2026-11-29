"""CLI for `omnirank track discover`: turn the owner's own Search Console queries into a
prompt set file for `omnirank track ai --prompts`.

Nothing is sent to any LLM and nothing is spent. Order of events:

1. read the queries (a Search Console CSV export through the blog pack's hardened loader,
   or the read-only Search Analytics API for ``--property``);
2. select prompts (``discover.py``: deterministic, capped, de-duplicated);
3. print the prompts and the cost estimate of RUNNING them with `track ai` (the same
   estimator, with the breakdown, confidence note, assumptions and optional ``--budget``);
4. only with ``--out FILE``: show exactly what will be written, ask ``[y/N]`` (``--yes``
   skips the question; a non-terminal without ``--yes`` is refused), log ``approved`` to
   ``.omnirank/connect-log.jsonl`` BEFORE writing, then write atomically.

The output path must stay inside ``--root`` (no ``..``, no symlinked component, no missing
directory is created), end in ``.json``, and not look like an env file, key, credential or
lock file. An existing file is replaced only with ``--force``.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from ..connect import google_auth
from ..connect.confirm import ActionLog, ConfirmError
from ..connect.constants import GOOGLE_API_HOSTS, SCOPE_GSC_READONLY
from ..connect.gsc import GscClient, validate_property
from ..connect.http import ApiClient
from ..packs import gsc as csv_gsc
from . import ai_prompts, analysis, cost, estimate_view, history, storage
from . import constants as C
from . import discover as D
from . import discover_constants as DC
from .runner import UsageError, _config, _engines, _max_output

_DENY_NAME = re.compile(
    r"(?i)(?:\.env.*|package-lock\.json|npm-shrinkwrap\.json|package\.json|composer\.json|"
    r"tsconfig(?:\..+)?\.json|deno\.json|omnirank\.config\.json|.+\.config\.json|"
    r".*(?:^|[._-])(?:id_rsa|id_ed25519|credentials?|secrets?|private[-_]?key|"
    r"service[-_]?account)(?:[._-].*)?)")
_DENY_DIRS = (".git", ".omnirank", "node_modules")        # compared casefolded
_LABELS = {"unsafe": "unsafe (control or invisible characters, too long)",
           "injection_like": "that look like instructions to an AI",
           "pii_like": "that look like personal data",
           "low_impressions": "below the impressions floor",
           "unclassified": "without a cue (unclassified)", "duplicate": "duplicate"}


def _same_dir(cur: Path, other: Path) -> bool:
    try:
        return other.exists() and cur.samefile(other)
    except OSError:
        return False


def _existing_is_prompt_set(target: Path) -> bool:
    try:
        ai_prompts.load_prompts(target)
    except ai_prompts.PromptError:
        return False
    return True


def confine_out(root: Path, out: str, *, force: bool) -> tuple[Path, str]:
    """(directory, file name) for ``--out`` or UsageError. Nothing is created."""
    if not isinstance(out, str) or not out or "\x00" in out:
        raise UsageError("--out needs a file name like prompts.json")
    p = Path(out)
    if ".." in p.parts:
        raise UsageError("--out must not contain '..'")
    rroot = root.resolve()
    if p.is_absolute():
        for base, cand in ((root, p), (rroot, p), (rroot, p.parent.resolve() / p.name)):
            try:
                rel = cand.relative_to(base)
                break
            except ValueError:
                continue
        else:
            raise UsageError(f"--out {analysis.printable(out, limit=200)} is outside the "
                             f"project root {root}")
    else:
        rel = p
    if not rel.parts:
        raise UsageError("--out needs a file name like prompts.json")
    cur = root
    for part in rel.parts[:-1]:
        if part.casefold() in _DENY_DIRS:
            raise UsageError(f"--out may not write inside {part}/")
        cur = cur / part
        if cur.is_symlink():
            raise UsageError(f"{cur} is a symlink; refusing to write through it")
        if not cur.is_dir():
            raise UsageError(f"the directory {cur} does not exist (it is not created)")
        if any(_same_dir(cur, root / d) for d in _DENY_DIRS):
            raise UsageError(f"{cur} is the same directory as a protected one "
                             f"({', '.join(_DENY_DIRS)}); refusing")
    name = rel.parts[-1]
    try:
        storage._check_name(name)
    except storage.StorageError:
        raise UsageError("--out must be a file name made of letters, digits, '.', '_' or "
                         "'-', ending in .json") from None
    if not name.endswith(".json") or _DENY_NAME.fullmatch(name):
        raise UsageError(f"--out {name!r} is not allowed (.json only; not an env file, key, "
                         "credential, lock file or project/tool config)")
    if not cur.resolve().is_relative_to(rroot):
        raise UsageError(f"{cur} resolves outside the project root")
    target = cur / name
    if target.is_symlink():
        raise UsageError(f"{target} is a symlink; refusing to write through it")
    if target.exists():
        if not target.is_file():
            raise UsageError(f"{target} exists and is not a regular file")
        if not force:
            raise UsageError(f"{target} already exists; pass --force to overwrite it")
        if not _existing_is_prompt_set(target):
            raise UsageError(f"{target} exists and is not a valid prompt set file; "
                             "refusing to overwrite it even with --force (choose another "
                             "name)")
    return cur, name


def _stats_from_args(args, root: Path) -> tuple[list[D.QueryStat], list[str]]:
    if bool(args.gsc_csv) == bool(args.property):
        raise UsageError("pass exactly one of --gsc-csv FILE or --property SITE")
    notes: list[str] = []
    if args.gsc_csv:
        try:
            table = csv_gsc.load_export(args.gsc_csv)
        except csv_gsc.GscError as exc:
            raise UsageError(str(exc)) from None
        if table.bad_rows:
            notes.append(f"{table.bad_rows} row(s) of the CSV could not be read and were "
                         "ignored")
        if table.truncated:
            notes.append(f"only the first {csv_gsc.MAX_ROWS} rows were read")
        return D.stats_from_table(table), notes
    site = validate_property(args.property)
    days = history.parse_since(args.since)
    start, end = history.window(days, args.end)
    source = google_auth.resolve_token_source([SCOPE_GSC_READONLY], project_root=root)
    client = GscClient(ApiClient(source.token, allowed_hosts=GOOGLE_API_HOSTS))
    result = client.query(site, start, end, ["query"], max_rows=DC.GSC_QUERY_ROWS)
    if result.truncated:
        notes.append(f"only the top {DC.GSC_QUERY_ROWS} queries by clicks were read")
    if result.skipped:
        notes.append(f"{result.skipped} row(s) from the API were invalid and were ignored")
    notes.append(f"Search Console {site} {start} .. {end} (read-only)")
    return D.stats_from_gsc_rows(result.rows), notes


def _show_prompts(sel: D.Selection) -> None:
    for p in sel.prompts:
        src = sel.sources[p.id]
        imp = "n/a" if src.impressions is None else src.impressions
        print(f"  {p.id:<14} {p.category:<11} {analysis.printable(p.text, limit=400)}"
              f"   (clicks {src.clicks}, impressions {imp})")


def run_discover(args, root: Path) -> int:
    dest = confine_out(root, args.out, force=args.force) if args.out is not None else None
    raw = _config(root, args.config)
    track_cfg = (raw or {}).get("track")
    try:
        brand = ai_prompts.brand_from_config(raw, brand=args.brand)
    except ai_prompts.PromptError:
        brand = None
    names = _engines(args.engines, estimate=True)
    if not 1 <= args.runs <= 50:
        raise UsageError("--runs must be 1..50")
    max_output = _max_output(args.max_output_tokens)
    budget = estimate_view.parse_budget(args.budget) if args.budget is not None else None
    prices = {e: cost.resolve_price(e, None, track_cfg) for e in names}
    try:
        local = D.local_term_tokens(args.local_term or [])
        stats, notes = _stats_from_args(args, root)
        sel = D.select(stats, brand, per_category=args.per_category,
                       max_prompts=args.max_prompts, min_impressions=args.min_impressions,
                       local_terms=local)
    except D.DiscoverError as exc:
        raise UsageError(str(exc)) from None
    print(f"Read {len(stats)} query row(s) from your own Search Console data.")
    for n in notes:
        print(f"  note: {analysis.printable(n)}")
    if brand is None:
        print("  note: no brand name (set site.name in the config or pass --brand), so no "
              "query is treated as branded")
    if sel.skipped:
        print("Skipped: " + ", ".join(f"{n} {_LABELS[k]}" for k, n in sel.skipped.items()))
    if not sel.prompts:
        print("No prompts could be generated from these queries (no question, branded, "
              "comparison or local cue matched, or the impressions floor removed them).")
        print("Nothing was written.")
        return 1
    print(f"\nFound {len(sel.prompts)} prompt(s); each is one of your own queries"
          + (" (a how-to gets a trailing '?')" if any(
              p.category == "how-to" for p in sel.prompts) else "") + ":")
    _show_prompts(sel)
    print(f"  {DC.FILTER_NOTE}.")
    print(f"  [heuristic] categories come from cue words ({DC.CHECKED_ON}); "
          f"{DC.TEMPLATE_NOTE.split(': ', 1)[1]}.")
    prompts = ai_prompts.parse_prompts(D.prompt_file(sel.prompts))
    est = cost.estimate_batch(prompts, prices, runs=args.runs, max_output=max_output)
    print(f"\nWhat it would cost to RUN these with `omnirank track ai` ({args.runs} run(s) "
          "per prompt per engine; nothing is sent by this command):")
    print(cost.format_estimate(est))
    print(estimate_view.format_details(prompts, prices, est, runs=args.runs,
                                       max_output=max_output))
    if budget is not None:
        print("\n" + estimate_view.format_what_if(
            estimate_view.what_if(prompts, prices, budget, max_output=max_output)))
    if dest is None:
        print("\nNothing was written. Re-run with --out FILE to save these prompts "
              "(you will be asked to confirm).")
        return 0
    return _write(args, root, prompts, sel, *dest)


def _write(args, root: Path, prompts, sel, directory: Path, name: str) -> int:
    directory, name = confine_out(root, str(Path(directory) / name), force=args.force)
    target = directory / name
    text = json.dumps(D.prompt_file(prompts), ensure_ascii=False, indent=2) + "\n"
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    existed = target.exists()
    summary = (f"write {len(prompts)} prompt(s) to {target}"
               + (" (overwrites the existing file)" if existed else "")
               + f"; sha256 {digest}")
    log = ActionLog(root)

    def entry(outcome: str, **extra) -> dict:
        return {"ts": _now(), "connector": "track-discover", "action": "write-prompts",
                "method": "WRITE", "url": str(target), "summary": summary, "body": None,
                "outcome": outcome, **extra}

    print(f"\nWill write {len(prompts)} prompt(s) to {target}"
          + (" (this will overwrite the existing file)" if existed else "")
          + f" (sha256 {digest}); nothing else is changed.")
    if not args.yes:
        import sys
        if not sys.stdin.isatty():
            log.append(entry("refused", reason="stdin is not a terminal and --yes was not given"))
            raise UsageError("refusing to write: stdin is not a terminal, so there is no one "
                             "to confirm. Re-run interactively, or pass --yes to confirm in "
                             "advance.")
        print("Write this? [y/N] ", end="", flush=True)
        if sys.stdin.readline().strip().lower() not in ("y", "yes"):
            log.append(entry("declined"))
            print("Nothing was written.")
            return 1
    log.append(entry("approved"))
    try:
        storage.write_text(directory, name, text)
    except (storage.StorageError, OSError) as exc:
        log.append(entry("failed", error=str(exc)[:300]))
        raise UsageError(f"could not write {target}: {exc}") from None
    try:
        log.append(entry("written"))
    except ConfirmError as exc:
        print(f"Wrote {target}.")
        raise UsageError(f"the file WAS written, but the action log could not record it "
                         f"({exc})") from None
    print(f"Wrote {target}. Next: omnirank track ai --prompts {target.name} --estimate")
    return 0


def _now() -> str:
    from .runner import _now as now
    return now()


def add_parser(tsub) -> None:
    d = tsub.add_parser(
        "discover", help="Generate a prompt set for `track ai` from your own Search Console "
                         "queries (no LLM; prints the cost estimate first; --out needs "
                         "confirmation)")
    d.add_argument("--gsc-csv", metavar="FILE", help="Search Console export with a Query column")
    d.add_argument("--property", metavar="SITE",
                   help="Read the queries from Search Console (read-only API) instead")
    d.add_argument("--since", default="28d", metavar="Nd", help="With --property: window "
                                                                "length (default 28d)")
    d.add_argument("--end", metavar="YYYY-MM-DD", help="With --property: last day")
    d.add_argument("--out", metavar="FILE", help="Write the prompt set here (inside --root; "
                                                 "asks before writing)")
    d.add_argument("--force", action="store_true", help="Allow --out to replace a file")
    d.add_argument("--yes", action="store_true", help="Confirm the write in advance (the "
                                                      "estimate and prompts are still printed)")
    d.add_argument("--brand", help="Brand name (default: site.name in the config)")
    d.add_argument("--per-category", type=int, default=DC.DEFAULT_PER_CATEGORY, metavar="N",
                   help=f"At most N prompts per category (default {DC.DEFAULT_PER_CATEGORY})")
    d.add_argument("--max-prompts", type=int, default=DC.DEFAULT_MAX_PROMPTS, metavar="N",
                   help=f"At most N prompts in total (default {DC.DEFAULT_MAX_PROMPTS}, "
                        f"max {ai_prompts.MAX_PROMPTS})")
    d.add_argument("--min-impressions", type=int, default=DC.DEFAULT_MIN_IMPRESSIONS,
                   metavar="N", help="Ignore queries with fewer impressions (default "
                                     f"{DC.DEFAULT_MIN_IMPRESSIONS}; only when the export "
                                     "has impressions)")
    d.add_argument("--local-term", action="append", metavar="TERM",
                   help="A place name that makes a query local, e.g. your city (repeatable)")
    d.add_argument("--engines", metavar="LIST", help="Engines for the estimate (default all)")
    d.add_argument("--runs", type=int, default=5, help="Runs per prompt for the estimate "
                                                       "(default 5)")
    d.add_argument("--max-output-tokens", type=int, default=C.DEFAULT_MAX_OUTPUT_TOKENS,
                   help="Answer cap used in the estimate")
    d.add_argument("--budget", metavar="USD", help="Also print a what-if for this budget")
    d.add_argument("--root", default=".", help="Project root (--out must stay inside it)")
    d.add_argument("--config", help="Config file (default <root>/omnirank.config.json)")
