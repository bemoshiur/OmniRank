"""Per-engine statistics for `omnirank track ai`. Never blended across engines.

Every number is computed from the stored run records; nothing is estimated or filled in.
A failed call is not a run (it is counted under ``failed``). The citation rate exists only
for engines whose API returned citation data in at least one run (``None`` = "n/a").
Run-to-run variance is the sample variance (n-1) of the 0/1 "brand mentioned" indicator
across the runs of one prompt on one engine.
"""
from __future__ import annotations

import statistics
from collections import Counter
from itertools import combinations

from . import constants as C
from .analysis import domain_matches, printable

DISCLAIMER = ("These numbers sample model answers through each provider's API. They are "
              "not user-panel data (not what real users were shown), and answers vary from "
              "run to run, so treat small differences as noise.")


def _variance(xs: list[int]) -> float | None:
    return statistics.variance(xs) if len(xs) >= 2 else None


def summarize(records: list[dict], brand) -> dict:
    by_engine: dict[str, list[dict]] = {}
    for r in records:
        by_engine.setdefault(r["engine"], []).append(r)
    engines: dict[str, dict] = {}
    domain_sets: dict[str, set[str] | None] = {}
    for engine in [e for e in C.ENGINES if e in by_engine] + sorted(
            e for e in by_engine if e not in C.ENGINES):
        rs = by_engine[engine]
        ok = [r for r in rs if r.get("status") == "ok"]
        mentioned = [r for r in ok if r["analysis"]["mentioned"]]
        with_cit = [r for r in ok if isinstance(r.get("cited_domains"), list)]
        cited = [r for r in with_cit
                 if any(domain_matches(d, brand.domains) for d in r["cited_domains"])]
        ranks = [r["analysis"]["first_mention_rank"] for r in mentioned
                 if isinstance(r["analysis"].get("first_mention_rank"), int)]
        per_prompt: dict[str, dict] = {}
        for r in ok:
            per_prompt.setdefault(r["prompt_id"], []).append(int(r["analysis"]["mentioned"]))
        prompts = {}
        for pid, xs in per_prompt.items():
            prompts[pid] = {"runs": len(xs), "mentioned": sum(xs), "rate": sum(xs) / len(xs),
                            "variance": _variance(xs)}
        variances = [p["variance"] for p in prompts.values() if p["variance"] is not None]
        comps = {}
        for c in brand.competitors:
            in_runs = [r for r in ok if c in r["analysis"].get("co_mentions", [])]
            comps[c] = {"runs_mentioned": len(in_runs),
                        "runs_with_brand": sum(1 for r in in_runs if r["analysis"]["mentioned"])}
        domains = Counter(d for r in with_cit for d in set(r["cited_domains"]))
        engines[engine] = {
            "runs": len(ok), "failed": len(rs) - len(ok), "mentioned": len(mentioned),
            "mention_rate": (len(mentioned) / len(ok)) if ok else None,
            "runs_with_citations": len(with_cit), "brand_cited": len(cited),
            "citation_rate": (len(cited) / len(with_cit)) if with_cit else None,
            "first_mention_rank_median": statistics.median(ranks) if ranks else None,
            "first_mention_rank_counts": {str(k): v for k, v in sorted(Counter(ranks).items())},
            "sentiment": dict(Counter(r["analysis"]["sentiment"] for r in ok)),
            "competitors": comps, "prompts": prompts,
            "mean_variance": statistics.fmean(variances) if variances else None,
            "unstable_prompts": sum(1 for p in prompts.values() if 0 < p["rate"] < 1),
            "top_cited_domains": domains.most_common(10),
        }
        domain_sets[engine] = set(domains) if with_cit else None
    overlap: dict[str, float | None] = {}
    notes: dict[str, str] = {}
    for a, b in combinations(sorted(domain_sets), 2):
        sa, sb = domain_sets[a], domain_sets[b]
        key = f"{a}|{b}"
        if sa is None or sb is None:
            overlap[key] = None
            missing = [e for e, s in ((a, sa), (b, sb)) if s is None]
            notes[key] = (" and ".join(C.ENGINE_LABELS.get(e, e) for e in missing)
                          + " returned no citation data")
        elif not sa and not sb:
            overlap[key] = None
            notes[key] = "neither engine cited any domain"
        else:
            overlap[key] = len(sa & sb) / len(sa | sb)
    return {"engines": engines, "overlap": overlap, "overlap_notes": notes}


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.0f}%"


def format_summary(summary: dict, brand) -> str:
    lines = [f"AI answer tracking for {printable(brand.name)} — per engine, never combined"]
    for engine, e in summary["engines"].items():
        label = printable(C.ENGINE_LABELS.get(engine, engine))
        lines.append("")
        lines.append(f"  {label}")
        lines.append(f"    your brand appeared in {e['mentioned']} of {e['runs']} runs "
                     f"({_pct(e['mention_rate'])})"
                     + (f"; {e['failed']} call(s) failed and are not counted" if e["failed"]
                        else ""))
        if e["citation_rate"] is None:
            lines.append("    citation rate: n/a (this API returned no citation data)")
        else:
            lines.append(f"    your site was cited in {e['brand_cited']} of "
                         f"{e['runs_with_citations']} runs that returned citations "
                         f"({_pct(e['citation_rate'])})")
        if e["first_mention_rank_median"] is not None:
            counts = ", ".join(f"{k}: {v}" for k, v in e["first_mention_rank_counts"].items())
            lines.append("    order of first mention among the tracked names (1 = named "
                         f"first): median {e['first_mention_rank_median']:g} ({counts})")
        sent = ", ".join(f"{k} {v}" for k, v in sorted(e["sentiment"].items()))
        lines.append(f"    sentiment [heuristic]: {sent or 'n/a'}")
        for c, v in e["competitors"].items():
            lines.append(f"    competitor {printable(c)}: in {v['runs_mentioned']} of "
                         f"{e['runs']} runs, {v['runs_with_brand']} of them together with "
                         "your brand")
        mv = e["mean_variance"]
        lines.append("    run-to-run variance of 'brand mentioned' (sample variance, mean "
                     f"over prompts): {'n/a' if mv is None else f'{mv:.3f}'}; "
                     f"{e['unstable_prompts']} of {len(e['prompts'])} prompt(s) gave "
                     "different answers across runs")
        for pid, p in e["prompts"].items():
            lines.append(f"      {printable(pid, limit=80)}: {p['mentioned']} of {p['runs']} runs")
    if summary["overlap"]:
        lines.append("")
        lines.append("  Cross-engine source overlap (Jaccard of cited domains; reported "
                     "separately, not a score):")
        for pair, j in summary["overlap"].items():
            a, b = pair.split("|")
            note = summary.get("overlap_notes", {}).get(pair, "no data")
            lines.append(f"    {printable(C.ENGINE_LABELS.get(a, a))} vs "
                         f"{printable(C.ENGINE_LABELS.get(b, b))}: "
                         + (f"n/a ({printable(note)})" if j is None else f"{j:.2f}"))
    lines.append("")
    lines.append("  " + DISCLAIMER)
    return "\n".join(lines)
