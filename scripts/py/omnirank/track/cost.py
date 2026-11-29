"""Cost estimates for `omnirank track ai`, computed BEFORE anything is spent.

Per call (all assumptions are documented in docs/track.md and printed with the estimate)::

    input tokens  = ceil(UTF-8 bytes of the prompt / BYTES_PER_TOKEN)      [heuristic]
                    + REQUEST_OVERHEAD_TOKENS[engine]                     [assumed]
                    + search_input_tokens * ASSUMED_SEARCHES_PER_CALL     [assumed/table]
    output tokens = max_output (the cap sent to the API; a worst case for the answer text)
    usd           = input * price.input / 1e6 + output * price.output / 1e6
                    + price.per_search * ASSUMED_SEARCHES_PER_CALL + price.per_request

Batch = sum over prompts x runs, per engine; the engines are listed separately and only
the money is added up into a total (no blended quality number exists anywhere).
Actual cost after a call uses the API's usage fields when present (``actual_cost``),
otherwise the call's estimate.
"""
from __future__ import annotations

import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from . import constants as C

_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,79}")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_OVERRIDE_KEYS = {"model", "inputPerMTok", "outputPerMTok", "perSearch", "perRequest",
                  "searchInputTokens", "checkedOn", "source"}
MAX_PRICE = 10_000.0          # per MTok or per call: anything larger is a typo
_USD = re.compile(r"\d{1,6}(?:\.\d{1,6})?")


class CostError(Exception):
    pass


@dataclass(frozen=True)
class Price:
    engine: str
    model: str
    input: float
    output: float
    per_search: float
    per_request: float
    search_input_tokens: int
    source: str
    checked_on: str
    verified: bool
    overridden: bool
    note: str = ""


def _money(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise CostError(f"track.pricing: {name} must be a number")
    value = float(value)
    if not math.isfinite(value) or value < 0 or value > MAX_PRICE:
        raise CostError(f"track.pricing: {name} must be between 0 and {MAX_PRICE:g}")
    return value


def _model(value: object) -> str:
    if not isinstance(value, str) or not _MODEL.fullmatch(value):
        raise CostError("a model id must be 1-80 characters of letters, digits and . _ : -")
    return value


def resolve_price(engine: str, model: str | None, track: dict | None) -> Price:
    """The price used for ``engine``: a ``track.pricing.<engine>`` override from the config
    if present, else the dated table for ``model`` (or ``track.models.<engine>``, or the
    default model). A model with no known price is refused, never guessed."""
    if engine not in C.ENGINES:
        raise CostError(f"unknown engine {str(engine)[:40]!r}")
    track = track or {}
    override = (track.get("pricing") or {}).get(engine)
    if override is not None:
        if not isinstance(override, dict) or set(override) - _OVERRIDE_KEYS:
            raise CostError(f"track.pricing.{engine}: unknown key(s); allowed: "
                            f"{', '.join(sorted(_OVERRIDE_KEYS))}")
        if "inputPerMTok" not in override or "outputPerMTok" not in override:
            raise CostError(f"track.pricing.{engine} needs inputPerMTok and outputPerMTok")
        tokens = override.get("searchInputTokens", 0)
        if isinstance(tokens, bool) or not isinstance(tokens, int) or not 0 <= tokens <= 10**6:
            raise CostError(f"track.pricing.{engine}.searchInputTokens must be 0..1000000")
        checked = override.get("checkedOn", "unknown")
        if checked != "unknown" and not (isinstance(checked, str) and _DATE.fullmatch(checked)):
            raise CostError(f"track.pricing.{engine}.checkedOn must be YYYY-MM-DD")
        source = override.get("source", "omnirank.config.json")
        if not isinstance(source, str):
            raise CostError(f"track.pricing.{engine}.source must be a string")
        return Price(engine, _model(override.get("model")),
                     _money(override["inputPerMTok"], "inputPerMTok"),
                     _money(override["outputPerMTok"], "outputPerMTok"),
                     _money(override.get("perSearch", 0), "perSearch"),
                     _money(override.get("perRequest", 0), "perRequest"),
                     tokens, source[:200], checked, False, True)
    chosen = model or (track.get("models") or {}).get(engine) or C.DEFAULT_MODELS[engine]
    chosen = _model(chosen)
    row = C.PRICING[engine].get(chosen)
    if row is None:
        raise CostError(f"no price for {engine} model {chosen!r} in OmniRank's table; add "
                        f"track.pricing.{engine} to omnirank.config.json (see docs/track.md)")
    return Price(engine, chosen, row["input"], row["output"], row["per_search"],
                 row["per_request"], row["search_input_tokens"], row["source"],
                 row["checked_on"], row["verified"], False, row.get("note", ""))


def call_tokens(engine: str, price: Price, prompt_text: str, max_output: int) -> tuple[int, int]:
    tin = (math.ceil(len(prompt_text.encode("utf-8")) / C.BYTES_PER_TOKEN)
           + C.REQUEST_OVERHEAD_TOKENS[engine]
           + price.search_input_tokens * C.ASSUMED_SEARCHES_PER_CALL)
    return tin, max_output


def _finite(*values: object) -> None:
    for v in values:
        if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v):
            raise CostError("a cost input is not a finite number; refusing to estimate")


def estimate_call(engine: str, price: Price, prompt_text: str, max_output: int) -> float:
    """Never negative, never NaN/inf: a non-finite input is an error, a negative one
    counts as 0 (so a tampered value can never make spending look cheaper)."""
    _finite(max_output, price.input, price.output, price.per_search, price.per_request,
            price.search_input_tokens)
    tin, tout = call_tokens(engine, price, prompt_text, max(0, max_output))
    usd = (tin * max(0.0, price.input) / 1e6 + tout * max(0.0, price.output) / 1e6
           + max(0.0, price.per_search) * C.ASSUMED_SEARCHES_PER_CALL
           + max(0.0, price.per_request))
    if not math.isfinite(usd):
        raise CostError("the estimate is not a finite number; refusing to estimate")
    return max(0.0, usd)


def estimate_batch(prompts: Sequence, prices: dict[str, Price], *, runs: int, max_output: int,
                   done: Iterable[tuple[str, str, int]] = ()) -> dict:
    done = set(done)
    engines: dict[str, dict] = {}
    for engine, price in prices.items():
        calls, usd = 0, 0.0
        for p in prompts:
            one = estimate_call(engine, price, p.text, max_output)
            for r in range(runs):
                if (engine, p.id, r) in done:
                    continue
                calls += 1
                usd += one
        engines[engine] = {"model": price.model, "calls": calls, "usd": usd,
                           "price": {"input_per_mtok": price.input,
                                     "output_per_mtok": price.output,
                                     "per_search": price.per_search,
                                     "per_request": price.per_request,
                                     "search_input_tokens": price.search_input_tokens,
                                     "source": price.source, "checked_on": price.checked_on,
                                     "verified": price.verified, "note": price.note,
                                     "overridden": price.overridden}}
    return {"engines": engines, "calls": sum(e["calls"] for e in engines.values()),
            "total_usd": sum(e["usd"] for e in engines.values()), "runs": runs,
            "prompts": len(prompts), "max_output_tokens": max_output}


def format_estimate(est: dict) -> str:
    lines = [(f"Cost estimate (before anything is sent): {est['prompts']} prompt(s) x "
              f"{est['runs']} run(s) per engine, output capped at {est['max_output_tokens']} "
              "tokens per answer")]
    for engine, e in est["engines"].items():
        p = e["price"]
        flag = "" if p["verified"] else "  UNVERIFIED price"
        if p["overridden"]:
            flag = "  (price from your config)"
        lines.append(f"  {C.ENGINE_LABELS[engine]:<20} {e['model']:<24} {e['calls']:>5} "
                     f"call(s)  ~${e['usd']:.4f}{flag}")
        lines.append(f"      ${p['input_per_mtok']:g}/MTok in, ${p['output_per_mtok']:g}/MTok out"
                     + (f", ${p['per_search']:g}/search" if p["per_search"] else "")
                     + (f", ${p['per_request']:g}/request" if p["per_request"] else "")
                     + (f", ~{p['search_input_tokens']} input tokens assumed per search"
                        if p["search_input_tokens"] else "")
                     + f"; checked {p['checked_on']}; {p['source']}")
        if p.get("note"):
            lines.append(f"      note: {p['note']}")
    lines.append(f"  Total (money only; engines are reported separately): "
                 f"~${est['total_usd']:.4f} for {est['calls']} call(s)")
    lines.append(f"  Assumptions: input ~ UTF-8 bytes/{C.BYTES_PER_TOKEN} [heuristic] + "
                 "per-engine tool overhead; output = the full cap; "
                 f"{C.ASSUMED_SEARCHES_PER_CALL} search per call (Claude is capped at "
                 f"{C.ANTHROPIC_MAX_SEARCHES}; Gemini/OpenAI may search more, which costs more); "
                 "free tiers ignored.")
    lines.append("  " + C.PRICING_WARNING)
    return "\n".join(lines)


def _tokens(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def actual_cost(price: Price, usage: dict | None, *, fallback: float) -> tuple[float, str]:
    """(usd, basis). basis is "usage" when the API reported input and output tokens, else
    "estimate" (the call's estimate is used, never a lower guess)."""
    def fall() -> tuple[float, str]:
        _finite(fallback)
        return max(0.0, float(fallback)), "estimate"

    if not isinstance(usage, dict):
        return fall()
    tin, tout = _tokens(usage.get("input_tokens")), _tokens(usage.get("output_tokens"))
    if tin is None or tout is None:
        return fall()
    searches = _tokens(usage.get("searches")) or 0
    # NOTE (UNVERIFIED): for OpenAI gpt-4.1-mini the pricing page says search content is
    # billed as a fixed 8,000 input tokens per call; whether the Responses API's
    # usage.input_tokens already includes that block is not documented on the pages read.
    usd = (tin * max(0.0, price.input) / 1e6 + tout * max(0.0, price.output) / 1e6
           + searches * max(0.0, price.per_search) + max(0.0, price.per_request))
    if not math.isfinite(usd):
        return fall()
    return max(0.0, usd), "usage"


def parse_max_cost(text: str) -> float:
    if not isinstance(text, str) or not _USD.fullmatch(text.strip()):
        raise CostError("--max-cost must be a positive US dollar amount like 1.00")
    value = float(text)
    if not 0 < value <= C.MAX_COST_HARD_LIMIT_USD:
        raise CostError(f"--max-cost must be more than 0 and at most "
                        f"{C.MAX_COST_HARD_LIMIT_USD:g}")
    return value
