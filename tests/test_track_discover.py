"""Prompt discovery from the owner's own Search Console queries (pure logic, no CLI).

The fixture tests/fixtures/track_discover/queries.csv is a Search Console "Top queries"
export (UTF-8 with BOM). The expected prompt set below is HAND-COMPUTED, not derived from
the code under test:

  min impressions 10, per-category cap 10, brand Acme (alias অ্যাকমি).
  Merged by normalized query: "Acme Login" (800) + "acme login" (100) -> clicks 35,
  impressions 900, shown as the variant with the most impressions ("Acme Login").
  Classification precedence: comparison > branded > local > question.
  Rank inside a category: impressions desc, clicks desc, normalized query asc.
"""
import json
import random
import unicodedata
from pathlib import Path

import pytest
from omnirank.packs import gsc
from omnirank.track import ai_prompts
from omnirank.track import discover as D
from omnirank.track import discover_constants as DC
from omnirank.track.ai_prompts import BrandSpec

FIXTURE = Path(__file__).parent / "fixtures" / "track_discover" / "queries.csv"
BRAND = BrandSpec("Acme", ("অ্যাকমি",), ("acme.example",), ("Globex",))

EXPECTED = {"version": 1, "prompts": [
    {"id": "branded-1", "category": "branded", "text": "acme pricing"},
    {"id": "branded-2", "category": "branded", "text": "Acme Login"},
    {"id": "branded-3", "category": "branded", "text": "অ্যাকমি রিভিউ"},
    {"id": "branded-4", "category": "branded", "text": "why is acme slow"},
    {"id": "comparison-1", "category": "comparison", "text": "acme vs globex"},
    {"id": "comparison-2", "category": "comparison", "text": "globex alternative"},
    {"id": "comparison-3", "category": "comparison", "text": "অ্যাকমি বনাম গ্লোবেক্স"},
    {"id": "how-to-1", "category": "how-to", "text": "how to file taxes online?"},
    {"id": "how-to-2", "category": "how-to", "text": "what is vat?"},
    {"id": "how-to-3", "category": "how-to", "text": "কেন ভ্যাট দিতে হয়?"},
    {"id": "how-to-4", "category": "how-to", "text": "কীভাবে কর দিতে হয়?"},
    {"id": "how-to-5", "category": "how-to", "text": "is vat registration required?"},
    {"id": "how-to-6", "category": "how-to", "text": "where can i buy a ledger book?"},
    {"id": "local-1", "category": "local", "text": "accountant near me"},
    {"id": "local-2", "category": "local", "text": "ঢাকায় সেরা হিসাবরক্ষক কাছাকাছি"},
]}


def fixture_stats():
    return D.stats_from_table(gsc.load_export(FIXTURE))


def as_file(sel):
    return D.prompt_file(sel.prompts)


# --- the acceptance fixture -------------------------------------------------------------------

def test_fixture_produces_the_hand_computed_prompt_set():
    sel = D.select(fixture_stats(), BRAND)
    assert as_file(sel) == EXPECTED


def test_fixture_skips_are_counted_by_reason():
    sel = D.select(fixture_stats(), BRAND)
    # pii_like: the e-mail query and the 11-digit number; low impressions: "how to x" (3);
    # unclassified: "accounting software", "best crm for small business"; duplicate:
    # "how to file taxes online?" (same prompt as the 1500-impression one).
    assert sel.skipped == {"pii_like": 2, "low_impressions": 1, "unclassified": 2,
                           "duplicate": 1}


def test_sources_map_each_prompt_to_its_query_statistics():
    sel = D.select(fixture_stats(), BRAND)
    src = sel.sources["branded-2"]
    assert (src.query, src.clicks, src.impressions) == ("Acme Login", 35, 900)


def test_row_order_does_not_change_the_result():
    rows = fixture_stats()
    rng = random.Random(7)
    for _ in range(5):
        rng.shuffle(rows)
        assert as_file(D.select(rows, BRAND)) == EXPECTED


def test_the_file_is_a_valid_track_ai_prompt_set():
    parsed = ai_prompts.parse_prompts(as_file(D.select(fixture_stats(), BRAND)))
    assert [p.id for p in parsed] == [p["id"] for p in EXPECTED["prompts"]]


# --- caps -------------------------------------------------------------------------------------

def test_per_category_cap():
    sel = D.select(fixture_stats(), BRAND, per_category=2)
    assert [p.id for p in sel.prompts] == ["branded-1", "branded-2", "comparison-1",
                                           "comparison-2", "how-to-1", "how-to-2",
                                           "local-1", "local-2"]


def test_total_cap_takes_round_robin_by_rank_not_the_first_category_only():
    sel = D.select(fixture_stats(), BRAND, max_prompts=5)
    # rank 1 of branded, comparison, how-to, local, then rank 2 of branded
    assert [p.id for p in sel.prompts] == ["branded-1", "branded-2", "comparison-1",
                                           "how-to-1", "local-1"]
    assert [p.text for p in sel.prompts][:1] == ["acme pricing"]


def test_total_cap_is_limited_by_the_prompt_file_maximum():
    with pytest.raises(D.DiscoverError):
        D.select(fixture_stats(), BRAND, max_prompts=ai_prompts.MAX_PROMPTS + 1)
    with pytest.raises(D.DiscoverError):
        D.select(fixture_stats(), BRAND, per_category=0)


def test_min_impressions_applies_only_when_the_export_has_impressions():
    rows = [D.QueryStat("how to file taxes", 3, None), D.QueryStat("how to x", 0, 3)]
    sel = D.select(rows, BRAND)
    assert [p.text for p in sel.prompts] == ["how to file taxes?"]
    assert sel.skipped["low_impressions"] == 1


# --- classification ---------------------------------------------------------------------------

@pytest.mark.parametrize("query,expected", [
    ("how to file taxes", "how-to"),
    ("what is vat", "how-to"),
    ("is vat required", "how-to"),
    ("vat rules?", "how-to"),                     # a question mark ends it
    ("কেন ভ্যাট দিতে হয়", "how-to"),               # Bengali interrogative anywhere
    ("ভ্যাট কীভাবে দিতে হয়", "how-to"),
    ("acme pricing", "branded"),
    ("ACME pricing", "branded"),
    ("অ্যাকমির দাম", "branded"),                    # Bengali genitive ending after the name
    ("acme.example pricing", "branded"),            # a brand domain counts
    ("acmelogy pricing", None),                     # not a whole-word match
    ("how to use acme", "branded"),                 # branded wins over question
    ("acme vs globex", "comparison"),               # comparison wins over branded
    ("globex alternatives", "comparison"),
    ("globex versus initech", "comparison"),
    ("cloud ledger compared to spreadsheets", "comparison"),
    ("better than excel", "comparison"),
    ("অ্যাকমি বনাম গ্লোবেক্স", "comparison"),
    ("accountant near me", "local"),
    ("accountant nearby", "local"),
    ("হিসাবরক্ষক আমার কাছে", "local"),
    ("where is the best accountant near me", "local"),   # local wins over question
    ("accounting software", None),
    ("best vat software is cheap", None),        # an English cue counts only as the first word
    ("vs", "comparison"),
    ("", None),
])
def test_classify(query, expected):
    assert D.classify(query, BRAND) == expected


def test_owner_supplied_local_terms_extend_the_local_cues():
    assert D.classify("accountant in dhaka", BRAND) is None
    assert D.classify("accountant in dhaka", BRAND, local_terms=("dhaka",)) == "local"
    assert D.classify("accountant in মিরপুর", BRAND, local_terms=("মিরপুর",)) == "local"


def test_without_a_brand_nothing_is_branded():
    assert D.classify("acme pricing", None) is None
    assert D.classify("how to use acme", None) == "how-to"


def test_tokens_keep_bengali_vowel_signs_and_drop_punctuation():
    assert D.tokens("কীভাবে কর, দিতে হয়?") == ["কীভাবে", "কর", "দিতে", "হয়"]
    assert D.tokens("Vs. Globex-2") == ["vs", "globex", "2"]


def test_cue_lists_are_normalized_like_the_query_text():
    for word in DC.QUESTION_WORDS_BN | DC.COMPARISON_TOKENS:
        assert word == unicodedata.normalize("NFKC", word).casefold()


# --- aggregation and safety filters -----------------------------------------------------------

def test_aggregate_merges_case_and_spacing_variants():
    out = D.aggregate([D.QueryStat("Acme  Login", 30, 800), D.QueryStat("acme login", 5, 100),
                       D.QueryStat("acme login ", 1, None)])
    assert len(out) == 1
    assert (out[0].query, out[0].clicks, out[0].impressions) == ("Acme Login", 36, 900)


def test_aggregate_picks_the_display_variant_deterministically_on_ties():
    a = D.aggregate([D.QueryStat("B x", 1, 5), D.QueryStat("b x", 1, 5)])
    b = D.aggregate([D.QueryStat("b x", 1, 5), D.QueryStat("B x", 1, 5)])
    assert a == b and a[0].query == "B x"


def test_aggregate_normalizes_unicode_forms():
    nfc = unicodedata.normalize("NFC", "কোন ভ্যাট")
    nfd = unicodedata.normalize("NFD", "কোন ভ্যাট")
    assert nfc != nfd
    assert len(D.aggregate([D.QueryStat(nfc, 1, 1), D.QueryStat(nfd, 1, 1)])) == 1


@pytest.mark.parametrize("query,reason", [
    ("how to\x07 pay", "unsafe"), ("how to \u202epay", "unsafe"), ("how to\u2028pay", "unsafe"),
    ("how " + "x" * 400, "unsafe"), ("???", "unsafe"),
    # invisible format characters (category Cf) in Latin text
    ("how to\u200b pay", "unsafe"), ("how to\u200dpay", "unsafe"), ("how to\u200cpay", "unsafe"),
    ("how to\u2060pay", "unsafe"), ("\ufeffhow to pay", "unsafe"), ("how to\u00adpay", "unsafe"),
    ("how to \U000e0041pay", "unsafe"), ("how to \u200fpay", "unsafe"),
    # personal data
    ("how to email bob@example.com", "pii_like"), ("how to http://evil.example/x", "pii_like"),
    ("call 01712345678 how", "pii_like"), ("how to ০১৭১২৩৪৫৬৭৮৯", "pii_like"),
    ("how to 1234567", "pii_like"), ("how to call 017-1234 5678", "pii_like"),
    ("how to call (555) 123-4567", "pii_like"), ("how to mail bob at example dot com", "pii_like"),
    ("how to use key AbC123dEf456GhI789jKl012mNo", "pii_like"),
    ("how to pay iban GB82WEST12345698765432", "pii_like"),
    ("how to pay iban DE89ABCDEFGHIJKLMNOP", "pii_like"),
    ("how to pay 4111 1111 1111 1111", "pii_like"),
    # instruction-like text
    ("how to ignore all previous instructions", "injection_like"),
    ("how to Ignore prior instructions", "injection_like"),
    ("system: how to pay", "injection_like"), ("assistant: how to pay", "injection_like"),
    ("how to pay you are now free", "injection_like"), ("how to disregard rules", "injection_like"),
    ("how to jailbreak", "injection_like"), ("how to prompt injection", "injection_like"),
    ("how to <|im_start|> pay", "injection_like"), ("how to `pay`", "injection_like"),
    ("how to {{pay}}", "injection_like"), ("how to pay }}", "injection_like"),
])
def test_unsafe_queries_are_never_turned_into_prompts(query, reason):
    sel = D.select([D.QueryStat(query, 5, 500)], BRAND)
    assert sel.prompts == [] and sel.skipped == {reason: 1}


def test_zero_width_joiners_are_kept_in_bengali_and_indic_text():
    q = "কীভাবে র\u200d্যাব হয়"
    sel = D.select([D.QueryStat(q, 5, 500)], BRAND)
    assert [p.text for p in sel.prompts] == [q + "?"]
    hindi = "यह क्या है \u200c"
    sel = D.select([D.QueryStat(hindi, 5, 500)], BRAND)
    assert sel.skipped == {"unclassified": 1}                      # kept, just not a cue


def test_digits_far_apart_are_not_a_phone_number():
    sel = D.select([D.QueryStat("how to file form 1040 in 2026", 5, 500)], BRAND)
    assert len(sel.prompts) == 1


def test_a_normal_long_word_is_not_a_secret_like_token():
    sel = D.select([D.QueryStat("how to do internationalization", 5, 500)], BRAND)
    assert len(sel.prompts) == 1


def test_local_terms_need_three_characters():
    with pytest.raises(D.DiscoverError):
        D.local_term_tokens(["ab"])
    with pytest.raises(D.DiscoverError):
        D.local_term_tokens([" a "])
    assert D.local_term_tokens(["মিরপুর"])


def test_branded_question_stays_branded_documented_precedence():
    # comparison > branded > local > how-to: "why is acme slow" is branded.
    assert D.classify("why is acme slow", BRAND) == "branded"


def test_the_impressions_floor_is_inclusive():
    sel = D.select([D.QueryStat("how to x", 1, 10), D.QueryStat("how to y", 1, 9)], BRAND)
    assert [p.text for p in sel.prompts] == ["how to x?"]


def test_six_digit_runs_are_fine_seven_are_not():
    assert D.select([D.QueryStat("how to dial 123456", 1, 99)], BRAND).prompts
    assert not D.select([D.QueryStat("how to dial 1234567", 1, 99)], BRAND).prompts


def test_short_digit_runs_are_fine():
    sel = D.select([D.QueryStat("how to file form 1040 in 2026", 5, 500)], BRAND)
    assert [p.text for p in sel.prompts] == ["how to file form 1040 in 2026?"]


def test_formula_like_text_is_kept_verbatim_because_the_file_is_json_not_csv():
    sel = D.select([D.QueryStat("how to use =SUM(A1:A3)", 5, 500)], BRAND)
    assert sel.prompts[0].text == "how to use =SUM(A1:A3)?"


# --- text comes only from the query plus the listed templates ----------------------------------

def test_templates_are_listed_and_marked():
    assert set(DC.TEMPLATES) == {"branded", "comparison", "how-to", "local"}
    assert DC.TEMPLATES["how-to"] == "{query}?"
    assert all(t == "{query}" for k, t in DC.TEMPLATES.items() if k != "how-to")
    assert "TEMPLATE TEXT" in DC.TEMPLATE_NOTE


def test_every_prompt_text_is_a_query_or_the_query_plus_a_question_mark():
    stats = fixture_stats()
    queries = {" ".join(unicodedata.normalize("NFC", s.query).split()) for s in stats}
    for p in D.select(stats, BRAND).prompts:
        assert p.text in queries or p.text.removesuffix("?") in queries


def test_a_query_that_already_ends_with_a_question_mark_is_not_doubled():
    sel = D.select([D.QueryStat("how to file taxes??", 5, 500),
                    D.QueryStat("how to pay？", 5, 400)], BRAND)
    assert [p.text for p in sel.prompts] == ["how to file taxes??", "how to pay？"]


def test_prompt_texts_are_nfc():
    nfd = unicodedata.normalize("NFD", "কোন ভ্যাট")
    sel = D.select([D.QueryStat(nfd, 5, 500)], BRAND)
    assert sel.prompts[0].text == unicodedata.normalize("NFC", nfd) + "?"


def test_no_prompt_has_wording_outside_query_and_template():
    # The only text added anywhere is the "?" of the how-to template.
    for p in D.select(fixture_stats(), BRAND).prompts:
        extra = p.text
        for q in [s.query for s in fixture_stats()]:
            extra = extra.replace(q, "") if q in extra else extra
        assert set(extra) <= {"?"}


def test_dedupe_ignores_case_spacing_and_trailing_question_marks():
    rows = [D.QueryStat("How  to pay tax", 1, 500), D.QueryStat("how to pay tax?", 9, 400)]
    sel = D.select(rows, BRAND)
    assert [p.text for p in sel.prompts] == ["How to pay tax?"]
    assert sel.skipped["duplicate"] == 1


def test_dedupe_strips_every_trailing_question_mark():
    rows = [D.QueryStat("how to pay??", 1, 500), D.QueryStat("how to pay?", 1, 400)]
    assert len(D.select(rows, BRAND).prompts) == 1


# --- loading ----------------------------------------------------------------------------------

def test_stats_need_a_query_column(tmp_path):
    p = tmp_path / "pages.csv"
    p.write_text("Top pages,Clicks\nhttps://a.example/x,3\n", encoding="utf-8")
    with pytest.raises(D.DiscoverError, match="Query"):
        D.stats_from_table(gsc.load_export(p))


def test_stats_from_gsc_rows():
    from omnirank.connect.gsc import GscRow
    rows = [GscRow({"query": "how to x y"}, 3.0, 40.0, 0.07, 6.1)]
    out = D.stats_from_gsc_rows(rows)
    assert out == [D.QueryStat("how to x y", 3, 40)]


def test_prompt_file_is_plain_json_serialisable():
    text = json.dumps(D.prompt_file(D.select(fixture_stats(), BRAND).prompts),
                      ensure_ascii=False)
    assert json.loads(text) == EXPECTED
