"""CLI handlers for `omnirank track` (Search Console history) and `omnirank track ai`
(BYOK AI-answer tracking).

Exit codes: 0 done; 1 work left undone (a declined run, the spending ceiling reached, an
engine stopped after rate limiting or repeated failures); 2 usage error, refusal, missing
key, authentication failure or API failure. Every message goes through ``redact()``;
model output is never printed (only numbers derived from it).

Spending rules for `track ai` (docs/track.md):

1. The cost estimate is ALWAYS printed first. ``--estimate`` stops there (no key needed,
   nothing sent, nothing written).
2. A run whose estimate exceeds ``--max-cost`` is refused before any question.
3. Then ``[y/N]`` (``--yes`` skips it); on a non-terminal stdin without ``--yes`` the run
   is REFUSED. Every decision is appended to ``.omnirank/connect-log.jsonl`` and
   ``approved`` is written BEFORE the first paid call, so an unwritable log blocks spending.
4. Each generation call is sent once (no retries). Before every call the running cost
   (actual usage where the API reports it, else the estimate) plus that call's estimate must
   stay within ``--max-cost``; otherwise the batch stops. The first 401/403 stops the
   whole batch; a 429 stops that engine; three failures in a row stop that engine.
5. Every finished call is saved at once under ``.omnirank/ai-runs/<run-id>/`` so an
   interrupted batch can be continued with ``--resume <run-id>``.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import secrets as pysecrets
import sys
from datetime import UTC, datetime
from pathlib import Path

from .. import clock
from ..config import ConfigError, load_config
from ..connect import google_auth
from ..connect.confirm import ActionLog, ConfirmError
from ..connect.constants import GOOGLE_API_HOSTS, SCOPE_GSC_READONLY
from ..connect.gsc import GscClient, GscError, validate_property
from ..connect.http import ApiClient, ApiError
from ..connect.secrets import redact
from . import ai_prompts, analysis, cost, engines, estimate_view, history, stats, storage
from . import constants as C

MIN_RUNS = 5
MAX_RUNS = 50
MAX_CALLS = 2000
MAX_CONSECUTIVE_FAILURES = 3
RUNS_SUBDIR = "ai-runs"
RUN_SCHEMA = "omnirank.track.ai-run"
RESULT_SCHEMA = "omnirank.track.ai-result"
_RUN_ID = re.compile(r"\d{4}-\d{2}-\d{2}-[0-9a-f]{8}")


class UsageError(Exception):
    pass


def _err(message: object) -> None:
    print(f"omnirank: {analysis.printable(redact(message), limit=4000)}", file=sys.stderr)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _config(root: Path, path: str | None) -> dict | None:
    p = Path(path) if path else root / "omnirank.config.json"
    if not p.exists():
        if path:
            raise UsageError(f"--config {path} does not exist")
        return None
    try:
        return load_config(p).raw
    except ConfigError as exc:
        raise UsageError(str(exc)) from None


# --- search side --------------------------------------------------------------------------------

def run_search(args, root: Path) -> int:
    days = history.parse_since(args.since)
    raw = _config(root, args.config) or {}
    site = args.site or (raw.get("indexing") or {}).get("gscProperty")
    if not site:
        raise UsageError("no Search Console property: pass --site https://example.com/ (or "
                         "sc-domain:example.com) or set indexing.gscProperty in the config")
    validate_property(site)
    if not 1 <= args.top <= 100:
        raise UsageError("--top must be 1..100")
    start, end = history.window(days, args.end)
    source = google_auth.resolve_token_source([SCOPE_GSC_READONLY], project_root=root)
    client = GscClient(ApiClient(source.token, allowed_hosts=GOOGLE_API_HOSTS))
    snap = history.pull(client, site, start, end)
    prev, notes = history.previous(root, snap)
    delta = history.compare(prev, snap, top=args.top) if prev else None
    path = history.save(root, snap)
    if args.json:
        print(json.dumps({"snapshot_path": str(path), "snapshot": snap,
                          "previous": None if prev is None else
                          {"start": prev["start"], "end": prev["end"]},
                          "delta": delta, "notes": notes}, indent=2, ensure_ascii=False))
        return 0
    print(history.format_report(snap, prev, delta))
    for n in notes:
        print(f"  note: {analysis.printable(n)}")
    print(f"  saved {path}")
    return 0


# --- ai: helpers ------------------------------------------------------------------------------------

def _engines(text: str | None, *, estimate: bool) -> list[str]:
    if text is None:
        if estimate:
            return list(C.ENGINES)
        present = [e for e in C.ENGINES if (engines.key_from_env(e) or "")]
        if not present:
            raise UsageError("no API key found; set at least one of "
                             + ", ".join(C.ENV_KEYS.values())
                             + " (or use --estimate, which needs no key)")
        return present
    out: list[str] = []
    for part in text.split(","):
        name = C.ENGINE_ALIASES.get(part.strip().lower(), part.strip().lower())
        if name not in C.ENGINES:
            raise UsageError(f"unknown engine {part.strip()[:40]!r}; use "
                             f"{', '.join(C.ENGINES)}")
        if name not in out:
            out.append(name)
    if not out:
        raise UsageError("--engines is empty")
    return out


def _runs(args) -> int:
    n = args.runs
    if not 1 <= n <= MAX_RUNS:
        raise UsageError(f"--runs must be 1..{MAX_RUNS}")
    if n < MIN_RUNS:
        if not args.allow_few_runs:
            raise UsageError(f"at least {MIN_RUNS} runs per prompt per engine are needed to "
                             "see run-to-run variance; pass --allow-few-runs to use fewer")
        print(f"omnirank: WARNING: only {n} run(s) per prompt per engine: the run-to-run "
              "variance estimates are unreliable below 5 runs.", file=sys.stderr)
    return n


def _max_output(n: int) -> int:
    if not 64 <= n <= 4096:
        raise UsageError("--max-output-tokens must be 64..4096")
    return n


def _run_dir(root: Path, run_id: str, *, create: bool) -> Path:
    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        raise UsageError("a run id looks like 2026-11-29-0a1b2c3d")
    base = storage.state_subdir(root, RUNS_SUBDIR, create=create)
    d = base / run_id
    if d.is_symlink():
        raise UsageError(f"{d} is a symlink; refusing to use it")
    if create and not d.exists():
        d.mkdir(mode=0o700)
    if not d.is_dir():
        raise UsageError(f"no run {run_id} in {base}")
    if not d.resolve().is_relative_to(root.resolve()):
        raise UsageError(f"{d} resolves outside the project root")
    return d


_PID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_SENTIMENTS = frozenset({"positive", "negative", "mixed", "neutral", "not mentioned"})


def _int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _usd_ok(v: object) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v) \
        and 0 <= v <= C.MAX_COST_HARD_LIMIT_USD


def _valid_record(rec: object, run_id: str) -> bool:
    """A saved result is used (report, resume, spend total) only if every field the code
    reads has the expected type; anything else is ignored and counted."""
    if not (isinstance(rec, dict) and rec.get("schema") == RESULT_SCHEMA
            and rec.get("run_id") == run_id and rec.get("engine") in C.ENGINES
            and isinstance(rec.get("prompt_id"), str) and _PID.fullmatch(rec["prompt_id"])
            and _int(rec.get("run")) and 0 <= rec["run"] < MAX_RUNS
            and rec.get("status") in ("ok", "error") and _usd_ok(rec.get("cost_usd"))):
        return False
    cited = rec.get("cited_domains")
    if cited is not None and not (isinstance(cited, list)
                                  and all(isinstance(x, str) for x in cited)):
        return False
    a = rec.get("analysis")
    if not isinstance(a, dict) or not isinstance(a.get("mentioned"), bool):
        return False
    if rec["status"] == "ok":
        rank = a.get("first_mention_rank")
        co = a.get("co_mentions")
        if not ((rank is None or (_int(rank) and rank >= 1))
                and isinstance(co, list) and all(isinstance(x, str) for x in co)
                and a.get("sentiment") in _SENTIMENTS):
            return False
    return True


def _load_run(root: Path, run_id: str) -> tuple[Path, dict, list[dict], int]:
    d = _run_dir(root, run_id, create=False)
    manifest = storage.read_json(d / "manifest.json")
    if not isinstance(manifest, dict) or manifest.get("schema") != RUN_SCHEMA:
        raise UsageError(f"{d}/manifest.json is not an OmniRank AI-run manifest")
    results, invalid = [], 0
    for p in sorted(d.iterdir())[:MAX_CALLS * 10]:
        if p.name == "manifest.json" or p.name.startswith(".") or p.suffix != ".json":
            continue
        try:
            rec = storage.read_json(p, max_bytes=20_000_000)
        except storage.StorageError:
            invalid += 1
            continue
        if _valid_record(rec, run_id):
            results.append(rec)
        else:
            invalid += 1
    return d, manifest, results, invalid


def _manifest(m: dict, run_id: str, track_cfg: dict | None) -> tuple:
    """Every manifest field validated with the same rules as fresh input. Any failure
    refuses the run before anything is estimated or sent."""
    try:
        if m.get("version") != 1 or isinstance(m.get("version"), bool) \
                or m.get("run_id") != run_id:
            raise UsageError("wrong version or run id")
        prompts = ai_prompts.parse_prompts({"version": 1, "prompts": m.get("prompts")})
        brand = ai_prompts.brand_from_record(m.get("brand"))
        engine_models = m.get("engines")
        if not isinstance(engine_models, dict) or not engine_models:
            raise UsageError("no engines")
        prices = {}
        for e, model in engine_models.items():
            if e not in C.ENGINES:
                raise UsageError(f"unknown engine {str(e)[:40]!r}")
            price = cost.resolve_price(e, model if isinstance(model, str) else "", track_cfg)
            if price.model != model:
                raise UsageError(f"{e}: the configured price is for {price.model!r}, not "
                                 f"the saved model {str(model)[:80]!r}")
            prices[e] = price
        runs = m.get("runs")
        if not _int(runs) or not 1 <= runs <= MAX_RUNS:
            raise UsageError(f"runs must be 1..{MAX_RUNS}")
        max_output = m.get("max_output_tokens")
        if not _int(max_output):
            raise UsageError("max_output_tokens must be an integer")
        max_output = _max_output(max_output)
    except (UsageError, ai_prompts.PromptError, cost.CostError) as exc:
        raise UsageError(f"the saved run manifest is not usable ({exc}); nothing was "
                         "sent") from None
    return prompts, brand, prices, list(prices), runs, max_output


def _report(summary: dict, brand, *, as_json: bool, extra: dict | None = None) -> None:
    if as_json:
        print(json.dumps({**(extra or {}), "summary": summary,
                          "disclaimer": stats.DISCLAIMER,
                          "sentiment_method": analysis.SENTIMENT_METHOD},
                         indent=2, ensure_ascii=False))
    else:
        print(stats.format_summary(summary, brand))


# --- ai: run ----------------------------------------------------------------------------------------

def run_ai(args, root: Path) -> int:
    if args.report:
        _, manifest, results, invalid = _load_run(root, args.report)
        try:
            brand = ai_prompts.brand_from_record(manifest.get("brand"))
        except ai_prompts.PromptError as exc:
            raise UsageError(f"the saved run manifest is not usable ({exc})") from None
        _report(stats.summarize(results, brand), brand, as_json=args.json,
                extra={"run_id": args.report, "invalid_results": invalid})
        if invalid and not args.json:
            print(f"\n  {invalid} saved result file(s) were not valid and were ignored.")
        return 0
    max_cost = cost.parse_max_cost(args.max_cost)
    max_output = _max_output(args.max_output_tokens)
    budget = estimate_view.parse_budget(args.budget) if args.budget is not None else None
    if budget is not None:
        args.estimate = True            # a budget what-if never sends or saves anything
    raw = _config(root, args.config)
    track_cfg = (raw or {}).get("track")
    done: set[tuple[str, str, int]] = set()
    if args.resume:
        if args.prompts or args.engines:
            raise UsageError("--resume continues a saved run with its own prompts and "
                             "engines; do not pass --prompts or --engines with it")
        run_dir, manifest, previous, _invalid = _load_run(root, args.resume)
        run_id = args.resume
        prompts, brand, prices, names, runs, max_output = _manifest(manifest, run_id,
                                                                     track_cfg)
        done = {(r["engine"], r["prompt_id"], r["run"]) for r in previous
                if r["status"] == "ok"}
        spent_before = math.fsum(r["cost_usd"] for r in previous)
    else:
        if not args.prompts:
            raise UsageError("--prompts FILE is required (or --report / --resume RUN_ID)")
        prompts = ai_prompts.load_prompts(args.prompts)
        brand = ai_prompts.brand_from_config(raw, brand=args.brand, competitors=args.competitor)
        names = _engines(args.engines, estimate=args.estimate)
        runs = _runs(args)
        prices = {e: cost.resolve_price(e, None, track_cfg) for e in names}
        run_id = run_dir = None
        spent_before = 0.0
    est = cost.estimate_batch(prompts, prices, runs=runs, max_output=max_output, done=done)
    info = sys.stderr if args.json else sys.stdout      # keep stdout pure JSON with --json
    if args.json and args.estimate:
        extra = {"estimate_details": {
            "tokens": estimate_view.engine_tokens(prompts, prices, runs=runs,
                                                  max_output=max_output, done=done),
            "confidence": estimate_view.confidence(est),
            "assumptions": estimate_view.assumptions(prices, max_output=max_output)}}
        if budget is not None:
            extra["budget_what_if"] = estimate_view.what_if(prompts, prices, budget,
                                                            max_output=max_output)
        print(json.dumps({"estimate": est, "max_cost_usd": max_cost,
                          "pricing_warning": C.PRICING_WARNING, **extra},
                         indent=2, ensure_ascii=False))
        return 0
    print(cost.format_estimate(est), file=info)
    print(estimate_view.format_details(prompts, prices, est, runs=runs, max_output=max_output,
                                       done=done), file=info)
    if budget is not None:
        print("\n" + estimate_view.format_what_if(
            estimate_view.what_if(prompts, prices, budget, max_output=max_output)), file=info)
    if args.estimate:
        print("Estimate only: nothing was sent and nothing was saved.", file=info)
        return 0
    if est["calls"] == 0:
        print("Nothing left to run.", file=info)
        return 0
    if est["calls"] > MAX_CALLS:
        raise UsageError(f"{est['calls']} calls is more than the {MAX_CALLS} allowed in one "
                         "batch; use fewer prompts, runs or engines")
    keys = {}
    missing = []
    for e in names:
        k = engines.key_from_env(e)
        if not k:
            missing.append(C.ENV_KEYS[e])
        keys[e] = k
    if missing:
        raise UsageError(f"missing API key(s): {', '.join(missing)} (keys are read from the "
                         "environment only)")
    if spent_before:
        print(f"This run has already spent ~${spent_before:.4f} (from the saved cost_usd of "
              "its results); --max-cost applies to the whole run.", file=info)
    if spent_before + est["total_usd"] > max_cost:
        raise UsageError(f"already spent ~${spent_before:.4f} plus the estimate "
                         f"~${est['total_usd']:.4f} is above --max-cost ${max_cost:.2f}; "
                         "raise --max-cost or run fewer prompts/runs/engines")
    log = ActionLog(root)
    run_id = run_id or f"{clock.today().isoformat()}-{pysecrets.token_hex(4)}"
    summary_line = (f"track ai run {run_id}: {est['calls']} paid call(s) to "
                    f"{', '.join(names)}; estimate ${est['total_usd']:.4f}; "
                    f"ceiling ${max_cost:.2f}")

    def entry(outcome: str, **extra) -> dict:
        return {"ts": _now(), "connector": "track-ai", "action": "run", "method": "POST",
                "url": ", ".join(engines.endpoint(e, prices[e].model) for e in names),
                "summary": summary_line, "body": None, "outcome": outcome, **extra}

    print(f"\nAbout to send {est['calls']} paid API call(s) ({', '.join(names)}), estimated "
          f"~${est['total_usd']:.4f}. The ${max_cost:.2f} ceiling is checked before each call "
          "(spent so far plus that call's estimate); a single call can cost more than its "
          "estimate, so the total can pass the ceiling once before the batch stops.", file=info)
    for e in names:
        print(f"  {C.ENGINE_LABELS[e]}: POST {engines.endpoint(e, prices[e].model)} "
              f"(model {prices[e].model}, key from ${C.ENV_KEYS[e]}, web search/grounding on, "
              f"no retries)", file=info)
    print(f"  Results and redacted raw responses will be saved in "
          f"{root / '.omnirank' / RUNS_SUBDIR}/<run-id>/.", file=info)
    if not args.yes:
        if not sys.stdin.isatty():
            log.append(entry("refused", reason="stdin is not a terminal and --yes was not given"))
            _err("refusing to spend: stdin is not a terminal, so there is no one to confirm. "
                 "Re-run interactively, or pass --yes to confirm in advance.")
            return 2
        print("Spend this? [y/N] ", end="", flush=True, file=info)
        if sys.stdin.readline().strip().lower() not in ("y", "yes"):
            log.append(entry("declined"))
            print("Nothing was sent.", file=info)
            return 1
    log.append(entry("approved"))
    if run_dir is None:
        run_dir = _run_dir(root, run_id, create=True)
        storage.write_json(run_dir, "manifest.json", {
            "schema": RUN_SCHEMA, "version": 1, "run_id": run_id,
            "createdOn": clock.today().isoformat(),
            "brand": {"name": brand.name, "aliases": list(brand.aliases),
                      "domains": list(brand.domains), "competitors": list(brand.competitors)},
            "prompts": [{"id": p.id, "category": p.category, "text": p.text} for p in prompts],
            "engines": {e: prices[e].model for e in names}, "runs": runs,
            "max_output_tokens": max_output, "estimate": est})
    outcome = _execute(run_dir, run_id, prompts, names, prices, keys, runs, max_output,
                       max_cost, done, brand, spent_before)
    log.append(entry("finished", spent_usd=round(outcome["spent"], 6), calls=outcome["calls"],
                     stopped=outcome["stopped"]))
    _, _, results, _ = _load_run(root, run_id)
    print(f"\nRun {run_id}: {outcome['calls']} call(s) sent now; the run has spent "
          f"~${outcome['spent']:.4f} in total "
          "(from API usage where reported, else the estimate). Saved in "
          f"{run_dir}.", file=info)
    for msg in outcome["messages"]:
        print(f"  {analysis.printable(redact(msg))}", file=info)
    print(file=info)
    _report(stats.summarize(results, brand), brand, as_json=args.json,
            extra={"run_id": run_id, "spent_usd": outcome["spent"], "calls": outcome["calls"]})
    if outcome["auth_abort"]:
        _err(outcome["auth_abort"])
        return 2
    if outcome["stopped"]:
        print(f"Not finished; continue with: omnirank track ai --resume {run_id}", file=info)
        return 1
    return 0


def _execute(run_dir, run_id, prompts, names, prices, keys, runs, max_output, max_cost,
             done, brand, spent_before: float = 0.0) -> dict:
    clients = {e: engines.make_client(e, keys[e]) for e in names}
    stopped_engines: dict[str, str] = {}
    failures = dict.fromkeys(names, 0)
    spent, calls = spent_before, 0      # only ever increases (every addition is >= 0)
    messages: list[str] = []
    auth_abort = None
    ceiling = False
    for r in range(runs):
        for p in prompts:
            for e in names:
                if ceiling or auth_abort:
                    break
                if e in stopped_engines or (e, p.id, r) in done:
                    continue
                price = prices[e]
                est = cost.estimate_call(e, price, p.text, max_output)
                if spent + est > max_cost:
                    ceiling = True
                    messages.append(f"stopped at the spending ceiling: ${spent:.4f} spent, the "
                                    f"next call is estimated at ${est:.4f} and --max-cost is "
                                    f"${max_cost:.2f}")
                    break
                calls += 1
                rec = {"schema": RESULT_SCHEMA, "version": 1, "run_id": run_id, "engine": e,
                       "model": price.model, "prompt_id": p.id, "category": p.category,
                       "run": r}
                try:
                    data, ans = engines.ask(e, clients[e], price.model, p.text, max_output)
                except ApiError as exc:
                    spent += max(0.0, est)  # unknown whether billed: count the estimate
                    if engines.is_auth_error(exc):
                        auth_abort = (f"stopped: {C.ENGINE_LABELS[e]} rejected the API key "
                                      f"(HTTP {exc.status}); no further calls were sent. "
                                      f"{exc}")
                        break
                    failures[e] += 1
                    rec.update(status="error", error=str(exc)[:500], cost_usd=est,
                               cost_basis="estimate", analysis={"mentioned": False},
                               cited_domains=None)
                    storage.write_text(run_dir, f"{e}-{p.id}-r{r:02d}.json",
                                       storage.storable_json(rec))
                    if exc.status == 429:
                        stopped_engines[e] = "rate limited (HTTP 429); not retried"
                    elif failures[e] >= MAX_CONSECUTIVE_FAILURES:
                        stopped_engines[e] = f"{failures[e]} failures in a row"
                    continue
                failures[e] = 0
                usd, basis = cost.actual_cost(price, ans.usage, fallback=est)
                spent += max(0.0, usd)
                status = "ok" if ans.text.strip() else "error"
                rec.update(status=status, text=ans.text,
                           text_redacted=redact(ans.text) != ans.text,
                           cited_domains=ans.cited_domains, usage=ans.usage, cost_usd=usd,
                           cost_basis=basis,
                           analysis=analysis.analyze_text(ans.text, brand) if status == "ok"
                           else {"mentioned": False},
                           response=data)
                if status != "ok":
                    rec["error"] = "the response had no answer text"
                storage.write_text(run_dir, f"{e}-{p.id}-r{r:02d}.json",
                                   storage.storable_json(rec))
                if spent > max_cost:
                    ceiling = True
                    messages.append(f"stopped: the spending ceiling ${max_cost:.2f} was "
                                    f"passed (${spent:.4f} spent; the last call cost more than "
                                    "estimated)")
            if ceiling or auth_abort:
                break
        if ceiling or auth_abort:
            break
    for e, why in stopped_engines.items():
        messages.append(f"{C.ENGINE_LABELS[e]} stopped: {why}")
    return {"spent": spent, "calls": calls, "messages": messages, "auth_abort": auth_abort,
            "stopped": bool(ceiling or auth_abort or stopped_engines)}


# --- dispatch ---------------------------------------------------------------------------------------

def run_track(args: argparse.Namespace) -> int:
    root = Path(args.root or ".")
    try:
        if not root.is_dir():
            raise UsageError(f"--root {root} is not a directory")
        if args.track_command == "ai":
            return run_ai(args, root)
        if args.track_command == "discover":
            from .discover_cli import run_discover
            return run_discover(args, root)
        return run_search(args, root)
    except (UsageError, history.HistoryError, ai_prompts.PromptError, cost.CostError,
            storage.StorageError, GscError, google_auth.AuthError, ApiError,
            ConfirmError, ValueError) as exc:
        _err(exc)
        return 2
    except KeyboardInterrupt:
        _err("interrupted; finished calls are saved (use --resume RUN_ID to continue)")
        return 130
    except Exception as exc:  # noqa: BLE001 - never let a traceback carry a secret out
        _err(f"unexpected error ({type(exc).__name__}): {exc}")
        return 2


def add_parsers(sub) -> None:
    track = sub.add_parser(
        "track", help="Track Search Console history (deltas between runs) and, with your own "
                      "API keys, how AI answer engines mention your brand (`track ai`)")
    track.add_argument("--since", default="7d", metavar="Nd",
                       help="Window length ending a few days before today (default 7d)")
    track.add_argument("--site", help="Search Console property (default: "
                                      "indexing.gscProperty in the config)")
    track.add_argument("--end", metavar="YYYY-MM-DD", help="Last day of the window")
    track.add_argument("--top", type=int, default=10, help="Movers to list (1..100)")
    track.add_argument("--root", default=".", help="Project root (snapshots go in "
                                                   "<root>/.omnirank/history/)")
    track.add_argument("--config", help="Config file (default <root>/omnirank.config.json)")
    track.add_argument("--json", action="store_true", help="Emit JSON")
    tsub = track.add_subparsers(dest="track_command")
    ai = tsub.add_parser(
        "ai", help="Sample AI answers for a prompt set (BYOK; prints a cost estimate and asks "
                   "before spending anything)")
    ai.add_argument("--prompts", metavar="FILE", help="Prompt set JSON (see docs/track.md)")
    ai.add_argument("--runs", type=int, default=MIN_RUNS,
                    help=f"Runs per prompt per engine (default and minimum {MIN_RUNS})")
    ai.add_argument("--allow-few-runs", action="store_true",
                    help=f"Allow fewer than {MIN_RUNS} runs (variance becomes unreliable)")
    ai.add_argument("--engines", metavar="LIST",
                    help="Comma list of gemini, anthropic (claude), openai, perplexity "
                         "(default: every engine whose key is set; --estimate: all four)")
    ai.add_argument("--estimate", action="store_true",
                    help="Print the cost estimate only: no key needed, nothing sent or saved")
    ai.add_argument("--max-cost", default=f"{C.DEFAULT_MAX_COST_USD:.2f}", metavar="USD",
                    help="Hard spending ceiling for this batch in US dollars (default "
                         f"{C.DEFAULT_MAX_COST_USD:.2f})")
    ai.add_argument("--max-output-tokens", type=int, default=C.DEFAULT_MAX_OUTPUT_TOKENS,
                    help=f"Answer length cap sent to every engine (default "
                         f"{C.DEFAULT_MAX_OUTPUT_TOKENS})")
    ai.add_argument("--budget", metavar="USD",
                    help="What-if: print how many runs of the prompt set fit this budget "
                         "(implies --estimate: no key needed, nothing sent or saved)")
    ai.add_argument("--yes", action="store_true",
                    help="Confirm the spend in advance (the estimate is still printed)")
    ai.add_argument("--brand", help="Brand name (default: site.name in the config)")
    ai.add_argument("--competitor", action="append", metavar="NAME",
                    help="Competitor name (repeatable; adds to `competitors` in the config)")
    ai.add_argument("--resume", metavar="RUN_ID", help="Continue a stopped run")
    ai.add_argument("--report", metavar="RUN_ID",
                    help="Re-print the report of a saved run (offline, no key, no spend)")
    ai.add_argument("--root", default=".", help="Project root (runs go in "
                                                "<root>/.omnirank/ai-runs/)")
    ai.add_argument("--config", help="Config file (default <root>/omnirank.config.json)")
    ai.add_argument("--json", action="store_true", help="Emit JSON")
    from .discover_cli import add_parser as add_discover_parser
    add_discover_parser(tsub)
