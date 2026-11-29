"""omnirank.brief.text: visible text, tokens, n-grams (stdlib only, Unicode/Bengali safe)."""
from pathlib import Path

from omnirank.brief import text as T

FIX = Path(__file__).parent / "fixtures" / "brief"


def test_visible_text_drops_script_style_nav_footer_and_head():
    doc = T.parse_html((FIX / "a1.html").read_text())
    joined = " | ".join(doc.segments)
    assert "var" not in joined and "Copyright" not in joined and "Shop" not in joined
    assert "Cold brew basics" not in joined                  # <title> is not body text
    assert doc.segments == ["Cold Brew Coffee Basics",
                            "Cold brew coffee tastes smooth and sweet",
                            "Use coarse grounds and cold water", "Steep time",
                            "Steep the grounds for 12 hours in the fridge"]
    assert doc.word_count == 28
    assert doc.subheadings == ["Steep time"]


def test_tokens_keep_bengali_vowel_signs_and_split_on_danda():
    doc = T.parse_html((FIX / "b1.html").read_text())
    assert doc.segments == ["চা বানানোর সহজ নিয়ম", "ভালো চা বানাতে গরম পানি লাগে"]
    assert T.tokens("ভালো চা বানাতে") == ["ভালো", "চা", "বানাতে"]
    assert doc.word_count == 10


def test_nfc_normalisation_makes_precomposed_and_decomposed_ya_equal():
    assert T.tokens("হয়") == T.tokens("হয়")       # য় (U+09DF) vs য + nukta
    assert T.is_stopword(T.tokens("হয়")[0])


def test_ngrams_need_content_words_at_both_ends_and_skip_numbers():
    counts = T.term_counts(["Steep the grounds for 12 hours in the fridge"])
    assert counts["steep the grounds"] == 1
    assert counts["grounds"] == 1 and counts["fridge"] == 1
    assert "12" not in counts and "12 hours" not in counts and "the fridge" not in counts
    assert "grounds for 12" not in counts


def test_term_counts_hand_checked_for_page_a1():
    doc = T.parse_html((FIX / "a1.html").read_text())
    c = T.term_counts(doc.segments)
    assert (c["cold"], c["brew"], c["coffee"], c["grounds"], c["steep"]) == (3, 2, 2, 2, 2)
    assert (c["cold brew"], c["brew coffee"], c["cold water"], c["steep time"]) == (2, 2, 1, 1)
    assert c["cold brew coffee"] == 2 and c["smooth and sweet"] == 1
    assert "the" not in c and "and" not in c


def test_question_heading_detection():
    assert T.is_question("Which is stronger?")
    assert T.is_question("how to steep")
    assert T.is_question("কীভাবে চা বানাবেন")
    assert not T.is_question("Steep time")


def test_control_characters_never_reach_tokens_or_segments():
    doc = T.parse_html("<p>bad\x1b[31m text\u202e here</p>")
    assert all("\x1b" not in s and "\u202e" not in s for s in doc.segments)


def test_huge_html_is_capped_not_parsed_whole():
    big = "<p>" + ("word " * 400_000) + "</p>"
    doc = T.parse_html(big)
    assert doc.truncated
    assert doc.word_count <= T.MAX_TOKENS_PER_PAGE


def test_sentences_used_by_the_verbatim_guard():
    doc = T.parse_html((FIX / "a3.html").read_text())
    assert "iced coffee is brewed hot and then chilled" in T.long_sentences(doc.segments)
    assert "which is stronger" not in T.long_sentences(doc.segments)   # < 4 words
