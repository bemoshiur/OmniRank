"""Clearer cost-estimate output for `omnirank track ai` and `omnirank track discover`.

Everything here is a pure function of numbers ``cost.py`` already produced; it adds

* a per-engine breakdown table (calls, estimated input/output tokens, USD, price status);
* a confidence note (``low`` or ``medium``, never ``high``: input tokens are a bytes/2
  heuristic and the number of web searches per call is an assumption);
* an assumptions block listing every constant that drives the number;
* a ``--budget`` what-if: how many full runs of the prompt set (and how many extra prompts
  of one more run) fit a budget, per engine and for all engines together.

The what-if is arithmetic on the estimate, not a quote: nothing is sent and no key is read.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from decimal import ROUND_FLOOR, Decimal

from . import constants as C
from . import cost

MIN_RUNS = 5                    # the minimum `track ai` accepts without --allow-few-runs
_BUDGET = re.compile(r"[0-9]{1,6}(?:\.[0-9]{1,6})?")
_Q = Decimal("1e-12")
MAX_BUDGET = 999_999.0


def parse_budget(text: str) -> float:
    if not isinstance(text, str) or not _BUDGET.fullmatch(text):
        raise cost.CostError("--budget must be a positive US dollar amount like 5 or 0.50")
    value = float(text)
    if not 0 < value <= MAX_BUDGET:
        raise cost.CostError(f"--budget must be more than 0 and at most {MAX_BUDGET:g}")
    return value


def _dec(x: float) -> Decimal:
    return Decimal(repr(float(x))).quantize(_Q)


def engine_tokens(prompts: Sequence, prices: dict[str, cost.Price], *, runs: int,
                  max_output: int,
                  done: Iterable[tuple[str, str, int]] = ()) -> dict[str, dict]:
    """Estimated input/output tokens per engine for the calls still to be made (same
    skipping rule as ``cost.estimate_batch``)."""
    done = set(done)
    out: dict[str, dict] = {}
    for engine, price in prices.items():
        calls = tin = tout = 0
        for p in prompts:
            i, o = cost.call_tokens(engine, price, p.text, max_output)
            for r in range(runs):
                if (engine, p.id, r) in done:
                    continue
                calls += 1
                tin += i
                tout += o
        out[engine] = {"calls": calls, "input_tokens": tin, "output_tokens": tout}
    return out


def _status(p: dict) -> str:
    if p["overridden"]:
        return "config"
    return "verified" if p["verified"] else "UNVERIFIED"


def breakdown_table(est: dict, tokens: dict[str, dict]) -> str:
    rows = [(f"{'Engine':<18} {'Model':<24} {'Calls':>5} {'In-tokens':>10} {'Out-tokens':>10} "
            f"{'USD':>9}  Price")]
    for engine, e in est["engines"].items():
        t = tokens.get(engine, {"input_tokens": 0, "output_tokens": 0})
        rows.append(f"{C.ENGINE_LABELS[engine]:<18} {e['model']:<24} {e['calls']:>5} "
                    f"{t['input_tokens']:>10} {t['output_tokens']:>10} {e['usd']:>9.4f}  "
                    f"{_status(e['price'])}")
    tin = sum(t["input_tokens"] for t in tokens.values())
    tout = sum(t["output_tokens"] for t in tokens.values())
    rows.append(f"{'Total':<18} {'':<24} {est['calls']:>5} {tin:>10} {tout:>10} "
                f"{est['total_usd']:>9.4f}  (money only; engines are never blended)")
    return "\n".join(rows)


def confidence(est: dict) -> dict:
    """Never ``high``: the token counts are a heuristic and searches per call are assumed."""
    reasons = [(f"input tokens are a UTF-8 bytes / {C.BYTES_PER_TOKEN} heuristic, not a "
               "tokenizer"),
               (f"the number of web searches per call is assumed ({C.ASSUMED_SEARCHES_PER_CALL}); "
               "Gemini and OpenAI may search more, which costs more"),
               ("output is priced at the full cap, so answers are usually cheaper than "
               "estimated (but search results and thinking tokens can push a call above it)")]
    level = "medium"
    for engine, e in est["engines"].items():
        p = e["price"]
        if p["overridden"]:
            reasons.append(f"the {engine} price comes from your config (not checked by "
                           "OmniRank)")
        elif str(p.get("note") or "").startswith("UNVERIFIED"):
            level = "low"
            reasons.append(f"the {engine} cost has an UNVERIFIED part: {p['note'][11:].strip()}")
        elif not p["verified"]:
            level = "low"
            reasons.append(f"the {engine} price is UNVERIFIED (not confirmed on the "
                           "provider's own pricing page)")
    return {"level": level, "reasons": reasons}


def assumptions(prices: dict[str, cost.Price], *, max_output: int) -> list[str]:
    overhead = ", ".join(f"{e} {C.REQUEST_OVERHEAD_TOKENS[e]}" for e in prices)
    checked = sorted({p.checked_on for p in prices.values()})
    return [(f"input tokens = UTF-8 bytes / {C.BYTES_PER_TOKEN} [heuristic, not a tokenizer] "
            "+ per-engine overhead + search-result tokens"),
            f"per-engine request overhead in tokens: {overhead} [assumed]",
            f"output = {max_output} output tokens per call (the cap that is sent)",
            (f"{C.ASSUMED_SEARCHES_PER_CALL} search per call (Claude is capped at "
            f"{C.ANTHROPIC_MAX_SEARCHES})"),
            "free tiers and discounts are ignored (every search is billed)",
            (f"prices from OmniRank's dated table (checked {', '.join(checked)}); "
            "VERIFY BEFORE RELYING"),
            "calls are sent once with no retries; a failed call counts at its estimate"]


def format_details(prompts: Sequence, prices: dict[str, cost.Price], est: dict, *,
                   runs: int, max_output: int,
                   done: Iterable[tuple[str, str, int]] = ()) -> str:
    tokens = engine_tokens(prompts, prices, runs=runs, max_output=max_output, done=done)
    c = confidence(est)
    lines = ["", "Per-engine breakdown:",
             *("  " + ln for ln in breakdown_table(est, tokens).splitlines()), "",
             f"Confidence: {c['level']}"]
    lines += [f"  - {r}" for r in c["reasons"]]
    lines += ["", "Assumptions:"]
    lines += [f"  - {a}" for a in assumptions(prices, max_output=max_output)]
    return "\n".join(lines)


def _price_status(price: cost.Price) -> str:
    return "config" if price.overridden else ("verified" if price.verified else "UNVERIFIED")


def what_if(prompts: Sequence, prices: dict[str, cost.Price], budget: float, *,
            max_output: int) -> dict:
    """How much of ``prompts`` x runs fits ``budget``. Exact decimal arithmetic on the
    per-call estimates (rounded to 1e-12) so a budget equal to a cost is not lost to
    floating-point error."""
    if not prompts:
        raise cost.CostError("no prompts to estimate")
    b = _dec(budget)
    per_engine: dict[str, dict] = {}
    total_run = Decimal(0)
    for engine, price in prices.items():
        costs = [_dec(cost.estimate_call(engine, price, p.text, max_output)) for p in prompts]
        run_cost = sum(costs, Decimal(0))
        total_run += run_cost
        if run_cost > 0:
            full = int((b / run_cost).to_integral_value(rounding=ROUND_FLOOR))
            left = b - run_cost * full
            extra = 0
            for c in costs:
                if left < c:
                    break
                left -= c
                extra += 1
            per_engine[engine] = {"run_cost_usd": float(run_cost), "full_runs": full,
                                  "extra_prompts": extra,
                                  "calls_fit": full * len(prompts) + extra,
                                  "meets_min_runs": full >= MIN_RUNS, "model": price.model,
                                  "price_status": _price_status(price)}
        else:                                   # a zero price in the config: no bound
            per_engine[engine] = {"run_cost_usd": 0.0, "full_runs": None, "extra_prompts": 0,
                                  "calls_fit": None, "meets_min_runs": True,
                                  "model": price.model, "price_status": _price_status(price)}
    if total_run > 0:
        full_all = int((b / total_run).to_integral_value(rounding=ROUND_FLOOR))
    else:
        full_all = None
    return {"budget_usd": budget, "prompts": len(prompts), "min_runs": MIN_RUNS,
            "max_output_tokens": max_output, "engines": per_engine,
            "all_engines": {"run_cost_usd": float(total_run), "full_runs": full_all,
                            "meets_min_runs": full_all is None or full_all >= MIN_RUNS}}


def format_what_if(w: dict) -> str:
    n = w["prompts"]
    lines = [(f"Budget what-if: ${w['budget_usd']:.2f} for {n} prompt(s), output capped at "
             f"{w['max_output_tokens']} tokens (nothing is sent; this is an estimate, not a "
             "quote)")]
    short = False
    for engine, g in w["engines"].items():
        label = C.ENGINE_LABELS[engine]
        if g["full_runs"] is None:
            lines.append(f"  {label:<20} no bound: its configured price is $0")
            continue
        part = (f" + the first {g['extra_prompts']} prompt(s) of one more run"
                if g["extra_prompts"] else "")
        lines.append(f"  {label:<20} {g['full_runs']} full run(s) of all {n} prompt(s) "
                     f"({g['full_runs'] * n} calls){part}; one run costs "
                     f"~${g['run_cost_usd']:.4f}"
                     + ("  UNVERIFIED price" if g.get("price_status") == "UNVERIFIED" else ""))
        short = short or not g["meets_min_runs"]
    a = w["all_engines"]
    if a["full_runs"] is None:
        lines.append("  All engines together: no bound")
    else:
        lines.append(f"  All engines together: {a['full_runs']} full run(s) per engine "
                     f"(one run of every engine costs ~${a['run_cost_usd']:.4f})")
        short = short or not a["meets_min_runs"]
    lines.append("  " + C.PRICING_WARNING)
    if short:
        lines.append(f"  Below {w['min_runs']} runs per prompt `track ai` needs "
                     "--allow-few-runs, and run-to-run variance is unreliable.")
    return "\n".join(lines)
