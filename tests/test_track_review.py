"""Review round 1 for `omnirank track`: a tampered resume manifest can never reach the
spend path, cost arithmetic is never negative or non-finite, Bengali case suffixes,
cumulative ceiling on resume, report hardening, history NaN, citation n/a vs [] and
Jaccard 0.0, failure accounting, file modes."""
import json
import math
import os

import httpx
import pytest
from omnirank.cli import main
from omnirank.track import analysis, cost, engines, history, stats
from omnirank.track import constants as C
from omnirank.track.ai_prompts import BrandSpec, Prompt

from tests import test_track_cli as cli_tests

env = cli_tests.env                      # the shared fixture (temp project, respx, fake keys)
ANSWERS, run_dirs = cli_tests.ANSWERS, cli_tests.run_dirs
mock_engine, set_keys = cli_tests.mock_engine, cli_tests.set_keys

# --- 1. resume manifest validation -------------------------------------------------------------


def stopped_run(env):
    """A run stopped after 2 calls (each $0.81), leaving 8 calls to resume."""
    set_keys(env, "openai")
    pricey = dict(ANSWERS["openai"])
    pricey["usage"] = {"input_tokens": 2_000_000, "output_tokens": 0}
    mock_engine(env, "openai", pricey)
    assert main(["track", "ai", "--prompts", "prompts.json", "--yes", "--engines", "openai",
                 "--max-cost", "1.00"]) == 1
    [run] = run_dirs(env["root"])
    return run


def tamper(run, **changes):
    m = json.loads((run / "manifest.json").read_text())
    for k, v in changes.items():
        if "." in k:
            a, b = k.split(".")
            m[a][b] = v
        else:
            m[k] = v
    (run / "manifest.json").write_text(json.dumps(m, ensure_ascii=False))


@pytest.mark.parametrize("change", [
    {"max_output_tokens": -10**9}, {"max_output_tokens": 10**9}, {"max_output_tokens": True},
    {"max_output_tokens": "800"}, {"max_output_tokens": 1.5}, {"max_output_tokens": None},
    {"runs": -1}, {"runs": True}, {"runs": "5"}, {"runs": 10**6},
    {"engines": {"openai": "gpt-unknown"}}, {"engines": {"bard": "x"}}, {"engines": {}},
    {"engines": ["openai"]}, {"engines": {"openai": 5}}, {"engines": {"openai": "../x"}},
    {"brand.name": 5}, {"brand.name": ""}, {"brand.aliases": "অ্যাকমি"},
    {"brand.aliases": [5]}, {"brand.competitors": "Globex"}, {"brand.domains": ["https://x/y"]},
    {"brand": "Acme"}, {"prompts": [{"id": "../x", "category": "branded", "text": "x"}]},
    {"prompts": "nope"}, {"version": 2}, {"run_id": "2026-01-01-00000000"},
])
def test_tampered_manifest_is_refused_and_nothing_is_sent(env, capsys, change):
    run = stopped_run(env)
    capsys.readouterr()
    route = mock_engine(env, "openai")
    before = route.call_count
    tamper(run, **change)
    assert main(["track", "ai", "--resume", run.name, "--yes", "--max-cost", "100"]) == 2
    assert route.call_count == before
    assert "manifest" in capsys.readouterr().err


def test_untampered_manifest_still_resumes(env, capsys):
    run = stopped_run(env)
    route = mock_engine(env, "openai")
    before = route.call_count
    assert main(["track", "ai", "--resume", run.name, "--yes", "--max-cost", "5"]) == 0
    assert route.call_count - before == 8


def test_estimates_are_never_negative_or_non_finite():
    price = cost.resolve_price("openai", None, None)
    assert cost.estimate_call("openai", price, "x", -10**9) >= 0
    with pytest.raises(cost.CostError):
        cost.estimate_call("openai", price, "x", float("nan"))
    bad = cost.Price("openai", "m", float("nan"), 1, 0, 0, 0, "s", "d", False, True)
    with pytest.raises(cost.CostError):
        cost.estimate_call("openai", bad, "x", 10)
    neg = cost.Price("openai", "m", -5.0, -5.0, -1, -1, 0, "s", "d", False, True)
    assert cost.estimate_call("openai", neg, "x", 10) == 0.0


def test_actual_cost_rejects_non_finite_and_negative():
    price = cost.resolve_price("openai", None, None)
    assert cost.actual_cost(price, {"input_tokens": 1, "output_tokens": 1, "searches": 0},
                            fallback=float("nan"))[0] >= 0
    neg = cost.Price("openai", "m", -5.0, 0, 0, 0, 0, "s", "d", False, True)
    usd, _ = cost.actual_cost(neg, {"input_tokens": 10, "output_tokens": 0}, fallback=0.2)
    assert usd >= 0 and math.isfinite(usd)


def test_resume_prints_and_counts_what_was_already_spent(env, capsys):
    run = stopped_run(env)                          # 2 calls x $0.81 = $1.62 already spent
    capsys.readouterr()
    route = mock_engine(env, "openai")
    before = route.call_count
    # the remaining 8 calls are estimated at ~$0.12; $1.62 + $0.12 > $1.70 is false, but
    # $1.62 + $0.12 > $1.65 is true -> refused, nothing sent
    assert main(["track", "ai", "--resume", run.name, "--yes", "--max-cost", "1.65"]) == 2
    out = capsys.readouterr()
    assert "already spent ~$1.62" in out.out
    assert route.call_count == before
    assert main(["track", "ai", "--resume", run.name, "--yes", "--max-cost", "1.80"]) == 0
    assert route.call_count - before == 8


# --- 2. Bengali case suffixes -------------------------------------------------------------------

BN = BrandSpec("অ্যাকমি", (), (), ())


@pytest.mark.parametrize("text", ["অ্যাকমির সেবা ভালো", "অ্যাকমিকে বেছে নিন", "অ্যাকমিতে কাজ করি",
                                  "অ্যাকমিও ভালো", "অ্যাকমিই সেরা", "অ্যাকমিদের দল",
                                  "অ্যাকমিগুলো", "অ্যাকমি।"])
def test_bengali_inflected_forms_are_mentions(text):
    assert analysis.analyze_text(text, BN)["mentioned"] is True


@pytest.mark.parametrize("text", ["অ্যাকমিওলজি একটি বিষয়", "অ্যাকমিরা_x", "অ্যাকমিকেটি",
                                  "নতুনঅ্যাকমি"])
def test_bengali_arbitrary_continuations_are_not_mentions(text):
    assert analysis.analyze_text(text, BN)["mentioned"] is False


def test_latin_matching_stays_strict():
    b = BrandSpec("Acme", (), (), ())
    for t in ("Acmer", "Acmeke", "Acmete", "Acmeo"):
        assert analysis.analyze_text(t, b)["mentioned"] is False
    assert analysis.analyze_text("অ্যাকমি Acmeর", b)["mentioned"] is False


def test_bengali_suffixes_are_dated_and_marked():
    assert C.BENGALI_SUFFIXES_CHECKED_ON == C.CHECKED_ON
    assert "UNVERIFIED" in C.BENGALI_SUFFIXES_NOTE and "heuristic" in C.BENGALI_SUFFIXES_NOTE


# --- minor ---------------------------------------------------------------------------------------

def finished_entry(root):
    lines = (root / ".omnirank" / "connect-log.jsonl").read_text().splitlines()
    return [json.loads(x) for x in lines if '"finished"' in x][-1]


def test_failed_calls_add_their_estimate_to_spent(env, capsys):
    set_keys(env, "openai")
    mock_engine(env, "openai", {}, status=500)
    assert main(["track", "ai", "--prompts", "prompts.json", "--yes", "--engines",
                 "openai"]) == 1
    price = cost.resolve_price("openai", None, None)
    est = cost.estimate_call("openai", price, "What is Acme?", 800) + cost.estimate_call(
        "openai", price, "ঢাকায় সেরা হিসাব সফটওয়্যার কোনটি?", 800) + cost.estimate_call(
        "openai", price, "What is Acme?", 800)
    assert finished_entry(env["root"])["spent_usd"] == pytest.approx(est, abs=1e-5)


def test_consecutive_failure_counter_resets_after_a_success(env, capsys):
    set_keys(env, "openai")
    ok = httpx.Response(200, json=ANSWERS["openai"])
    bad = httpx.Response(500, json={})
    seq = [bad, bad, ok] * 4
    route = env["rx"].post(engines.endpoint("openai", C.DEFAULT_MODELS["openai"])).mock(
        side_effect=seq)
    main(["track", "ai", "--prompts", "prompts.json", "--yes", "--engines", "openai"])
    assert route.call_count == 10


def test_report_strips_control_characters_and_skips_invalid_records(env, capsys):
    set_keys(env, "openai")
    mock_engine(env, "openai")
    assert main(["track", "ai", "--prompts", "prompts.json", "--yes", "--engines",
                 "openai"]) == 0
    capsys.readouterr()
    [run] = run_dirs(env["root"])
    files = sorted(p for p in run.iterdir() if p.name != "manifest.json")
    rec = json.loads(files[0].read_text())
    rec["engine"] = "\x1b]0;pwn\x07\x1b[31mX"
    files[0].write_text(json.dumps(rec))
    rec = json.loads(files[1].read_text())
    rec["prompt_id"] = "\x1b[2Jp"
    files[1].write_text(json.dumps(rec))
    assert main(["track", "ai", "--report", run.name]) == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out
    assert "your brand appeared in 0 of 8 runs" in out
    assert "2 saved result file(s) were not valid and were ignored" in out


def test_format_summary_strips_control_characters_in_prompt_ids():
    rec = {"engine": "openai", "prompt_id": "a\x1bb", "run": 0, "status": "ok",
           "analysis": {"mentioned": True, "first_mention_rank": 1, "co_mentions": [],
                        "sentiment": "neutral"}, "cited_domains": None}
    b = BrandSpec("Acme", (), (), ())
    assert "\x1b" not in stats.format_summary(stats.summarize([rec], b), b)


def snap(end, totals):
    return {"schema": history.SCHEMA, "version": 1, "site": "https://example.com/",
            "start": "2026-11-13", "end": end, "days": 7, "searchType": "web", "createdOn": end,
            "totals": totals, "queries": [], "pages": [],
            "truncated": {"queries": False, "pages": False}, "skippedRows": 0}


def test_history_non_finite_totals_are_corrupt_not_a_crash(tmp_path):
    good = {"clicks": 10, "impressions": 100, "ctr": 0.1, "position": 5.0}
    history.save(tmp_path, snap("2026-11-19", {"clicks": float("nan"), "impressions": 1,
                                               "ctr": 0.1, "position": float("inf")}))
    cur = snap("2026-11-26", good)
    prev, notes = history.previous(tmp_path, cur)
    assert prev is None
    assert any("non-finite" in n for n in notes)
    d = history.compare(snap("2026-11-19", {"clicks": float("nan"), "impressions": 1,
                                            "ctr": 0.1, "position": 5.0}), cur)
    assert d["totals"] is None
    history.format_report(cur, snap("2026-11-19", good), d)


def rec(engine, domains):
    return {"engine": engine, "prompt_id": "p", "run": 0, "status": "ok",
            "analysis": {"mentioned": False, "first_mention_rank": None, "co_mentions": [],
                         "sentiment": "not mentioned"}, "cited_domains": domains}


def test_jaccard_is_zero_when_one_side_returned_an_empty_citation_list():
    b = BrandSpec("Acme", (), (), ())
    s = stats.summarize([rec("gemini", ["a.com"]), rec("openai", []), rec("anthropic", None)], b)
    assert s["overlap"]["gemini|openai"] == 0.0
    assert s["overlap"]["anthropic|gemini"] is None
    text = stats.format_summary(s, b)
    assert "n/a (Claude (Anthropic) returned no citation data)" in text


def test_jaccard_both_empty_is_na_with_reason():
    b = BrandSpec("Acme", (), (), ())
    s = stats.summarize([rec("gemini", []), rec("openai", [])], b)
    assert s["overlap"]["gemini|openai"] is None
    assert "neither engine cited any domain" in stats.format_summary(s, b)


def test_perplexity_without_citation_fields_is_none_and_empty_list_is_empty():
    base = {"choices": [{"message": {"content": "x"}}]}
    assert engines.parse("perplexity", base).cited_domains is None
    assert engines.parse("perplexity", {**base, "citations": []}).cited_domains == []


def test_result_files_are_mode_0600(env, capsys):
    set_keys(env, "openai")
    mock_engine(env, "openai")
    main(["track", "ai", "--prompts", "prompts.json", "--yes", "--engines", "openai"])
    [run] = run_dirs(env["root"])
    for p in run.iterdir():
        assert os.stat(p).st_mode & 0o777 == 0o600, p


def test_openai_search_token_accounting_is_marked_unverified(env, capsys):
    assert main(["track", "ai", "--prompts", "prompts.json", "--estimate", "--engines",
                 "openai"]) == 0
    assert "UNVERIFIED" in capsys.readouterr().out
    assert "UNVERIFIED" in C.PRICING["openai"]["gpt-4.1-mini"]["note"]


def test_prompt_dataclass_unused_guard():
    assert Prompt("a", "branded", "x").id == "a"


def test_resume_running_total_starts_from_what_was_already_spent(env, capsys):
    run = stopped_run(env)                          # $1.62 already spent
    pricey = dict(ANSWERS["openai"])
    pricey["usage"] = {"input_tokens": 2_000_000, "output_tokens": 0}   # $0.81 per call
    route = mock_engine(env, "openai", pricey)
    before = route.call_count
    # up front: $1.62 + ~$0.12 estimate < $1.75, so the resume starts; the first call costs
    # $0.81 and the running total ($2.43) is past the ceiling, so it stops after ONE call
    assert main(["track", "ai", "--resume", run.name, "--yes", "--max-cost", "1.75"]) == 1
    assert route.call_count - before == 1
