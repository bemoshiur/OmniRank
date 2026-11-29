"""Brief analysis on three fixtures. Every expected number below was counted BY HAND from
tests/fixtures/brief/*.html (the derivation is in the brief task report), not computed by
the code under test."""
import json
from pathlib import Path

import pytest
from omnirank.brief import analyze, render, serp
from omnirank.brief import text as T

FIX = Path(__file__).parent / "fixtures" / "brief"


def page(name, url):
    return analyze.Page(url=url, doc=T.parse_html((FIX / name).read_text()))


def fixture_a():
    s = serp.load_serp_file(FIX / "serp-serper.json")
    pages = [page("a1.html", "https://a.example/cold-brew"),
             page("a2.html", "https://b.example/guide"),
             page("a3.html", "https://c.example/how")]
    return s, pages, analyze.build_brief(s, pages)


def fixture_b():
    s = serp.load_serp_file(FIX / "serp-dataforseo.json")
    pages = [page("b1.html", "https://b1.example/cha"),
             page("b2.html", "https://b2.example/dudh-cha")]
    return s, pages, analyze.build_brief(s, pages)


def fixture_c():
    s = serp.load_serp_file(FIX / "serp-generic.json")
    pages = [page("c1.html", "https://d.example/shoes"),
             page("c2.html", "https://e.example/best")]
    owner = T.parse_html((FIX / "owner.html").read_text())
    sitemap = analyze.load_sitemap(FIX / "sitemap.xml")
    return s, pages, analyze.build_brief(s, pages, owner=owner, sitemap_urls=sitemap)


def terms(brief):
    return [(t["term"], t["pages"], t["total"], t["median"]) for t in brief["terms"]]


def test_fixture_a_terms_hand_counted():
    _, _, b = fixture_a()
    assert b["pages_analysed"] == 3
    assert terms(b) == [
        ("cold", 3, 9, 3), ("brew", 3, 7, 2), ("cold brew", 3, 7, 2), ("coffee", 3, 5, 2),
        ("water", 3, 3, 1), ("steep", 2, 4, 2), ("grounds", 2, 3, 1), ("coarse", 2, 2, 1),
        ("coarse grounds", 2, 2, 1), ("cold water", 2, 2, 1), ("hours", 2, 2, 1),
        ("steep time", 2, 2, 1), ("time", 2, 2, 1)]
    assert b["length"]["word_counts"] == [28, 25, 28]
    assert b["length"]["q1"] == 26.5 and b["length"]["median"] == 28 and b["length"]["q3"] == 28
    assert b["subtopics"] == [{"topic": "steep time", "pages": 2}]
    assert b["question_headings_on_competitor_pages"] == 1
    assert b["questions"] == ["Is cold brew stronger than iced coffee?",
                              "How long should cold brew steep?"]


def test_fixture_b_bengali_terms_hand_counted():
    _, _, b = fixture_b()
    assert terms(b) == [("চা", 2, 4, 2), ("গরম", 2, 2, 1), ("গরম পানি", 2, 2, 1),
                        ("চা বানাতে", 2, 2, 1), ("পানি", 2, 2, 1), ("বানাতে", 2, 2, 1)]
    assert b["length"]["word_counts"] == [10, 10]
    assert (b["length"]["q1"], b["length"]["median"], b["length"]["q3"]) == (10, 10, 10)
    assert b["questions"] == ["চা কিভাবে বানাতে হয়?"]


def test_fixture_c_owner_gaps_score_and_link_targets_hand_counted():
    _, _, b = fixture_c()
    assert terms(b) == [("fit", 2, 4, 2), ("running", 2, 4, 2), ("running shoes", 2, 4, 2),
                        ("shoes", 2, 4, 2), ("size", 2, 3, 1.5), ("cushioning", 2, 2, 1),
                        ("fit and size", 2, 2, 1)]
    assert b["length"]["word_counts"] == [17, 18]
    assert (b["length"]["q1"], b["length"]["median"], b["length"]["q3"]) == (17.25, 17.5, 17.75)
    own = b["your_page"]
    assert own["word_count"] == 8
    assert {t["term"]: t["your_count"] for t in b["terms"]} == {
        "fit": 0, "running": 1, "running shoes": 1, "shoes": 2, "size": 0, "cushioning": 1,
        "fit and size": 0}
    assert own["missing_terms"] == ["fit", "size", "fit and size"]
    assert own["term_coverage"] == {"present": 4, "of": 7, "percent": 57,
                                    "label": "[experimental]"}
    assert own["length_band"] == "below"
    assert b["subtopics"] == [{"topic": "fit size", "pages": 2}]
    assert b["link_targets"] == [
        {"url": "https://own.example/running-shoes", "matches": ["running", "shoes"]},
        {"url": "https://own.example/blog/trail-running-tips", "matches": ["running"]},
        {"url": "https://own.example/shoes/sizing-guide", "matches": ["shoes"]}]


def test_one_page_or_zero_pages_is_honest():
    s = serp.load_serp_file(FIX / "serp-generic.json")
    b = analyze.build_brief(s, [])
    assert b["terms"] == [] and b["length"] is None
    one = analyze.build_brief(s, [page("c1.html", "https://d.example/shoes")])
    assert one["terms"] == []          # a single page cannot show what pages have in common
    assert one["length"]["median"] == 17


@pytest.mark.parametrize("make", [fixture_a, fixture_b, fixture_c])
def test_no_competitor_sentence_appears_verbatim_in_the_brief(make):
    _, pages, b = make()
    outputs = [T.normalize_for_compare(render.markdown(b)),
               T.normalize_for_compare(json.dumps(b, ensure_ascii=False))]
    sentences = set()
    for p in pages:
        sentences |= T.long_sentences(p.doc.segments)
    assert sentences, "the guard must have something to check"
    for sentence in sentences:
        for out in outputs:
            assert sentence not in out, f"competitor sentence copied into the brief: {sentence}"


@pytest.mark.parametrize("make", [fixture_a, fixture_b, fixture_c])
def test_every_score_and_heuristic_is_labelled_experimental(make):
    _, _, b = make()
    md = render.markdown(b)
    assert "[experimental]" in md
    assert "heuristic" in md.lower()
    assert "not a ranking" in md.lower() or "no ranking" in md.lower()
    for word in ("guarantee", "will rank", "rank higher"):
        assert word not in md.lower()


def test_markdown_escapes_untrusted_text():
    s = serp.SerpData(query="x | y\n# injected", provider="file", results=[],
                      questions=["a | b\nc"])
    md = render.markdown(analyze.build_brief(s, []))
    assert "\n# injected" not in md and "\nc" not in md


def test_markdown_escapes_table_and_html_metacharacters():
    s = serp.SerpData(query="x | y <b>", provider="file", results=[],
                      questions=["a | b <script>?"])
    md = render.markdown(analyze.build_brief(s, []))
    assert "# Content brief: x \\| y &lt;b&gt;" in md
    assert "- a \\| b &lt;script&gt;?" in md and "<script>" not in md


def test_serp_titles_and_snippets_never_reach_the_brief(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"searchParameters": {"q": "q"}, "organic": [
        {"link": "https://a.example/", "title": "TitleMarkerZZ words here",
         "snippet": "SnippetMarkerZZ more words"}]}))
    b = analyze.build_brief(serp.load_serp_file(p), [])
    out = render.markdown(b) + render.to_json(b)
    assert "MarkerZZ" not in out


def test_long_shared_headings_are_not_reproduced():
    head = "How to choose the right grinder"
    pages = [analyze.Page(f"https://{h}.example/", T.parse_html(
        f"<h2>{head}</h2><p>Grinder text {h} here.</p>")) for h in ("p", "q")]
    b = analyze.build_brief(serp.SerpData("grinder", "file"), pages)
    assert b["subtopics"] == [{"topic": "choose grinder right", "pages": 2}]
    out = T.normalize_for_compare(render.markdown(b) + render.to_json(b))
    assert T.normalize_for_compare(head) not in out
