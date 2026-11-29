"""Cost estimates (dated pricing table + config overrides) and the per-engine statistics
for `omnirank track ai`. Pure functions, no network."""
import math

import pytest
from omnirank.track import constants, cost, stats
from omnirank.track.ai_prompts import BrandSpec, Prompt
from omnirank.track.cost import CostError

P = [Prompt("a", "branded", "What is Acme?"), Prompt("b", "local", "ঢাকায় সেরা কোনটি?")]


# --- pricing ----------------------------------------------------------------------------------

def test_default_prices_come_from_the_dated_table():
    for engine in constants.ENGINES:
        price = cost.resolve_price(engine, None, None)
        assert price.model == constants.DEFAULT_MODELS[engine]
        row = constants.PRICING[engine][price.model]
        assert price.input == row["input"] and price.output == row["output"]
        assert price.checked_on == constants.CHECKED_ON
        assert not price.overridden


def test_perplexity_price_is_marked_unverified():
    assert cost.resolve_price("perplexity", None, None).verified is False


def test_unknown_model_without_override_is_refused():
    with pytest.raises(CostError, match="no price"):
        cost.resolve_price("openai", "gpt-unknown-9", None)


def test_config_model_choice_uses_the_table():
    price = cost.resolve_price("anthropic", None, {"models": {"anthropic": "claude-sonnet-5-5"}})
    assert price.model == "claude-sonnet-5-5" and price.input == 2.00


def test_config_override_replaces_the_price():
    track = {"pricing": {"openai": {"model": "gpt-custom", "inputPerMTok": 1.5,
                                    "outputPerMTok": 6, "perSearch": 0.02,
                                    "searchInputTokens": 100, "checkedOn": "2026-12-01",
                                    "source": "my invoice"}}}
    price = cost.resolve_price("openai", None, track)
    assert (price.model, price.input, price.output, price.per_search) == ("gpt-custom", 1.5, 6,
                                                                         0.02)
    assert price.overridden and price.search_input_tokens == 100
    assert price.checked_on == "2026-12-01"


@pytest.mark.parametrize("bad", [
    {"model": "m", "inputPerMTok": -1, "outputPerMTok": 1},
    {"model": "m", "inputPerMTok": float("nan"), "outputPerMTok": 1},
    {"model": "m", "inputPerMTok": True, "outputPerMTok": 1},
    {"model": "m", "inputPerMTok": 1},
    {"model": "", "inputPerMTok": 1, "outputPerMTok": 1},
    {"model": "m\n", "inputPerMTok": 1, "outputPerMTok": 1},
    {"model": "m", "inputPerMTok": 1, "outputPerMTok": 1e9},
    {"model": "m", "inputPerMTok": 1, "outputPerMTok": 1, "surprise": 1},
])
def test_bad_overrides_are_refused(bad):
    with pytest.raises(CostError):
        cost.resolve_price("openai", None, {"pricing": {"openai": bad}})


def test_model_id_is_validated():
    with pytest.raises(CostError):
        cost.resolve_price("gemini", "../../etc", None)


# --- estimate ---------------------------------------------------------------------------------

def test_call_estimate_formula():
    price = cost.resolve_price("anthropic", None, None)
    text = "What is Acme?"
    tin, tout = cost.call_tokens("anthropic", price, text, 800)
    expected_in = math.ceil(len(text.encode()) / constants.BYTES_PER_TOKEN) + \
        constants.REQUEST_OVERHEAD_TOKENS["anthropic"] + price.search_input_tokens
    assert (tin, tout) == (expected_in, 800)
    usd = cost.estimate_call("anthropic", price, text, 800)
    assert usd == pytest.approx(expected_in * 0.10 / 1e6 + 800 * 0.50 / 1e6 + 0.010)


def test_bengali_prompt_costs_more_tokens_than_latin_of_same_length():
    price = cost.resolve_price("openai", None, None)
    assert cost.call_tokens("openai", price, "ঢাকা", 1)[0] > cost.call_tokens("openai", price,
                                                                              "abcd", 1)[0]


def test_batch_estimate_is_prompts_times_runs_per_engine_and_never_blended():
    prices = {e: cost.resolve_price(e, None, None) for e in ("gemini", "perplexity")}
    est = cost.estimate_batch(P, prices, runs=5, max_output=800)
    assert est["calls"] == 2 * 2 * 5
    for e, price in prices.items():
        per = sum(cost.estimate_call(e, price, p.text, 800) for p in P) * 5
        assert est["engines"][e]["usd"] == pytest.approx(per)
        assert est["engines"][e]["calls"] == 10
    assert est["total_usd"] == pytest.approx(sum(v["usd"] for v in est["engines"].values()))


def test_batch_estimate_skips_completed_calls():
    prices = {"gemini": cost.resolve_price("gemini", None, None)}
    est = cost.estimate_batch(P, prices, runs=5, max_output=800,
                              done={("gemini", "a", 0), ("gemini", "a", 1)})
    assert est["engines"]["gemini"]["calls"] == 8


def test_format_estimate_shows_per_engine_total_and_warning():
    prices = {e: cost.resolve_price(e, None, None) for e in constants.ENGINES}
    text = cost.format_estimate(cost.estimate_batch(P, prices, runs=5, max_output=800))
    for e in constants.ENGINES:
        assert prices[e].model in text
    assert "VERIFY BEFORE RELYING" in text
    assert "Total" in text and "UNVERIFIED" in text


def test_actual_cost_from_usage_and_fallback():
    price = cost.resolve_price("anthropic", None, None)
    usd, basis = cost.actual_cost(price, {"input_tokens": 1000, "output_tokens": 100,
                                          "searches": 1}, fallback=9.0)
    assert basis == "usage"
    assert usd == pytest.approx(1000 * 0.10 / 1e6 + 100 * 0.50 / 1e6 + 0.010)
    assert cost.actual_cost(price, None, fallback=0.5) == (0.5, "estimate")
    assert cost.actual_cost(price, {"input_tokens": None, "output_tokens": 3},
                            fallback=0.5) == (0.5, "estimate")


def test_actual_cost_adds_per_request_fee():
    price = cost.resolve_price("perplexity", None, None)
    usd, _ = cost.actual_cost(price, {"input_tokens": 0, "output_tokens": 0, "searches": 0},
                              fallback=1)
    assert usd == pytest.approx(0.012)


def test_parse_max_cost():
    assert cost.parse_max_cost("1.50") == 1.5
    for bad in ("-1", "0", "nan", "inf", "abc", "1e9", "1,5", "5000", "1000.01"):
        with pytest.raises(CostError):
            cost.parse_max_cost(bad)


# --- statistics -------------------------------------------------------------------------------

BRAND = BrandSpec("Acme", (), ("acme.example",), ("Globex",))


def rec(engine, pid, run, mentioned, *, rank=None, sentiment="neutral", co=(), domains=None,
        status="ok"):
    return {"engine": engine, "prompt_id": pid, "run": run, "status": status,
            "analysis": {"mentioned": mentioned, "first_mention_rank": rank,
                         "co_mentions": list(co),
                         "sentiment": sentiment if mentioned else "not mentioned"},
            "cited_domains": domains}


def test_per_engine_mention_rate_wording_and_no_blend():
    rs = [rec("gemini", "a", i, i < 3, rank=1) for i in range(5)] + \
         [rec("openai", "a", i, i < 1, rank=2) for i in range(5)]
    s = stats.summarize(rs, BRAND)
    assert s["engines"]["gemini"]["mentioned"] == 3 and s["engines"]["gemini"]["runs"] == 5
    assert s["engines"]["openai"]["mentioned"] == 1
    assert "total" not in s and "score" not in str(s).lower()


def test_failed_runs_are_not_counted_as_runs():
    rs = [rec("gemini", "a", 0, True, rank=1), rec("gemini", "a", 1, False, status="error")]
    e = stats.summarize(rs, BRAND)["engines"]["gemini"]
    assert e["runs"] == 1 and e["failed"] == 1


def test_citation_rate_is_na_without_citation_data():
    rs = [rec("openai", "a", i, True, rank=1, domains=None) for i in range(5)]
    assert stats.summarize(rs, BRAND)["engines"]["openai"]["citation_rate"] is None


def test_citation_rate_counts_brand_domain_and_subdomains_only():
    rs = [rec("gemini", "a", 0, True, rank=1, domains=["blog.acme.example", "x.org"]),
          rec("gemini", "a", 1, True, rank=1, domains=["notacme.example"]),
          rec("gemini", "a", 2, True, rank=1, domains=[]),
          rec("gemini", "a", 3, True, rank=1, domains=None)]
    e = stats.summarize(rs, BRAND)["engines"]["gemini"]
    assert e["runs_with_citations"] == 3
    assert e["brand_cited"] == 1
    assert e["citation_rate"] == pytest.approx(1 / 3)


def test_variance_per_prompt_and_unstable_count():
    rs = [rec("gemini", "a", i, True, rank=1) for i in range(5)] + \
         [rec("gemini", "b", i, i % 2 == 0, rank=1) for i in range(5)]
    e = stats.summarize(rs, BRAND)["engines"]["gemini"]
    assert e["prompts"]["a"]["variance"] == 0.0
    # indicators 1,0,1,0,1: sample variance (n-1) = 0.3
    assert e["prompts"]["b"]["variance"] == pytest.approx(0.3)
    assert e["unstable_prompts"] == 1
    assert e["mean_variance"] == pytest.approx(0.15)


def test_single_run_variance_is_none():
    e = stats.summarize([rec("gemini", "a", 0, True, rank=1)], BRAND)["engines"]["gemini"]
    assert e["prompts"]["a"]["variance"] is None


def test_rank_sentiment_and_co_mentions():
    rs = [rec("anthropic", "a", 0, True, rank=1, sentiment="positive", co=["Globex"]),
          rec("anthropic", "a", 1, True, rank=2, sentiment="negative", co=["Globex"]),
          rec("anthropic", "a", 2, True, rank=3, sentiment="positive"),
          rec("anthropic", "a", 3, False, co=["Globex"])]
    e = stats.summarize(rs, BRAND)["engines"]["anthropic"]
    assert e["first_mention_rank_median"] == 2
    assert e["first_mention_rank_counts"] == {"1": 1, "2": 1, "3": 1}
    assert e["sentiment"] == {"positive": 2, "negative": 1, "not mentioned": 1}
    assert e["competitors"]["Globex"] == {"runs_mentioned": 3, "runs_with_brand": 2}


def test_cross_engine_overlap_is_jaccard_of_cited_domains():
    rs = [rec("gemini", "a", 0, True, rank=1, domains=["a.com", "b.com"]),
          rec("openai", "a", 0, True, rank=1, domains=["b.com", "c.com"]),
          rec("anthropic", "a", 0, True, rank=1, domains=None),
          rec("perplexity", "a", 0, True, rank=1, domains=[])]
    ov = stats.summarize(rs, BRAND)["overlap"]
    assert ov["gemini|openai"] == pytest.approx(1 / 3)
    assert ov["anthropic|gemini"] is None
    assert ov["gemini|perplexity"] == 0.0         # perplexity returned an empty list


def test_wording_never_says_ranking():
    rs = [rec("gemini", "a", i, i < 2, rank=1) for i in range(5)]
    text = stats.format_summary(stats.summarize(rs, BRAND), BRAND)
    assert "your brand appeared in 2 of 5 runs" in text
    assert "ranking is" not in text.lower() and "ai score" not in text.lower()
    assert "not user-panel data" in text
    assert "vary from run to run" in text
    assert "[heuristic]" in text
