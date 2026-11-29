"""First-party keyword engine: striking distance, cannibalization, decay, clusters, questions.

Every expected value below was computed by hand from tests/fixtures/keywords/*.csv (see the
comments), not by running the code under test.
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest
from omnirank.keywords import engine, text
from omnirank.packs.gsc import load_export

FIX = Path(__file__).parent / "fixtures" / "keywords"


@pytest.fixture(scope="module")
def table():
    return load_export(FIX / "gsc_queries_pages.csv")


@pytest.fixture(scope="module")
def stats(table):
    return engine.aggregate_queries(table)


# --- tokeniser ----------------------------------------------------------------------------------

def test_tokenise_keeps_bengali_conjuncts_and_marks():
    # vowel signs/virama (category M) and ZWNJ/ZWJ inside a word must not split it
    assert text.tokens("কেন দৌড়ানো জরুরি") == ["কেন", "দৌড়ানো", "জরুরি"]
    assert text.tokens("র‍্যাব খবর") == ["র‍্যাব", "খবর"]


def test_tokenise_splits_punctuation_and_casefolds_nfkc():
    assert text.tokens("Best-Running  SHOES, 2026!") == ["best", "running", "shoes", "2026"]
    assert text.tokens("ＡＢＣ") == ["abc"]          # full-width letters NFKC-fold


def test_content_tokens_drop_stopwords_and_light_plural_strip():
    assert text.content_tokens("how to choose running shoes") == ["choose", "running", "shoe"]
    assert text.content_tokens("nike air zoom pegasus")[-1] == "pegasus"   # "us" kept
    assert text.content_tokens("glass") == ["glass"]                        # "ss" kept
    assert text.content_tokens("কেন দৌড়ানো জরুরি") == ["দৌড়ানো", "জরুরি"]


# --- aggregation --------------------------------------------------------------------------------

def test_aggregate_queries_sums_clicks_impressions_and_weights_position(stats):
    by = {s.query: s for s in stats}
    best = by["best running shoes"]
    assert (best.clicks, best.impressions) == (35, 1000)
    assert best.position == pytest.approx(11.4)        # (9*600 + 15*400) / 1000
    assert best.top_page == "https://example.com/shoes/best"      # 600 > 400 impressions
    assert len(stats) == 13 - 2                         # two queries appear on two pages
    # deterministic: impressions descending, then query
    assert [s.query for s in stats][:3] == ["best running shoes", "running shoes",
                                            "how to choose running shoes"]


# --- striking distance --------------------------------------------------------------------------

def test_striking_distance_8_to_20_inclusive_and_floor(stats):
    got = engine.striking(stats, min_impressions=10)
    # 8.0 and 20.0 are in; 7.5, 20.5 out; "tiny query" (5 impressions) under the floor
    assert [r["query"] for r in got] == [
        "best running shoes", "how to choose running shoes", "কেন দৌড়ানো জরুরি",
        "nike air zoom pegasus", "দৌড়ানো জরুরি কেন", "nike air zoom review"]
    first = got[0]
    assert first["position"] == 11.4 and first["impressions"] == 1000
    assert first["clicks"] == 35 and first["top_page"] == "https://example.com/shoes/best"
    assert first["intent"] == "commercial" and "evidence" not in first   # plain arithmetic


def test_striking_requires_position_column():
    from omnirank.packs.gsc import Table
    t = Table("x", columns={"query": "Query", "clicks": "Clicks"})
    assert engine.striking(engine.aggregate_queries(t), min_impressions=1) is None


def test_striking_never_estimates_click_gain(stats):
    for r in engine.striking(stats, min_impressions=10):
        assert not {"estimated_clicks", "potential_clicks", "traffic_gain"} & set(r)


# --- cannibalization (reused from packs.gsc) ----------------------------------------------------

def test_cannibalization_reuses_pack_computation(table):
    got = engine.cannibalization(table)
    assert [(c["query"], c["total_impressions"], len(c["pages"])) for c in got] == [
        ("best running shoes", 1000, 2), ("running shoes", 900, 2)]


# --- decay --------------------------------------------------------------------------------------

def test_decay_two_exports_integer_math():
    prev = load_export(FIX / "pages_prev.csv")
    cur = load_export(FIX / "pages_cur.csv")
    d = engine.decay(cur, prev)
    # /a 100 -> 60 (-40.0%) qualifies; /b 50 -> 48 drops < 10 clicks; /c has < 20 previous clicks
    assert [(x["page"], x["previous_clicks"], x["current_clicks"], x["drop_pct"])
            for x in d["decayed"]] == [("https://example.com/a", 100, 60, 40.0)]
    assert d["absent_from_current"] == []
    assert d["mode"] == "two-exports"


def test_decay_unavailable_without_second_window(table):
    assert engine.decay(table, None) is None


# --- questions and intent -----------------------------------------------------------------------

def test_questions_english_and_bengali_from_own_queries(stats):
    got = engine.questions(stats, min_impressions=10)
    assert [(q["query"], q["impressions"]) for q in got] == [
        ("how to choose running shoes", 300), ("কেন দৌড়ানো জরুরি", 150),
        ("দৌড়ানো জরুরি কেন", 60)]


@pytest.mark.parametrize("q, expected", [
    ("how do i fix a leak", True), ("what is seo", True), ("can dogs eat rice", True),
    ("is it safe", True), ("does tea help", True), ("where to buy", True),
    ("শুরু করব কীভাবে", True), ("কোথায় পাব", True), ("কখন যাবো", True),
    ("running shoes?", True), ("nike is great", False), ("shoes that can run", False),
    ("whole foods", False), ("however long", False),
    ("whatsapp web", False), ("island hotels", False), ("best running shoes", False),
])
def test_question_detection(q, expected):
    assert engine.is_question(q) is expected


@pytest.mark.parametrize("q, label", [
    ("login mysite", "navigational"), ("buy running shoes online", "transactional"),
    ("best running shoes", "commercial"), ("nike air zoom review", "commercial"),
    ("how to choose running shoes", "informational"),
    ("কেন দৌড়ানো জরুরি", "informational"), ("running shoe", "unclassified"),
    ("জুতা দাম", "transactional"),
])
def test_intent_labels_are_heuristic(q, label):
    assert engine.intent(q) == label


# --- clusters -----------------------------------------------------------------------------------

def test_clusters_hand_computed(stats):
    res = engine.cluster(stats)
    got = [(c["label"], c["size"], c["impressions"], c["clicks"]) for c in res["clusters"]]
    assert got == [
        ("best running shoes", 5, 2490, 72),     # 1000+200+900+300+90 ; 35+10+22+4+1
        ("কেন দৌড়ানো জরুরি", 2, 210, 3),
        ("nike air zoom pegasus", 2, 120, 3),
    ]
    assert sorted(res["clusters"][0]["queries"]) == sorted([
        "best running shoes", "running shoe", "running shoes",
        "how to choose running shoes", "buy running shoes online"])
    assert res["singletons"] == 2 and res["considered"] == 11
    assert res["thresholds"]["token_jaccard"] == "1/2"
    assert res["evidence"] == "[experimental]"
    assert res["clusters"][0]["intents"] == {"commercial": 1, "informational": 1,
                                             "transactional": 1, "unclassified": 2}


def test_cluster_threshold_is_exact_half():
    # {a,b} vs {a,c}: 1/3 -> separate; {a,b} vs {a,b,c}: 2/3 -> merged; {a,b,c,d} vs {a,b}: 1/2
    s = [engine.QueryStat(q, 1, 100, 5.0, None) for q in
         ("alpha beta", "alpha gamma", "alpha beta delta", "alpha beta gamma delta")]
    res = engine.cluster(s)
    assert res["clusters"][0]["size"] == 4   # chain: all connect through alpha beta
    pair = engine.cluster([engine.QueryStat(q, 1, 100, 5.0, None)
                           for q in ("alpha beta", "alpha gamma")])
    assert pair["clusters"] == [] and pair["singletons"] == 2


def test_cluster_is_order_independent_and_capped(stats):
    a = engine.cluster(list(stats))
    b = engine.cluster(list(reversed(stats)))
    assert a["clusters"] == b["clusters"]
    capped = engine.cluster(stats, max_queries=3)
    assert capped["considered"] == 3 and capped["skipped_beyond_cap"] == 8


def test_token_fanout_cap_is_enforced_at_exactly_the_documented_limit():
    from omnirank.keywords import constants as C
    n = C.CLUSTER_MAX_TOKEN_FANOUT

    def stats_for(total):
        names = ["hotel"] + [f"hotel w{i}" for i in range(total - 1)]
        return [engine.QueryStat(q, 1, 100 + total - i, 5.0, None) for i, q in enumerate(names)]
    # "hotel" shared by exactly n queries: still used, everything merges into one cluster
    assert engine.cluster(stats_for(n))["clusters"][0]["size"] == n
    # shared by n+1 queries: not used to find candidates, so nothing is compared or merged
    over = engine.cluster(stats_for(n + 1))
    assert over["clusters"] == [] and over["singletons"] == n + 1


# --- volumes ------------------------------------------------------------------------------------

def test_volumes_import_matches_only_what_the_user_supplied(stats):
    vols, info = engine.load_volumes(FIX / "volumes.csv")
    assert info == {"rows": 4, "bad_rows": 1}
    got = engine.striking(stats, min_impressions=10, volumes=vols)
    by = {r["query"]: r for r in got}
    assert by["best running shoes"]["volume"] == 1900
    assert by["best running shoes"]["difficulty"] == 34.0
    assert by["কেন দৌড়ানো জরুরি"]["volume"] == 70
    # a bad volume row is dropped, not guessed; unsupplied queries stay None
    assert by["how to choose running shoes"]["volume"] is None
    assert by["how to choose running shoes"]["difficulty"] is None
    assert by["nike air zoom pegasus"]["volume"] is None


def test_volumes_rejects_missing_columns(tmp_path):
    p = tmp_path / "v.csv"
    p.write_text("term,searches\nfoo,3\n", encoding="utf-8")
    with pytest.raises(engine.KeywordsError, match="keyword.*volume"):
        engine.load_volumes(p)


def test_volumes_never_fabricate_difficulty_range(tmp_path):
    p = tmp_path / "v.csv"
    p.write_text("keyword,volume,difficulty\na,5,150\nb,-3,10\nc,7,abc\n=cmd,9,1\n",
                 encoding="utf-8")
    vols, info = engine.load_volumes(p)
    assert vols["a"] == (5, None)          # difficulty outside 0..100 is not used
    assert "b" not in vols                 # negative volume is a bad row
    assert vols["c"] == (7, None)
    assert info == {"rows": 4, "bad_rows": 1} and vols["=cmd"] == (9, 1.0)


# --- analyse() ----------------------------------------------------------------------------------

def test_analyse_all_modes_report_shape_and_notice(table):
    prev = load_export(FIX / "pages_prev.csv")
    rep = engine.analyse(table, modes=("striking", "cannibal", "cluster", "questions", "decay"),
                         previous=None)
    assert rep["notice"] == ("No search volume or keyword difficulty is shown unless you "
                             "supply it with --volumes; a paid keyword index is needed for "
                             "those numbers.")
    assert rep["decay"] is None and any("decay" in n for n in rep["notes"])
    assert len(rep["striking"]) == 6 and len(rep["clusters"]["clusters"]) == 3
    assert rep["rows"] == 13 and rep["queries"] == 11
    assert prev  # fixture sanity


# --- hostile / scale ----------------------------------------------------------------------------

def test_200k_rows_run_in_a_few_seconds(tmp_path):
    p = tmp_path / "big.csv"
    lines = ["Query,Page,Clicks,Impressions,CTR,Position"]
    for i in range(200_000):
        lines.append(f"kw{i % 40_000} term{i % 97} word{i % 13},https://e.com/p{i % 500},"
                     f"{i % 7},{(i % 90) + 10},1%,{(i % 400) / 10 + 1}")
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    t0 = time.monotonic()
    t = load_export(p)
    rep = engine.analyse(t, modes=("striking", "cannibal", "cluster", "questions"),
                         previous=None)
    assert time.monotonic() - t0 < 40       # generous bound; a quiet laptop needs a few seconds
    assert rep["rows"] == 200_000


# --- review fixes -------------------------------------------------------------------------------

def test_striking_compares_raw_average_not_rounded():
    def st(pos):
        return [engine.QueryStat("q", 1, 100, pos, None)]
    assert engine.striking(st(7.95), min_impressions=1) == []      # rounds to 8.0 but is < 8
    assert engine.striking(st(20.04), min_impressions=1) == []     # rounds to 20.0 but is > 20
    assert len(engine.striking(st(8.0), min_impressions=1)) == 1
    assert len(engine.striking(st(20.0), min_impressions=1)) == 1


def test_section_evidence_tags(table):
    rep = engine.analyse(table, modes=engine.MODES, previous=load_export(FIX / "pages_prev.csv"))
    tags = rep["evidence_tags"]
    assert tags["decay"] == "[correlational]" and tags["cannibal"] == "[correlational]"
    assert tags["cluster"] == tags["questions"] == tags["intent"] == "[experimental]"
    assert tags["striking"] == "arithmetic on Search Console averages"
    assert rep["decay"]["evidence"] == "[correlational]"
    assert all(c["evidence"] == "[correlational]" for c in rep["cannibalization"])


def test_default_decay_on_queries_only_export_is_skipped_with_note(tmp_path):
    p = tmp_path / "q.csv"
    p.write_text("Query,Clicks,Impressions,Position\nfoo bar,1,100,10\n", encoding="utf-8")
    t = load_export(p)
    rep = engine.analyse(t, modes=engine.MODES, previous=t)
    assert rep["decay"] is None and any("decay" in n and "Page" in n for n in rep["notes"])


def test_cluster_sorts_before_cap_and_default_cap(stats):
    from omnirank.keywords import constants as C
    assert C.CLUSTER_MAX_QUERIES == 5000
    a = engine.cluster(list(stats), max_queries=5)
    b = engine.cluster(list(reversed(stats)), max_queries=5)
    assert a == b and a["considered"] == 5
    # the five highest-impression queries are the ones kept
    kept = {q for c in a["clusters"] for q in c["queries"]}
    assert "tiny query" not in kept and "best running shoes" in kept


def test_pair_budget_truncates_with_a_clear_flag(monkeypatch):
    from omnirank.keywords import constants as C
    monkeypatch.setattr(C, "CLUSTER_MAX_PAIRS", 10)
    s = [engine.QueryStat(f"hotel w{i}", 1, 1000 - i, 5.0, None) for i in range(60)]
    s.append(engine.QueryStat("hotel", 1, 5000, 5.0, None))
    res = engine.cluster(s)
    assert res["truncated"] is True and res["thresholds"]["max_pairs"] == 10
    from omnirank.keywords import report
    big = engine.analyse(load_export(FIX / "gsc_queries_pages.csv"), modes=("cluster",))
    assert big["clusters"]["truncated"] is True
    assert any("clustering truncated: pair budget reached" in n for n in big["notes"])
    assert "clustering truncated: pair budget reached" in report.to_text(big)
    monkeypatch.undo()
    rep = engine.analyse(load_export(FIX / "gsc_queries_pages.csv"), modes=("cluster",))
    assert rep["clusters"]["truncated"] is False
    assert not any("pair budget" in n for n in rep["notes"])


def test_adversarial_clustering_is_bounded_in_time():
    """50k queries where every token sits in ~290 queries (just under the fan-out cap):
    ~20M candidate comparisons without a budget."""
    n, vocab = 50_000, 517
    s = []
    for i in range(n):
        toks = [f"t{(i * 7 + k * 131) % vocab}" for k in range(3)]
        s.append(engine.QueryStat(" ".join(toks) + f" u{i}", 1, 100 + i % 50, 5.0, None))
    t0 = time.monotonic()
    res = engine.cluster(s, max_queries=50_000)
    assert time.monotonic() - t0 < 10
    assert res["truncated"] is True       # ~20M candidate pairs > the 3M budget


def test_missing_volume_text_is_na(stats):
    from omnirank.keywords import report
    vols, _ = engine.load_volumes(FIX / "volumes.csv")
    rep = engine.analyse(load_export(FIX / "gsc_queries_pages.csv"), modes=("striking",),
                         volumes=vols, volume_info={"rows": 4, "bad_rows": 1})
    text_out = report.to_text(rep)
    assert "volume n/a" in text_out and "difficulty n/a" in text_out
    csv_out = report.to_csv(rep, "striking")
    assert "n/a" in csv_out
    assert rep["striking"][1]["volume"] is None            # JSON stays null
