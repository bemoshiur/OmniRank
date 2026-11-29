"""Estimator improvements for `omnirank track ai`: per-engine breakdown, confidence note,
assumptions block and the `--budget` what-if. Every expected number below is computed by
hand from scripts/py/omnirank/track/constants.py (see the arithmetic in the comments)."""
import json

import pytest
from omnirank.track import constants as C
from omnirank.track import cost, estimate_view
from omnirank.track.ai_prompts import Prompt
from omnirank.track.cost import CostError

# "What is Acme?" = 13 UTF-8 bytes -> ceil(13/2) = 7 tokens; "How do I file taxes in Dhaka?"
# = 29 bytes -> 15 tokens.
A = Prompt("a", "branded", "What is Acme?")
B = Prompt("b", "how-to", "How do I file taxes in Dhaka?")


def prices(*names):
    return {e: cost.resolve_price(e, None, None) for e in names}


# --- tokens -------------------------------------------------------------------------------------

def test_engine_tokens_hand_computed():
    # gemini: overhead 50, no search tokens -> 57 and 65 input tokens per call;
    # 5 runs x (57 + 65) = 610 input; output = 10 calls x 800 = 8000.
    # anthropic: overhead 600 + 10_000 search tokens -> 10607 and 10615; 5 x 21222 = 106110.
    t = estimate_view.engine_tokens([A, B], prices("gemini", "anthropic"), runs=5,
                                    max_output=800)
    assert t["gemini"] == {"calls": 10, "input_tokens": 610, "output_tokens": 8000}
    assert t["anthropic"] == {"calls": 10, "input_tokens": 106110, "output_tokens": 8000}


def test_engine_tokens_skip_done_calls():
    t = estimate_view.engine_tokens([A, B], prices("gemini"), runs=2, max_output=800,
                                    done={("gemini", "a", 0), ("gemini", "b", 1)})
    assert t["gemini"] == {"calls": 2, "input_tokens": 65 + 57, "output_tokens": 1600}


# --- breakdown table, confidence, assumptions ---------------------------------------------------

def est_for(*names, runs=5):
    p = prices(*names)
    return p, cost.estimate_batch([A, B], p, runs=runs, max_output=800)


def test_breakdown_table_has_one_row_per_engine_and_a_total():
    p, est = est_for("gemini", "anthropic")
    tokens = estimate_view.engine_tokens([A, B], p, runs=5, max_output=800)
    table = estimate_view.breakdown_table(est, tokens)
    lines = table.splitlines()
    assert lines[0].split() == ["Engine", "Model", "Calls", "In-tokens", "Out-tokens", "USD",
                                "Price"]
    gem = next(line for line in lines if line.startswith("Gemini"))
    assert "gemini-3.1-flash-lite" in gem and " 10 " in gem and "610" in gem and "8000" in gem
    # gemini one run {A,B} = 0.0304305; x5 = 0.1521525 -> 0.1522 at 4 places
    assert "0.1522" in gem
    ant = next(line for line in lines if line.startswith("Claude"))
    assert "106110" in ant and "verified" in ant
    total = lines[-1]
    assert total.startswith("Total") and " 20 " in total and "0.2668" in total


def test_unverified_price_is_flagged_in_the_table():
    p, est = est_for("perplexity")
    table = estimate_view.breakdown_table(
        est, estimate_view.engine_tokens([A, B], p, runs=5, max_output=800))
    assert "UNVERIFIED" in table


def test_confidence_is_low_with_an_unverified_price():
    _, est = est_for("gemini", "perplexity")
    c = estimate_view.confidence(est)
    assert c["level"] == "low"
    assert any("perplexity" in r.lower() and "unverified" in r.lower() for r in c["reasons"])


def test_confidence_is_never_high_even_with_verified_prices():
    _, est = est_for("gemini", "anthropic")
    c = estimate_view.confidence(est)
    assert c["level"] == "medium"
    assert any("bytes" in r and "heuristic" in r for r in c["reasons"])
    assert any("search" in r for r in c["reasons"])


def test_openai_search_token_uncertainty_lowers_the_confidence():
    _, est = est_for("openai")
    c = estimate_view.confidence(est)
    assert c["level"] == "low"
    assert any("openai" in r and "UNVERIFIED" in r and "8,000" in r for r in c["reasons"])


def test_what_if_repeats_the_unverified_price_warning():
    w = estimate_view.what_if([A, B], prices("gemini", "perplexity"), 1, max_output=800)
    assert w["engines"]["perplexity"]["price_status"] == "UNVERIFIED"
    assert w["engines"]["gemini"]["price_status"] == "verified"
    text = estimate_view.format_what_if(w)
    assert "UNVERIFIED price" in text
    assert "VERIFY BEFORE RELYING" in text
    plain = estimate_view.format_what_if(
        estimate_view.what_if([A], prices("gemini"), 1, max_output=800))
    assert "UNVERIFIED price" not in plain and "VERIFY BEFORE RELYING" in plain


def test_confidence_mentions_config_override():
    track = {"pricing": {"openai": {"model": "gpt-x", "inputPerMTok": 1, "outputPerMTok": 2}}}
    p = {"openai": cost.resolve_price("openai", None, track)}
    est = cost.estimate_batch([A], p, runs=5, max_output=800)
    c = estimate_view.confidence(est)
    assert any("your config" in r for r in c["reasons"])


def test_assumptions_block_lists_the_constants_that_drive_the_number():
    p, _ = est_for("gemini", "anthropic")
    text = "\n".join(estimate_view.assumptions(p, max_output=800))
    assert f"UTF-8 bytes / {C.BYTES_PER_TOKEN}" in text
    assert "800 output tokens" in text
    assert f"{C.ASSUMED_SEARCHES_PER_CALL} search" in text
    assert "free tier" in text
    assert "not a tokenizer" in text
    assert C.CHECKED_ON in text
    assert "gemini 50" in text and "anthropic 600" in text      # overhead tokens per engine
    assert "no retries" in text


def test_format_details_has_the_three_blocks():
    p, est = est_for("gemini")
    text = estimate_view.format_details([A, B], p, est, runs=5, max_output=800)
    assert "Per-engine breakdown" in text
    assert "Confidence:" in text
    assert "Assumptions:" in text


# --- budget what-if ----------------------------------------------------------------------------

@pytest.mark.parametrize("raw", ["", "0", "-1", "1e3", "1.0\n", " 5", "abc", "1,5",
                                 "0.0000001", "10000000", "１２"])
def test_parse_budget_rejects(raw):
    with pytest.raises(CostError):
        estimate_view.parse_budget(raw)


def test_parse_budget_accepts():
    assert estimate_view.parse_budget("0.10") == 0.10
    assert estimate_view.parse_budget("25") == 25.0


# gemini per call: A = 7+50 = 57 in -> 57*0.25e-6 = 0.00001425; out 800*1.5e-6 = 0.0012;
# search 0.014 -> 0.01521425.  B = 65 in -> 0.00001625 + 0.0012 + 0.014 = 0.01521625.
# One full run of {A, B} = 0.0304305.

def test_what_if_full_runs_hand_computed():
    w = estimate_view.what_if([A, B], prices("gemini"), 0.10, max_output=800)
    g = w["engines"]["gemini"]
    # 0.10 / 0.0304305 = 3.28 -> 3 full runs; leftover 0.10 - 0.0912915 = 0.0087085 < A
    assert g["run_cost_usd"] == pytest.approx(0.0304305, abs=1e-12)
    assert g["full_runs"] == 3 and g["extra_prompts"] == 0 and g["calls_fit"] == 6
    assert g["meets_min_runs"] is False


def test_what_if_partial_run_counts_extra_prompts():
    # 0.0457: one full run (0.0304305) leaves 0.0152695 >= A (0.01521425) -> one extra
    # prompt (A); B (0.01521625) then no longer fits (0.00005525 left).
    g = estimate_view.what_if([A, B], prices("gemini"), 0.0457, max_output=800
                              )["engines"]["gemini"]
    assert (g["full_runs"], g["extra_prompts"], g["calls_fit"]) == (1, 1, 3)


def test_what_if_budget_below_one_call():
    g = estimate_view.what_if([A, B], prices("gemini"), 0.01, max_output=800
                              )["engines"]["gemini"]
    assert (g["full_runs"], g["extra_prompts"], g["calls_fit"]) == (0, 0, 0)


def test_what_if_meets_minimum_runs_at_five_or_more():
    # 0.50 / 0.0304305 = 16.43 -> 16 full runs
    g = estimate_view.what_if([A, B], prices("gemini"), 0.50, max_output=800
                              )["engines"]["gemini"]
    assert g["full_runs"] == 16 and g["meets_min_runs"] is True


def test_what_if_exact_boundary_is_not_lost_to_float_error():
    one = cost.estimate_call("gemini", prices("gemini")["gemini"], A.text, 800)
    w = estimate_view.what_if([A], prices("gemini"), float(f"{one:.8f}"), max_output=800)
    assert w["engines"]["gemini"]["full_runs"] == 1


def test_what_if_float_noise_above_the_budget_does_not_hide_an_exact_fit():
    # openai, prompt "ab": the float estimate is 0.014560400000000001 while the exact value
    # is 0.01456040 (3+200 in-tokens x 0.40e-6 + 800 x 1.60e-6 + 0.010 search).
    p = Prompt("p", "branded", "ab")
    one = cost.estimate_call("openai", prices("openai")["openai"], "ab", 800)
    assert one > 0.01456040
    g = estimate_view.what_if([p], prices("openai"), 0.01456040, max_output=800
                              )["engines"]["openai"]
    assert g["full_runs"] == 1


def test_what_if_leftover_exactly_equal_to_the_next_prompt_still_fits_it():
    # one run 0.0304305 + A 0.01521425 = 0.04564475 exactly
    g = estimate_view.what_if([A, B], prices("gemini"), 0.04564475, max_output=800
                              )["engines"]["gemini"]
    assert (g["full_runs"], g["extra_prompts"], g["calls_fit"]) == (1, 1, 3)


def test_what_if_exactly_five_runs_meets_the_minimum():
    # 5 x 0.0304305 = 0.1521525
    w = estimate_view.what_if([A, B], prices("gemini"), 0.1521525, max_output=800)
    assert w["engines"]["gemini"]["full_runs"] == 5
    assert w["engines"]["gemini"]["meets_min_runs"] is True
    assert "--allow-few-runs" not in estimate_view.format_what_if(w)
    w4 = estimate_view.what_if([A, B], prices("gemini"), 0.152, max_output=800)
    assert w4["engines"]["gemini"]["full_runs"] == 4
    assert w4["engines"]["gemini"]["meets_min_runs"] is False


def test_config_price_is_labelled_in_the_table():
    track = {"pricing": {"openai": {"model": "gpt-x", "inputPerMTok": 1, "outputPerMTok": 2}}}
    p = {"openai": cost.resolve_price("openai", None, track)}
    est = cost.estimate_batch([A], p, runs=5, max_output=800)
    table = estimate_view.breakdown_table(
        est, estimate_view.engine_tokens([A], p, runs=5, max_output=800))
    assert table.splitlines()[1].rstrip().endswith("config")


def test_what_if_all_engines_together():
    # anthropic: A 0.0114607 + B 0.0114615 = 0.0229222 per run; with gemini 0.0533527 per
    # run for both engines; 0.50 / 0.0533527 = 9.37 -> 9 full runs of every engine.
    w = estimate_view.what_if([A, B], prices("gemini", "anthropic"), 0.50, max_output=800)
    assert w["engines"]["anthropic"]["run_cost_usd"] == pytest.approx(0.0229222, abs=1e-12)
    assert w["all_engines"]["run_cost_usd"] == pytest.approx(0.0533527, abs=1e-12)
    assert w["all_engines"]["full_runs"] == 9
    assert w["prompts"] == 2 and w["budget_usd"] == 0.50


def test_format_what_if_wording():
    w = estimate_view.what_if([A, B], prices("gemini", "anthropic"), 0.10, max_output=800)
    text = estimate_view.format_what_if(w)
    assert "Budget what-if" in text and "$0.10" in text
    assert "2 prompt(s)" in text
    assert "--allow-few-runs" in text            # below the 5-run minimum
    assert "nothing is sent" in text
    assert "estimate, not a quote" in text
    w2 = estimate_view.what_if([A], prices("gemini"), 5, max_output=800)
    assert "--allow-few-runs" not in estimate_view.format_what_if(w2)


def test_what_if_json_is_serialisable():
    w = estimate_view.what_if([A, B], prices("gemini"), 1, max_output=800)
    assert json.loads(json.dumps(w))["engines"]["gemini"]["full_runs"] >= 0
