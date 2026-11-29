"""Prompt-set validation and the mention / sentiment / citation-domain extraction used by
`omnirank track ai` (pure functions; fixtures include Bengali)."""
import json

import pytest
from omnirank.track import ai_prompts, analysis
from omnirank.track.ai_prompts import BrandSpec, PromptError


def write(tmp_path, data, name="prompts.json"):
    p = tmp_path / name
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return p


GOOD = {"version": 1, "prompts": [
    {"id": "branded-1", "category": "branded", "text": "What is Acme?"},
    {"id": "category-1", "category": "category", "text": "Best invoicing tools?"},
    {"id": "cmp-1", "category": "comparison", "text": "Acme vs Globex?"},
    {"id": "how-1", "category": "how-to", "text": "How do I send an invoice?"},
    {"id": "local-bn", "category": "local", "text": "ঢাকায় সেরা হিসাব সফটওয়্যার কোনটি?"},
]}


# --- prompt file ------------------------------------------------------------------------------

def test_valid_prompt_file_loads_all_categories(tmp_path):
    ps = ai_prompts.load_prompts(write(tmp_path, GOOD))
    assert [p.id for p in ps] == ["branded-1", "category-1", "cmp-1", "how-1", "local-bn"]
    assert ps[4].text == "ঢাকায় সেরা হিসাব সফটওয়্যার কোনটি?"
    assert {p.category for p in ps} == set(ai_prompts.CATEGORIES)


@pytest.mark.parametrize("bad_id", ["", "Upper", "-lead", "a b", "a/b", "../x", "x\n",
                                    "a" * 65, "ক", "id_1", "x."])
def test_bad_ids_are_refused(tmp_path, bad_id):
    data = {"prompts": [{"id": bad_id, "category": "branded", "text": "x"}]}
    with pytest.raises(PromptError):
        ai_prompts.load_prompts(write(tmp_path, data))


def test_id_with_trailing_newline_is_refused_by_fullmatch(tmp_path):
    data = {"prompts": [{"id": "ok\n", "category": "branded", "text": "x"}]}
    with pytest.raises(PromptError):
        ai_prompts.load_prompts(write(tmp_path, data))


@pytest.mark.parametrize("prompt", [
    {"id": "a", "category": "news", "text": "x"},
    {"id": "a", "category": "branded", "text": ""},
    {"id": "a", "category": "branded", "text": "   "},
    {"id": "a", "category": "branded", "text": 5},
    {"id": "a", "category": "branded", "text": "x" * 2001},
    {"id": "a", "category": "branded", "text": "bell \x07 here"},
    {"id": "a", "category": "branded", "text": "esc \x1b[31m"},
    {"id": "a", "category": "branded", "text": "x", "extra": 1},
    {"id": "a", "category": "branded"},
    "not an object",
])
def test_bad_prompts_are_refused(tmp_path, prompt):
    with pytest.raises(PromptError):
        ai_prompts.load_prompts(write(tmp_path, {"prompts": [prompt]}))


def test_duplicate_ids_are_refused(tmp_path):
    data = {"prompts": [{"id": "a", "category": "branded", "text": "x"},
                        {"id": "a", "category": "local", "text": "y"}]}
    with pytest.raises(PromptError, match="duplicate"):
        ai_prompts.load_prompts(write(tmp_path, data))


def test_too_many_prompts_are_refused(tmp_path):
    data = {"prompts": [{"id": f"p{i}", "category": "branded", "text": "x"}
                        for i in range(ai_prompts.MAX_PROMPTS + 1)]}
    with pytest.raises(PromptError, match="at most"):
        ai_prompts.load_prompts(write(tmp_path, data))


def test_empty_and_wrong_shapes_are_refused(tmp_path):
    for data in ({"prompts": []}, {"prompts": {}}, [], {"version": 2, "prompts": GOOD["prompts"]},
                 {"prompts": GOOD["prompts"], "unknown": True}):
        with pytest.raises(PromptError):
            ai_prompts.load_prompts(write(tmp_path, data))


def test_oversized_file_is_refused_before_parsing(tmp_path):
    p = tmp_path / "big.json"
    p.write_bytes(b" " * (ai_prompts.MAX_FILE_BYTES + 1))
    with pytest.raises(PromptError, match="larger"):
        ai_prompts.load_prompts(p)


def test_invalid_json_and_missing_file(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text("{nope")
    with pytest.raises(PromptError, match="JSON"):
        ai_prompts.load_prompts(p)
    with pytest.raises(PromptError, match="cannot read"):
        ai_prompts.load_prompts(tmp_path / "missing.json")


def test_text_is_nfc_normalized(tmp_path):
    decomposed = "é"           # é decomposed
    ps = ai_prompts.load_prompts(write(tmp_path, {"prompts": [
        {"id": "a", "category": "branded", "text": decomposed}]}))
    assert ps[0].text == "é"


# --- brand spec -------------------------------------------------------------------------------

def test_brand_from_config_uses_site_name_aliases_domain_and_competitors():
    raw = {"site": {"name": "Acme", "url": "https://www.acme.example/", "legalName": "Acme Ltd"},
           "competitors": ["Globex", "Initech"],
           "track": {"brandAliases": ["অ্যাকমি"], "brandDomains": ["acme.com.bd"]}}
    spec = ai_prompts.brand_from_config(raw)
    assert spec.name == "Acme"
    assert "Acme Ltd" in spec.aliases and "অ্যাকমি" in spec.aliases
    assert spec.domains == ("acme.example", "acme.com.bd")
    assert spec.competitors == ("Globex", "Initech")


def test_brand_override_and_extra_competitors():
    spec = ai_prompts.brand_from_config(None, brand="Acme", competitors=["Globex"])
    assert spec.name == "Acme" and spec.competitors == ("Globex",)


def test_no_brand_is_an_error():
    with pytest.raises(PromptError, match="brand"):
        ai_prompts.brand_from_config(None)


@pytest.mark.parametrize("name", ["", "  ", "x" * 101, "a\x00b", "---"])
def test_bad_brand_names_are_refused(name):
    with pytest.raises(PromptError):
        ai_prompts.brand_from_config(None, brand=name)


def test_brand_domain_must_be_a_host():
    raw = {"site": {"name": "Acme", "url": "https://acme.example"},
           "track": {"brandDomains": ["https://evil/x"]}}
    with pytest.raises(PromptError):
        ai_prompts.brand_from_config(raw)


# --- mention matching -------------------------------------------------------------------------

def test_mentions_are_case_insensitive_whole_words():
    assert analysis.find_first("We like ACME a lot", ["Acme"]) == 8
    assert analysis.find_first("acme.", ["Acme"]) == 0


@pytest.mark.parametrize("text", ["Acmeology is great", "the NeoAcme tool", "acme_corp",
                                  "acme2", "xacme"])
def test_no_substring_false_positives(text):
    assert analysis.find_first(text, ["Acme"]) is None


def test_bengali_word_boundaries_respect_vowel_signs():
    # "ঢাকা" must not match inside a longer word ("ঢাকাওয়ালা": ও is a known ending, but
    # the word continues after it). "ঢাকাই" (emphatic/adjectival ই) is a known ending.
    assert analysis.find_first("ঢাকাওয়ালা এসেছে", ["ঢাকা"]) is None
    assert analysis.find_first("ঢাকাই শাড়ি", ["ঢাকা"]) == 0
    assert analysis.find_first("আমি ঢাকা যাব", ["ঢাকা"]) == 4
    # a mark after the name continues the word (U+09BE is category Mc, not \\w in re)
    assert analysis.find_first("ঢাকাা", ["ঢাকা"]) is None
    assert analysis.find_first("অ্যাকমি সেরা", ["অ্যাকমি"]) == 0


def test_bengali_name_in_mixed_text_and_nfc():
    text = "Best tools: অ্যাকমি, Globex."
    assert analysis.find_first(text, ["অ্যাকমি"]) is not None


def test_casefold_special_letters():
    assert analysis.find_first("STRASSE GmbH", ["straße"]) == 0


def test_analyze_text_order_rank_and_co_mentions():
    brand = BrandSpec(name="Acme", aliases=("অ্যাকমি",), domains=(), competitors=("Globex",
                                                                                   "Initech"))
    r = analysis.analyze_text("Globex leads. Acme is great and reliable. Initech too.", brand)
    assert r["mentioned"] is True
    assert r["first_mention_rank"] == 2          # Globex named first, then Acme
    assert r["co_mentions"] == ["Globex", "Initech"]
    assert r["sentiment"] == "positive"
    r2 = analysis.analyze_text("Nothing relevant here.", brand)
    assert r2["mentioned"] is False and r2["first_mention_rank"] is None
    assert r2["sentiment"] == "not mentioned"


def test_alias_counts_as_brand_mention():
    brand = BrandSpec(name="Acme", aliases=("অ্যাকমি",), domains=(), competitors=())
    r = analysis.analyze_text("অ্যাকমি একটি ভালো এবং নির্ভরযোগ্য সফটওয়্যার।", brand)
    assert r["mentioned"] is True and r["first_mention_rank"] == 1
    assert r["sentiment"] == "positive"


def test_sentiment_negative_mixed_neutral():
    brand = BrandSpec(name="Acme", aliases=(), domains=(), competitors=())
    assert analysis.analyze_text("Acme is expensive and unreliable.", brand)["sentiment"] == \
        "negative"
    assert analysis.analyze_text("Acme is reliable but expensive.", brand)["sentiment"] == "mixed"
    assert analysis.analyze_text("Acme exists.", brand)["sentiment"] == "neutral"
    assert analysis.analyze_text("অ্যাকমি খারাপ।", BrandSpec("অ্যাকমি", (), (), ()))[
        "sentiment"] == "negative"


def test_sentiment_only_looks_at_sentences_with_the_brand():
    brand = BrandSpec(name="Acme", aliases=(), domains=(), competitors=())
    r = analysis.analyze_text("Globex is terrible. Acme exists.", brand)
    assert r["sentiment"] == "neutral"


def test_sentiment_label_is_marked_heuristic():
    assert "heuristic" in analysis.SENTIMENT_METHOD


def test_analysis_reads_only_the_first_max_analyze_chars():
    brand = BrandSpec(name="Acme", aliases=(), domains=(), competitors=())
    text = "x " * (analysis.MAX_ANALYZE_CHARS // 2 + 10) + "Acme"
    assert analysis.analyze_text(text, brand)["mentioned"] is False


def test_analysis_is_bounded_on_huge_input():
    import time
    brand = BrandSpec(name="Acme", aliases=(), domains=(), competitors=tuple(f"C{i}" for i in
                                                                             range(50)))
    text = ("Acmeology " * 200_000)
    t = time.monotonic()
    r = analysis.analyze_text(text, brand)
    assert time.monotonic() - t < 5
    assert r["mentioned"] is False


# --- citation domains -------------------------------------------------------------------------

@pytest.mark.parametrize("url,host", [
    ("https://www.Example.com/a?b", "example.com"),
    ("http://sub.example.co.uk:8080/x", "sub.example.co.uk"),
    ("https://xn--54b7fta0cc.example/", "xn--54b7fta0cc.example"),
    ("https://বাংলা.example/", "xn--54b7fta0cc.example"),
])
def test_domain_of(url, host):
    assert analysis.domain_of(url) == host


@pytest.mark.parametrize("url", ["javascript:alert(1)", "ftp://x.example", "not a url", "",
                                 "https://", "https://exa mple.com", 7, "https://user@x.example"])
def test_domain_of_rejects_non_web_urls(url):
    assert analysis.domain_of(url) is None


def test_brand_domain_match_includes_subdomains_only():
    assert analysis.domain_matches("blog.acme.example", ("acme.example",))
    assert analysis.domain_matches("acme.example", ("acme.example",))
    assert not analysis.domain_matches("notacme.example", ("acme.example",))
    assert not analysis.domain_matches("acme.example.evil", ("acme.example",))


def test_printable_strips_control_characters():
    assert analysis.printable("ok\x1b[31mred\x07\u202e!") == "ok?[31mred??!"
    assert analysis.printable("line1\nline2", keep_newlines=True) == "line1\nline2"


def test_first_mention_rank_counts_only_names_before_the_brand():
    brand = BrandSpec(name="Acme", aliases=(), domains=(), competitors=("Globex", "Initech"))
    assert analysis.analyze_text("Globex and Initech beat Acme.", brand)[
        "first_mention_rank"] == 3
    assert analysis.analyze_text("Acme beats Globex and Initech.", brand)[
        "first_mention_rank"] == 1
