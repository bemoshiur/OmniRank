"""AEO on-page proposer: one section per spec rule, then the cross-cutting guarantees."""
from __future__ import annotations

from pathlib import Path

import pytest
from omnirank.aeo import analyse
from omnirank.aeo.extract import parse_page, sentences, visible_text
from omnirank.aeo.rules import _NO_CAUSE

from tests._aeo_support import added_text, apply_diff, invented_words

FIX = Path(__file__).parent / "fixtures" / "aeo"


def load(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


def run(html: str, **kw):
    return analyse(html, source_path="index.html", **kw)


def by_id(res, id_: str):
    return [f for f in res.findings if f.id == id_]


def para_after(html: str, heading_text: str) -> str:
    """Visible text of the first <p> after the heading with this text."""
    page = parse_page(html)
    for sec in page.sections:
        if visible_text(sec.heading) == heading_text:
            return visible_text(sec.lead_paragraphs()[0])
    raise AssertionError(heading_text)


# --- rule 1: BLUF ---------------------------------------------------------------------


def test_a_buried_definition_is_advice_and_a_todo_never_a_reorder():
    src = load("define_en.html")
    res = run(src)
    found = by_id(res, "aeo.bluf.buried")
    assert len(found) == 1 and found[0].rule == 1 and found[0].evidence == "[experimental]"
    assert found[0].after is None and "OMNIRANK-TODO: [aeo.bluf]" in found[0].todo
    after = apply_diff(src, res.diff)
    assert "<p>Welcome to our guide for business owners.</p>\n<p>Local SEO is the practice" in after
    assert para_after(after, "What is Local SEO?").startswith("Welcome")     # nothing moved


def test_bluf_finding_points_at_the_h1_paragraph_line():
    src = load("define_en.html")
    found = by_id(run(src), "aeo.bluf.buried")[0]
    assert src.splitlines()[found.line - 1].startswith("<p>Welcome")
    assert found.before.startswith("Welcome to our guide")


def test_bluf_edits_never_change_the_order_of_the_pages_words():
    from omnirank.aeo.extract import clean
    src = load("define_en.html")
    after = apply_diff(src, run(src).diff)

    def body_text(html: str) -> str:
        return clean(" ".join(visible_text(b) for s in parse_page(html).sections
                              for b in [s.heading, *s.blocks]))
    assert body_text(after) == body_text(src)


def test_bluf_trims_a_long_first_paragraph_to_whole_sentences():
    src = load("define_en.html")
    res = run(src)
    long_fix = [f for f in by_id(res, "aeo.bluf.length") if "Why does" in f.heading]
    assert len(long_fix) == 1
    after = apply_diff(src, res.diff)
    lead = para_after(after, "Why does Local SEO matter?")
    assert 40 <= len(lead.split()) <= 60
    # every original sentence is still on the page exactly once, in order
    before_s = sentences(para_after(src, "Why does Local SEO matter?"))
    page = parse_page(after)
    sec = next(s for s in page.sections if visible_text(s.heading) == "Why does Local SEO matter?")
    after_s = [x for p in sec.lead_paragraphs() for x in sentences(visible_text(p))]
    assert after_s == before_s


def test_bluf_never_moves_a_sentence_that_does_not_define_the_entity():
    src = load("define_en.html").replace(
        "Local SEO is the practice of helping", "It is the practice of helping")
    res = run(src)
    assert not by_id(res, "aeo.bluf.buried")        # "It is ..." is not a definition of the entity
    after = apply_diff(src, res.diff)
    assert para_after(after, "What is Local SEO?").startswith("Welcome to our guide")


def test_bluf_missing_answer_becomes_a_todo_block_not_filler():
    src = ("<html lang='en'><body><main><h1>Pricing</h1>\n<p>Our plans are simple.</p>\n"
           "<h2>Details</h2>\n<p>Ask us.</p></main></body></html>")
    res = run(src)
    found = by_id(res, "aeo.bluf.length")
    assert found and found[0].todo and found[0].todo.startswith("<!-- OMNIRANK-TODO:")
    after = apply_diff(src, res.diff)
    assert "<!-- OMNIRANK-TODO: [aeo.bluf]" in after
    assert invented_words(src, added_text(res.diff)) == []
    assert added_text(res.diff).strip() == ""          # only a comment was added


def test_bluf_todo_is_acknowledged_on_the_next_run():
    src = ("<html lang='en'><body><main><h1>Pricing</h1>\n<p>Our plans are simple.</p>\n"
           "</main></body></html>")
    after = apply_diff(src, run(src).diff)
    assert by_id(run(after), "aeo.bluf.length") == []
    assert run(after).diff == ""


def test_bluf_band_for_cjk_pages_counts_characters_not_words():
    para = "これは短い答えです。" * 14                      # ~126 characters, one "word"
    src = f"<html lang='ja'><body><main><h1>Title</h1>\n<p>{para}</p></main></body></html>"
    assert by_id(run(src), "aeo.bluf.length") == []


def test_hidden_text_is_not_the_answer():
    long_hidden = " ".join(["word"] * 45) + "."
    src = ("<html lang='en'><body><main><h1>Topic</h1>\n"
           f"<p class='sr-only'>{long_hidden}</p>\n<p>Short intro.</p></main></body></html>")
    res = run(src)
    assert by_id(res, "aeo.bluf.length")           # the hidden 45 words do not count


# --- rule 6: definition sentences ------------------------------------------------------


def test_definition_missing_on_a_define_page_is_a_todo():
    src = ("<html lang='en'><body><main><h1>What is Widget Tuning?</h1>\n"
           "<p>" + " ".join(["Tuning widgets takes patience and a steady hand."] * 5) +
           "</p></main></body></html>")
    res = run(src)
    assert res.intent == "define" and res.entity == "Widget Tuning"
    found = by_id(res, "aeo.definition.missing")
    assert found and found[0].rule == 6 and "OMNIRANK-TODO" in found[0].todo
    assert added_text(res.diff).strip() == ""       # a comment only, no invented sentence
    assert "Widget Tuning is" not in added_text(res.diff)


def test_definition_rule_does_not_fire_on_non_define_pages():
    src = ("<html lang='en'><body><main><h1>Our Pricing Plans</h1>\n"
           "<p>" + " ".join(["Plans are billed monthly and can be changed at any time."] * 4) +
           "</p></main></body></html>")
    assert by_id(run(src), "aeo.definition.missing") == []


# --- rule 2: question-shaped headings ---------------------------------------------------

QUESTION_PAGE = """<html lang="en"><body><main>
<h1>Local SEO Guide</h1>
<p>{lead}</p>
<h2>Cost</h2>
<p>How much does local SEO cost? {lead}</p>
<h2>Tools</h2>
<p>Which tools help with local SEO? {lead}</p>
<h2>Reviews</h2>
<p>Why do reviews matter? {lead}</p>
<h2>Citations</h2>
<p>What is a citation? {lead}</p>
</main></body></html>"""
LEAD = ("Prices depend on the number of locations and the competition in each city and "
        "the work is billed monthly. Larger accounts pay more because they need more "
        "pages and more reviews to be managed each week by the team.")


def test_heading_becomes_the_question_the_section_already_asks():
    src = QUESTION_PAGE.format(lead=LEAD)
    res = run(src)
    after = apply_diff(src, res.diff)
    assert "<h2>How much does local SEO cost?</h2>" in after
    assert "<p>How much does local SEO cost?" not in after
    assert invented_words(src, added_text(res.diff)) == []
    first = by_id(res, "aeo.question-heading.convert")[0]
    assert first.before == "Cost" and first.after == "How much does local SEO cost?"


def test_never_every_heading_becomes_a_question():
    src = QUESTION_PAGE.format(lead=LEAD)
    res = run(src)
    converted = by_id(res, "aeo.question-heading.convert")
    assert [f.before for f in converted] == ["Cost", "Tools"]      # 4 headings -> at most 2
    after = apply_diff(src, res.diff)
    assert "<h2>Reviews</h2>" in after and "<h2>Citations</h2>" in after


def test_a_page_whose_headings_are_all_questions_is_told_to_keep_some_statements():
    src = ("<html lang='en'><body><main><h1>Guide</h1><p>Intro.</p>"
           "<h2>What is it?</h2><p>x.</p><h2>Why use it?</h2><p>y.</p>"
           "<h2>How does it work?</h2><p>z.</p></main></body></html>")
    found = by_id(run(src), "aeo.question-heading.all")
    assert found and not found[0].has_edit


def test_a_heading_is_not_converted_when_the_section_asks_nothing():
    src = ("<html lang='en'><body><main><h1>Guide</h1><p>Intro.</p>"
           "<h2>Pricing</h2><p>Plans start monthly.</p></main></body></html>")
    assert by_id(run(src), "aeo.question-heading.convert") == []


# --- guarantees ---------------------------------------------------------------------------


def test_no_new_facts_in_fixture_diff():
    src = load("define_en.html")
    res = run(src)
    assert res.diff
    assert invented_words(src, added_text(res.diff)) == []


def test_the_no_new_facts_checker_catches_an_invented_word():
    src = load("define_en.html")
    fake = "Local SEO is the practice of helping a business grow revenue 40% faster."
    assert invented_words(src, fake) == ["40%", "faster", "grow", "revenue"]


@pytest.mark.parametrize("name", ["define_en.html"])
def test_diff_applies_and_rerun_converges(name):
    src = load(name)
    for _ in range(4):
        res = run(src)
        if not res.diff:
            break
        src = apply_diff(src, res.diff)
    assert run(src).diff == ""


# --- rule 3: passage self-sufficiency -------------------------------------------------------

PASSAGE = ("<html lang='en'><body><main><h1>{h1}</h1>\n"
           "<p>" + " ".join([("Local SEO is the practice of helping a business appear in "
                              "nearby searches and it is done on every page.")] * 3) + "</p>\n"
           "<h2>Scope</h2>\n<p>{para}</p>\n</main></body></html>")


def test_a_pronoun_opening_is_flagged_with_a_todo_and_never_rewritten():
    para = "It covers reviews, citations and the profile of each nearby location."
    src = PASSAGE.format(h1="What is Local SEO?", para=para)
    res = run(src)
    found = by_id(res, "aeo.passage.pronoun")
    assert len(found) == 1 and found[0].rule == 3 and found[0].after is None
    assert "OMNIRANK-TODO: [aeo.passage]" in found[0].todo
    after = apply_diff(src, res.diff)
    assert f"<p>{para}</p>" in after                        # the sentence is untouched
    assert added_text(res.diff).strip() == ""               # only a comment was added


@pytest.mark.parametrize("para", [
    "This approach covers reviews, citations and each nearby location.",
    "This is the most important step in the whole process of tuning a page today.",
])
def test_pronoun_openings_never_get_a_name_substituted(para):
    src = PASSAGE.format(h1="What is Local SEO?", para=para)
    res = run(src)
    assert by_id(res, "aeo.passage.pronoun")
    assert f"<p>{para}</p>" in apply_diff(src, res.diff)


def test_regression_pod_page_is_not_told_a_pod_is_kubernetes():
    src = ("<html lang='en'><body><main><h1>What is Kubernetes?</h1>\n<p>" + " ".join(
        ["Kubernetes is a system that runs containers across many machines."] * 4) + "</p>\n"
        "<h2>What is a Pod?</h2>\n<p>It is the smallest deployable unit that the system creates "
        "and manages for you every single day.</p></main></body></html>")
    res = run(src)
    assert "Kubernetes is the smallest" not in apply_diff(src, res.diff)
    assert "<p>It is the smallest deployable unit" in apply_diff(src, res.diff)


def test_regression_organization_name_in_jsonld_is_never_used_as_the_entity():
    src = ('<html lang="en"><head><title>Why roasting matters</title>'
           '<script type="application/ld+json">{"@context":"https://schema.org","@type":"Organization",'
           '"name":"Bean Roasters Ltd"}</script></head><body><main><h1>Why roasting matters</h1>\n<p>'
           + " ".join(["Roasting changes flavour and aroma in every batch."] * 5) + "</p>\n<h2>Steps</h2>\n"
           "<p>This is the most important step in the process of roasting coffee at home today.</p>"
           "</main></body></html>")
    res = run(src)
    assert res.entity is None
    assert "Bean Roasters" not in added_text(res.diff)
    assert by_id(res, "aeo.entity.title") == []


def test_a_jsonld_product_name_is_an_entity_only_when_the_h1_shows_it():
    ld = ('<script type="application/ld+json">{"@type":"Product","name":"Acme Widget"}</script>')
    shown = f"<html lang='en'><head>{ld}</head><body><main><h1>Acme Widget</h1><p>x.</p></main></body></html>"
    hidden = f"<html lang='en'><head>{ld}</head><body><main><h1>Our best seller</h1><p>x.</p></main></body></html>"
    assert run(shown).entity == "Acme Widget" and run(hidden).entity is None


def test_a_paragraph_that_names_its_subject_is_left_alone():
    src = PASSAGE.format(h1="What is Local SEO?",
                         para="Local SEO covers reviews, citations and the profile of each nearby location.")
    assert by_id(run(src), "aeo.passage.pronoun") == []


# --- rule 4: facts with units, dates and sources -------------------------------------------------

FACTS = ("<html lang='en'><body><main><h1>Topic Guide</h1>\n<p>{lead}</p>\n"
         "<h2>Numbers</h2>\n{body}\n</main></body></html>")
LEAD40 = " ".join(["Plain words only here."] * 10)


def test_a_percentage_without_a_source_gets_a_todo_and_no_new_text():
    src = FACTS.format(lead=LEAD40, body="<p>Sales grew by 40% after the change.</p>")
    res = run(src)
    found = by_id(res, "aeo.facts.unsourced")
    assert len(found) == 1 and found[0].rule == 4 and found[0].evidence == "[guideline]"
    assert found[0].before == "Sales grew by 40% after the change."
    assert "OMNIRANK-TODO: [aeo.facts]" in found[0].todo
    assert not any(ch.isdigit() for ch in found[0].todo.replace("40%", ""))   # adds no statistic
    after = apply_diff(src, res.diff)
    assert after.index("40% after the change.</p>") < after.index("OMNIRANK-TODO")
    assert added_text(res.diff).strip() == ""


@pytest.mark.parametrize("paragraph", [
    '<p>Sales grew by 40% after the change, <a href="https://example.org/study">per the study</a>.</p>',
    "<p>According to the annual survey, sales grew by 40% after the change.</p>",
    "<p>Sales grew by 40% after the change (Acme Report 2025).</p>",
    '<p style="display:none">Sales grew by 40% after the change.</p>',
    "<p>Sales grew after the change.</p>",
])
def test_sourced_hidden_or_numberless_claims_are_not_flagged(paragraph):
    src = FACTS.format(lead=LEAD40, body=paragraph)
    assert by_id(run(src), "aeo.facts.unsourced") == []


def test_money_and_big_number_claims_are_flagged_too():
    src = FACTS.format(lead=LEAD40,
                       body="<p>The plan costs $49 a month.</p>\n<p>It has 3 million users.</p>")
    assert len(by_id(run(src), "aeo.facts.unsourced")) == 2


def test_a_facts_todo_is_not_repeated_after_it_is_added():
    src = FACTS.format(lead=LEAD40, body="<p>Sales grew by 40% after the change.</p>")
    after = apply_diff(src, run(src).diff)
    assert by_id(run(after), "aeo.facts.unsourced") == []


# --- rule 5: lists and tables ----------------------------------------------------------------------

TABLE = ("<html lang='en'><body><main><h1>Plans</h1>\n<p>" + LEAD40 + "</p>\n{block}</main></body></html>")


def test_a_table_with_no_header_cells_gets_a_scoped_header_row():
    block = ("<table>\n<tr><td>Plan</td><td>Seats</td></tr>\n"
             "<tr><td>Basic</td><td>1</td></tr>\n</table>\n")
    src = TABLE.format(block=block)
    res = run(src)
    found = by_id(res, "aeo.table.header")
    assert len(found) == 1 and found[0].evidence == "[standard]"
    after = apply_diff(src, res.diff)
    assert '<tr><th scope="col">Plan</th><th scope="col">Seats</th></tr>' in after
    assert "<tr><td>Basic</td><td>1</td></tr>" in after
    assert by_id(run(after), "aeo.table.header") == []


def test_a_table_that_already_has_headers_is_left_alone():
    block = "<table><tr><th>Plan</th><th>Seats</th></tr><tr><td>Basic</td><td>1</td></tr></table>"
    assert by_id(run(TABLE.format(block=block)), "aeo.table.header") == []


def test_numbered_paragraphs_become_an_ordered_list_with_the_same_words():
    block = "<p>1. Claim the profile.</p>\n<p>2. Add the opening hours.</p>\n<p>3. Ask for reviews.</p>\n"
    src = TABLE.format(block=block)
    res = run(src)
    assert len(by_id(res, "aeo.list.markup")) == 1
    after = apply_diff(src, res.diff)
    assert ("<ol>\n<li>Claim the profile.</li>\n<li>Add the opening hours.</li>\n"
            "<li>Ask for reviews.</li>\n</ol>") in after
    assert invented_words(src, added_text(res.diff)) == []


def test_out_of_sequence_numbers_are_not_turned_into_a_list():
    block = "<p>1. Claim the profile.</p>\n<p>3. Add the opening hours.</p>\n<p>4. Ask for reviews.</p>\n"
    assert by_id(run(TABLE.format(block=block)), "aeo.list.markup") == []


def test_dash_paragraphs_become_an_unordered_list():
    block = "<p>- Reviews</p>\n<p>- Citations</p>\n<p>- Profile</p>\n"
    src = TABLE.format(block=block)
    assert "<ul>\n<li>Reviews</li>" in apply_diff(src, run(src).diff)


def test_a_table_image_without_a_real_table_is_flagged_without_a_diff():
    block = '<img src="/img/plan-comparison-table.png" alt="Plan comparison table">\n'
    found = by_id(run(TABLE.format(block=block)), "aeo.table.image")
    assert found and not found[0].has_edit


def test_a_comparison_page_with_no_table_is_told_so():
    src = ("<html lang='en'><body><main><h1>Alpha vs Beta</h1>\n<p>" + LEAD40 +
           "</p></main></body></html>")
    found = by_id(run(src), "aeo.table.missing")
    assert found and not found[0].has_edit and run(src).intent == "compare"


# --- rule 7: entity consistency -------------------------------------------------------------------

def entity_page(body: str, title: str = "What is OmniRank? | Docs") -> str:
    return (f"<html lang='en'><head><title>{title}</title></head><body><main>"
            f"<h1>What is OmniRank?</h1>\n<p>OmniRank is a toolkit that checks pages for "
            f"search and answer engines and it prints a diff for every finding it makes "
            f"so that you can review each change before you apply it to your site "
            f"files.</p>\n{body}\n</main></body></html>")


def test_different_spellings_of_the_entity_are_flagged_without_a_diff():
    src = entity_page("<h2>Setup</h2>\n<p>Install Omni Rank with pip and run omni-rank sweep.</p>")
    found = by_id(run(src), "aeo.entity.variants")
    assert len(found) == 1 and not found[0].has_edit
    assert {"OmniRank", "Omni Rank", "omni-rank"} <= set(found[0].before.split(" | "))


def test_case_only_differences_are_not_inconsistency():
    src = entity_page("<h2>Setup</h2>\n<p>Install omnirank with pip and run OMNIRANK sweep.</p>")
    assert by_id(run(src), "aeo.entity.variants") == []


def test_a_title_that_never_names_the_entity_is_flagged():
    found = by_id(run(entity_page("", title="Docs home")), "aeo.entity.title")
    assert found and not found[0].has_edit


# --- rule 8: freshness ---------------------------------------------------------------------------------

def fresh_page(visible: str, modified: str | None) -> str:
    ld = ('<script type="application/ld+json">{"@context":"https://schema.org","@type":"Article",'
          f'"headline":"x","dateModified":"{modified}"}}</script>') if modified else ""
    return (f"<html lang='en'><head>{ld}</head><body><main><h1>Topic Guide</h1>\n"
            f"<p>{LEAD40}</p>\n{visible}\n</main></body></html>")


def test_visible_updated_date_that_disagrees_with_datemodified_is_flagged():
    src = fresh_page("<p>Last updated: March 3, 2024</p>", "2025-06-01")
    found = by_id(run(src, as_of=__import__("datetime").date(2025, 7, 1)), "aeo.freshness.mismatch")
    assert len(found) == 1 and "2024-03-03" in found[0].message and "2025-06-01" in found[0].message
    assert not found[0].has_edit


def test_matching_dates_are_not_flagged():
    src = fresh_page("<p>Updated on 2025-06-01</p>", "2025-06-01T09:00:00+06:00")
    res = run(src, as_of=__import__("datetime").date(2025, 7, 1))
    assert not [f for f in res.findings if f.id.startswith("aeo.freshness")]


def test_datemodified_with_no_visible_date_is_flagged():
    src = fresh_page("", "2025-06-01")
    assert by_id(run(src), "aeo.freshness.not-visible")


def test_a_visible_date_far_in_the_past_is_flagged_as_stale():
    src = fresh_page("<p>Updated on 2021-01-05</p>", "2021-01-05")
    res = run(src, as_of=__import__("datetime").date(2026, 11, 29))
    assert by_id(res, "aeo.freshness.stale")


def test_hidden_updated_dates_do_not_count():
    src = fresh_page('<p class="sr-only">Updated on 2025-06-01</p>', "2025-06-01")
    assert by_id(run(src), "aeo.freshness.not-visible")


# --- rule 9: author and provenance ------------------------------------------------------------------------

def article(extra: str = "") -> str:
    return (f"<html lang='en'><body><main><article><h1>Topic Guide</h1>\n{extra}"
            f"<p>{LEAD40}</p>\n</article></main></body></html>")


def test_an_article_with_no_byline_gets_a_todo_and_no_invented_author():
    src = article()
    res = run(src)
    found = by_id(res, "aeo.author.missing")
    assert found and found[0].evidence == "[guideline]" and "OMNIRANK-TODO" in found[0].todo
    assert added_text(res.diff).strip() == ""


def test_a_byline_satisfies_the_rule_and_missing_policy_is_only_advice():
    res = run(article('<p class="byline">By Jane Roe</p>\n'))
    assert by_id(res, "aeo.author.missing") == []
    policy = by_id(res, "aeo.author.policy")
    assert policy and not policy[0].has_edit


def test_a_policy_link_clears_the_policy_advice():
    res = run(article('<p class="byline">By Jane Roe</p>\n<a href="/editorial-policy">Editorial policy</a>\n'))
    assert by_id(res, "aeo.author.policy") == []


def test_non_article_pages_do_not_need_an_author():
    src = ("<html lang='en'><body><main><h1>Pricing</h1>\n<p>" + LEAD40 + "</p></main></body></html>")
    assert not [f for f in run(src).findings if f.id.startswith("aeo.author")]


# --- rule 10: semantic HTML ----------------------------------------------------------------------------------

def test_a_page_without_main_is_flagged():
    src = "<html lang='en'><body><h1>Topic</h1>\n<p>" + LEAD40 + "</p></body></html>"
    assert by_id(run(src), "aeo.semantic.main")


def test_skipped_heading_levels_and_multiple_h1_are_flagged():
    src = ("<html lang='en'><body><main><h1>Topic</h1>\n<p>" + LEAD40 + "</p>\n"
           "<h3>Deep</h3>\n<p>x</p><h1>Again</h1></main></body></html>")
    ids = {f.id for f in run(src).findings}
    assert {"aeo.semantic.headings"} <= ids
    msg = by_id(run(src), "aeo.semantic.headings")[0].message
    assert "h1 to h3" in msg and "2 <h1>" in msg


def test_bold_paragraphs_and_styled_divs_standing_in_for_headings_are_flagged():
    src = ("<html lang='en'><body><main><h1>Topic</h1>\n<p>" + LEAD40 + "</p>\n"
           "<p><strong>Pricing</strong></p>\n<p>Plans are monthly.</p>\n"
           '<div class="h2">Support</div>\n<p>Ask us.</p></main></body></html>')
    found = by_id(run(src), "aeo.semantic.pseudo-heading")
    assert {f.before for f in found} == {"Pricing", "Support"}


def test_a_well_structured_page_has_no_semantic_findings():
    src = ("<html lang='en'><body><main><h1>Topic</h1>\n<p>" + LEAD40 + "</p>\n"
           "<h2>Part</h2>\n<p>Text.</p></main></body></html>")
    assert not [f for f in run(src).findings if f.id.startswith("aeo.semantic")]


# --- rule 11: quote-ability -------------------------------------------------------------------------------------

def test_an_answer_in_a_collapsed_panel_is_flagged():
    src = ("<html lang='en'><body><main><h1>Topic</h1>\n<p>" + LEAD40 + "</p>\n"
           '<button aria-expanded="false" aria-controls="a1">How long does setup take?</button>\n'
           '<div id="a1" hidden>Setup takes one afternoon.</div></main></body></html>')
    found = by_id(run(src), "aeo.quotable.collapsed")
    assert len(found) == 1 and found[0].before == "How long does setup take?"
    assert not found[0].has_edit


def test_native_details_is_not_flagged():
    src = ("<html lang='en'><body><main><h1>Topic</h1>\n<p>" + LEAD40 + "</p>\n"
           "<details><summary>How long does setup take?</summary>Setup takes one afternoon.</details>"
           "</main></body></html>")
    assert by_id(run(src), "aeo.quotable.collapsed") == []


def test_an_overlong_sentence_in_the_answer_is_flagged():
    long_sentence = " ".join(["word"] * 45) + "."
    src = f"<html lang='en'><body><main><h1>Topic</h1>\n<p>{long_sentence}</p></main></body></html>"
    assert by_id(run(src), "aeo.quotable.long-sentence")


# --- rule 12: language correctness ----------------------------------------------------------------------------------

def test_a_missing_lang_attribute_is_flagged_without_a_guessed_value():
    src = "<html><body><main><h1>Topic</h1>\n<p>" + LEAD40 + "</p></main></body></html>"
    found = by_id(run(src), "aeo.lang.missing")
    assert found and found[0].evidence == "[standard]" and not found[0].has_edit
    assert 'lang="en"' not in found[0].message


def test_bengali_text_on_a_page_declared_english_is_a_mismatch():
    src = load("bengali.html").replace('<html lang="bn">', '<html lang="en">')
    found = by_id(run(src), "aeo.lang.mismatch")
    assert found and found[0].before == "en"


def test_mixed_bengali_and_english_is_flagged_unless_marked_with_lang():
    mixed = ("<html lang='bn'><body><main><h1>বিষয়</h1>\n<p>এটি একটি পরীক্ষা পৃষ্ঠা যেখানে বাংলা "
             "লেখা আছে এবং সাথে {en} আছে।</p></main></body></html>")
    unmarked = mixed.format(en="search engine optimization and content marketing tools")
    marked = mixed.format(en='<span lang="en">search engine optimization and content marketing tools</span>')
    assert by_id(run(unmarked), "aeo.lang.mixed")
    assert by_id(run(marked), "aeo.lang.mixed") == []


# --- Bengali page -------------------------------------------------------------------------------------------

def test_bengali_page_buried_definition_is_advice_with_no_new_words():
    src = load("bengali.html")
    res = run(src)
    assert res.lang == "bn" and res.intent == "define" and res.entity == "এসইও"
    found = by_id(res, "aeo.bluf.buried")
    assert len(found) == 1 and found[0].after is None
    after = apply_diff(src, res.diff)
    assert para_after(after, "এসইও কী?") == "স্বাগতম আমাদের গাইডে।"       # not reordered
    assert invented_words(src, added_text(res.diff)) == []


def test_bengali_sentences_split_on_the_danda_and_question_mark():
    assert sentences("এটি প্রথম। এটি দ্বিতীয়? এটি তৃতীয়!") == ["এটি প্রথম।", "এটি দ্বিতীয়?", "এটি তৃতীয়!"]
    assert sentences("মূল্য ৩.৫ টাকা। শেষ।") == ["মূল্য ৩.৫ টাকা।", "শেষ।"]


def test_bengali_statistic_without_a_source_is_flagged_with_bengali_digits():
    src = load("bengali.html").replace(
        "তাই নিয়মিত", "প্রায় ৪০ শতাংশ গ্রাহক এভাবে খোঁজেন। তাই নিয়মিত")
    found = by_id(run(src), "aeo.facts.unsourced")
    assert found and "৪০ শতাংশ" in found[0].before


def test_bengali_pronoun_opening_is_flagged_but_never_rewritten():
    src = load("bengali.html").replace(
        "<p>বেশিরভাগ মানুষ", "<p>এটি গুরুত্বপূর্ণ কারণ বেশিরভাগ মানুষ")
    found = by_id(run(src), "aeo.passage.pronoun")
    assert found and found[0].after is None


def test_bengali_page_with_matching_lang_has_no_language_findings():
    assert not [f for f in run(load("bengali.html")).findings if f.id.startswith("aeo.lang")]


# --- idempotency, convergence, git ------------------------------------------------------------------------------

FIXTURES = ["define_en.html", "bengali.html", "compliant.html"]
AS_OF = __import__("datetime").date(2026, 11, 29)


def test_an_already_compliant_page_yields_no_findings_and_no_diff():
    res = run(load("compliant.html"), as_of=AS_OF)
    assert res.findings == [] and res.diff == ""
    assert res.intent == "define" and res.entity == "Local SEO"


@pytest.mark.parametrize("name", FIXTURES)
def test_every_fixture_converges_after_applying_its_own_diff(name):
    src = load(name)
    for _ in range(5):
        res = run(src, as_of=AS_OF)
        if not res.diff:
            break
        src = apply_diff(src, res.diff)
    else:
        raise AssertionError("did not converge")
    assert run(src, as_of=AS_OF).diff == ""


@pytest.mark.parametrize("name", ["define_en.html", "bengali.html"])
def test_every_fixture_diff_applies_with_real_git(tmp_path, name):
    from tests._patch import git_apply
    src = load(name)
    res = run(src, as_of=AS_OF)
    (tmp_path / "index.html").write_text(src, encoding="utf-8")
    done = git_apply(tmp_path, res.diff)
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "index.html").read_text(encoding="utf-8") == res.edited_text


@pytest.mark.parametrize("name", FIXTURES)
def test_no_new_facts_in_any_fixture_diff(name):
    src = load(name)
    res = run(src, as_of=AS_OF)
    assert invented_words(src, added_text(res.diff)) == []
    for f in res.findings:
        assert invented_words(src, f.after or "") == []


def test_diff_survives_crlf_and_a_missing_final_newline(tmp_path):
    from tests._patch import git_apply
    src = load("define_en.html").replace("\n", "\r\n").rstrip("\r\n")
    res = analyse(src, source_path="index.html")
    assert res.diff
    (tmp_path / "index.html").write_bytes(src.encode("utf-8"))
    assert git_apply(tmp_path, res.diff).returncode == 0
    assert "\r\n" in (tmp_path / "index.html").read_bytes().decode("utf-8")


# --- visible text only; skipped pages ---------------------------------------------------------------------------------

@pytest.mark.parametrize("wrapper", [
    '<div hidden>{x}</div>', '<div aria-hidden="true">{x}</div>', '<div class="sr-only">{x}</div>',
    '<div style="display:none">{x}</div>', "<template>{x}</template>", "<noscript>{x}</noscript>",
])
def test_hidden_markup_never_counts_as_page_text(wrapper):
    answer = " ".join(["Hidden answer words."] * 14)
    src = (f"<html lang='en'><body><main><h1>Topic</h1>\n<p>Short.</p>\n"
           f"{wrapper.format(x=f'<p>{answer}</p>')}\n</main></body></html>")
    res = run(src)
    assert by_id(res, "aeo.bluf.length")
    assert "Hidden answer" not in res.edited_text.split("<main>")[1].split("</h1>")[1].split("Short.")[0]


def test_noindex_pages_are_skipped():
    src = '<html lang="en"><head><meta name="Robots" content="NOINDEX,follow"></head><body><main><h1>x</h1><p>y.</p></main></body></html>'
    res = run(src)
    assert res.skipped == "noindex" and res.findings == []


def test_pages_without_an_h1_or_text_are_skipped():
    assert run("<html lang='en'><body><div id='root'></div></body></html>").skipped == "no-content"


def test_inline_markup_in_a_paragraph_blocks_the_edit_but_not_the_finding():
    src = ("<html lang='en'><body><main><h1>Pricing</h1>\n"
           "<p>Our <a href='/plans'>plans</a> are simple.</p></main></body></html>")
    found = by_id(run(src), "aeo.bluf.length")
    assert found and found[0].todo           # missing answer: TODO is still safe to add


def test_a_trim_is_refused_when_the_paragraph_contains_a_link():
    long_para = " ".join(["Sentence number one is here and it has some words in it."] * 8)
    src = (f"<html lang='en'><body><main><h1>Topic</h1>\n"
           f"<p>{long_para} See <a href='/x'>more</a>.</p></main></body></html>")
    found = by_id(run(src), "aeo.bluf.length")
    assert found and not found[0].has_edit and run(src).diff == ""


# --- evidence honesty ------------------------------------------------------------------------------------------------------

CAUSAL = __import__("re").compile(
    r"\b(will (increase|boost|improve|raise|get you)|guarantee[sd]?|ensures?|causes?[sd]? (more )?"
    r"(citations|rankings|traffic)|boosts? (your )?(rank|citation|traffic))", __import__("re").I)


@pytest.mark.parametrize("name", FIXTURES)
def test_findings_carry_a_valid_evidence_tag_and_never_promise_results(name):
    res = run(load(name), as_of=AS_OF)
    for f in res.findings:
        assert f.evidence in {"[standard]", "[guideline]", "[correlational]", "[experimental]"}
        assert not CAUSAL.search(f.message.replace(_NO_CAUSE, "")), f.message
        if f.evidence == "[correlational]":
            assert _NO_CAUSE in f.message      # spec section 2: never present it as a cause


def test_every_rule_one_to_twelve_fires_on_some_page():
    pages = [
        load("define_en.html"),                                                   # 1, 9
        QUESTION_PAGE.format(lead=LEAD),                                          # 2
        PASSAGE.format(h1="What is Local SEO?", para="It covers reviews, citations and each nearby location."),  # 3
        FACTS.format(lead=LEAD40, body="<p>Sales grew by 40% after the change.</p>"),   # 4
        TABLE.format(block="<p>- Reviews</p>\n<p>- Citations</p>\n<p>- Profile</p>\n"),  # 5
        "<html lang='en'><body><main><h1>What is Widget Tuning?</h1>\n<p>" + " ".join(
            ["Tuning widgets takes patience and a steady hand."] * 5) + "</p></main></body></html>",  # 6
        entity_page("<h2>Setup</h2>\n<p>Install Omni Rank with pip.</p>"),        # 7
        fresh_page("<p>Last updated: March 3, 2024</p>", "2025-06-01"),            # 8
        "<html lang='en'><body><h1>Topic</h1>\n<p>" + LEAD40 + "</p></body></html>",  # 10
        ("<html lang='en'><body><main><h1>Topic</h1>\n<p>" + LEAD40 + "</p>\n"
         '<button aria-controls="a1">How long does setup take?</button>'
         '<div id="a1" hidden>One afternoon.</div></main></body></html>'),          # 11
        "<html><body><main><h1>Topic</h1>\n<p>" + LEAD40 + "</p></main></body></html>",  # 12
    ]
    fired = {f.rule for page in pages for f in run(page, as_of=AS_OF).findings}
    assert set(range(1, 13)) <= fired


@pytest.mark.parametrize("span", [
    '<span hidden>{x}</span>', '<span aria-hidden="true">{x}</span>', '<span class="visually-hidden">{x}</span>',
    '<span style="visibility:hidden">{x}</span>', "<script>{x}</script>", "<style>{x}</style>",
])
def test_hidden_inline_text_inside_a_visible_paragraph_is_not_counted(span):
    hidden = " ".join(["padding"] * 45)
    src = (f"<html lang='en'><body><main><h1>Topic</h1>\n<p>Short intro. {span.format(x=hidden)}</p>"
           "</main></body></html>").replace("\\n", "\n")
    found = by_id(run(src), "aeo.bluf.length")
    assert found and found[0].before == "Short intro."


def test_a_sentence_that_merely_starts_with_the_entity_is_not_its_definition():
    src = ("<html lang='en'><body><main><h1>What is Widget Tuning?</h1>\n<p>" + " ".join(
        ["Widget Tuning takes patience and a steady hand."] * 5) + "</p></main></body></html>")
    assert by_id(run(src.replace("\\n", "\n")), "aeo.definition.missing")


# --- CLI ----------------------------------------------------------------------------------------------------------------

def cli(argv):
    import io
    from contextlib import redirect_stderr, redirect_stdout

    from omnirank.cli import main
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


def test_cli_file_json_reports_findings_and_never_writes(tmp_path):
    import json
    page = tmp_path / "index.html"
    page.write_text(load("define_en.html"), encoding="utf-8")
    before = page.read_bytes()
    code, out, _ = cli(["aeo", "--file", str(page), "--root", str(tmp_path), "--json"])
    data = json.loads(out)
    assert code == 1 and data["writes"] is False
    assert data["intent"] == "define" and data["entity"] == "Local SEO"
    first = next(f for f in data["findings"] if f["id"] == "aeo.bluf.buried")
    assert first["location"] == "index.html:11" and first["evidence"] == "[experimental]"
    assert first["before"].startswith("Welcome") and first["todo"]
    assert data["diff"].startswith("--- a/index.html\n+++ b/index.html\n")
    assert page.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["index.html"]


def test_cli_text_output_shows_file_line_before_after_and_the_diff(tmp_path):
    page = tmp_path / "index.html"
    page.write_text(load("define_en.html"), encoding="utf-8")
    code, out, _ = cli(["aeo", "--file", str(page), "--root", str(tmp_path)])
    assert code == 1
    assert "[experimental] aeo.bluf.buried  index.html:11" in out
    assert "before: Welcome to our guide" in out
    assert "OMNIRANK-TODO" in out and "nothing is written" in out


def test_cli_exits_zero_on_a_compliant_page(tmp_path):
    page = tmp_path / "ok.html"
    page.write_text(load("compliant.html"), encoding="utf-8")
    code, out, _ = cli(["aeo", "--file", str(page)])
    assert code == 0 and "no findings" in out


def test_as_of_env_pins_the_clock_and_exposes_the_stale_finding(tmp_path, monkeypatch):
    page = tmp_path / "ok.html"
    page.write_text(load("compliant.html"), encoding="utf-8")
    assert cli(["aeo", "--file", str(page)])[0] == 0           # conftest pins 2026-11-29
    monkeypatch.setenv("OMNIRANK_AS_OF", "2029-01-01")         # two+ years after the fixture date
    code, out, _ = cli(["aeo", "--file", str(page)])
    assert code == 1 and "aeo.freshness.stale" in out and "2029-01-01" in out


def test_malformed_as_of_is_a_usage_error_not_a_silent_fallback(tmp_path, monkeypatch):
    page = tmp_path / "ok.html"
    page.write_text(load("compliant.html"), encoding="utf-8")
    monkeypatch.setenv("OMNIRANK_AS_OF", "yesterday")
    code, _, err = cli(["aeo", "--file", str(page)])
    assert code == 2 and "OMNIRANK_AS_OF" in err


def test_fetch_failure_names_the_reason_not_just_status_zero():
    import httpx
    import respx
    with respx.mock:
        respx.get("https://x.example/").mock(side_effect=httpx.ConnectError("connection refused"))
        code, _, err = cli(["aeo", "https://x.example/"])
    assert code == 2 and "connection refused" in err and "status 0" not in err


def test_cli_usage_errors(tmp_path):
    assert cli(["aeo"])[0] == 2
    assert cli(["aeo", "--file", str(tmp_path / "missing.html")])[0] == 2
    both = cli(["aeo", "https://x.example/", "--file", str(tmp_path / "a.html")])
    assert both[0] == 2 and "exactly one" in both[2]
    assert cli(["aeo", "not-a-url"])[0] == 2


def test_cli_url_with_root_names_the_located_source_file(tmp_path):
    import respx
    html = load("define_en.html")
    (tmp_path / "index.html").write_text(html, encoding="utf-8")
    with respx.mock:
        route = respx.get("https://x.example/").respond(200, text="<html><body>rendered differently</body></html>")
        code, out, _ = cli(["aeo", "https://x.example/", "--root", str(tmp_path), "--json"])
    import json
    data = json.loads(out)
    assert not route.called and code == 1               # the located source is read; no fetch
    assert data["target"] == "index.html"              # the source file, not the fetched page
    assert any("located with exact confidence" in n for n in data["notes"])
    assert data["diff"]


def test_cli_url_without_a_locatable_source_gives_findings_but_no_diff(tmp_path):
    import json

    import respx
    with respx.mock:
        respx.get("https://x.example/p").respond(200, text=load("define_en.html"))
        code, out, _ = cli(["aeo", "https://x.example/p", "--root", str(tmp_path), "--json"])
    data = json.loads(out)
    assert code == 1 and data["diff"] == "" and data["target"] == "https://x.example/p"
    assert any("not located" in n for n in data["notes"])
    assert any(f["id"] == "aeo.bluf.buried" for f in data["findings"])


def test_cli_fetch_failure_exits_two():
    import respx
    with respx.mock:
        respx.get("https://x.example/gone").respond(404)
        assert cli(["aeo", "https://x.example/gone"])[0] == 2


# --- robustness, escaping, conservative edits ----------------------------------------------------------------------------

def test_special_characters_are_escaped_when_text_is_moved():
    long_para = ("R&amp;D teams write &lt;script&gt; as plain text in every guide they publish today. "
                 "They also keep each example short, so readers can copy the line without any surprise. "
                 "Every page lists the steps in order and names the tool used at each step of the way. "
                 "A final note explains where to ask for help when something fails to run on a machine.")
    src = f"<html lang='en'><body><main><h1>Topic</h1>\n<p>{long_para}</p></main></body></html>"
    res = run(src)
    after = apply_diff(src, res.diff)
    assert "&lt;script&gt;" in after and "<script>" not in after and "R&amp;D" in after
    assert visible_text(parse_page(after).h1) == "Topic"
    page = parse_page(after)
    assert "R&D teams write <script> as plain text" in visible_text(page.sections[0].lead_paragraphs()[0])


def test_a_todo_comment_can_never_be_closed_early_by_page_text():
    src = FACTS.format(lead=LEAD40, body="<p>Costs fell 40% --&gt; a lot, then more --&gt; again.</p>")
    after = apply_diff(src, run(src).diff)
    comment = after[after.index("<!-- OMNIRANK-TODO"):]
    comment = comment[:comment.index("-->") + 3]
    assert comment.count("-->") == 1 and comment.count("<!--") == 1 and "--" not in comment[4:-3]


def test_a_first_row_with_numbers_is_data_not_a_header():
    block = "<table><tr><td>Basic</td><td>1</td></tr><tr><td>Pro</td><td>5</td></tr></table>"
    assert by_id(run(TABLE.format(block=block)), "aeo.table.header") == []


def test_malformed_jsonld_does_not_crash_entity_detection():
    src = ('<html lang="en"><head><script type="application/ld+json">'
           '{"@type": {"x": 1}, "name": ["a"]}</script><script type="application/ld+json">[1, "x", null]'
           "</script></head><body><main><h1>Topic</h1>\n<p>" + LEAD40 + "</p></main></body></html>")
    assert run(src).entity is None


@pytest.mark.parametrize("src", [
    "", "<", "<p>", "<html><body><h1>T</h1><p>a<p>b<p>c", "<h1>T</h1><p>x</h1>", "<h1 =>T</h1><p>y",
    "<main><h1>T</h1><p>" + "w " * 70 + "</main>", "<main><h1>T</h1><!-- <p>x</p> --><p>" + "w " * 70 + "</p></main>",
    "<main><h1>T</h1><p>" + "w " * 70 + "<script>var x = '</p>';</script></p></main>",
])
def test_malformed_markup_never_raises_and_never_produces_a_bad_diff(src):
    res = run(src)
    if res.diff:
        assert apply_diff(src, res.diff) == res.edited_text


def test_truncating_a_real_page_anywhere_never_raises_and_its_diff_still_applies():
    base = load("define_en.html") + load("bengali.html")
    for cut in range(0, len(base), 53):
        src = base[:cut]
        res = run(src)
        if res.diff:
            assert apply_diff(src, res.diff) == res.edited_text, cut


def test_the_question_page_converges_in_a_few_passes():
    src = QUESTION_PAGE.format(lead=LEAD)
    for _ in range(6):
        res = run(src)
        if not res.diff:
            break
        src = apply_diff(src, res.diff)
    assert run(src).diff == ""


# --- review fixes -----------------------------------------------------------------------------------------------------

def test_every_added_block_is_a_contiguous_run_of_the_pages_own_text():
    from tests._aeo_support import added_blocks_not_on_page
    for name in ("define_en.html", "bengali.html"):
        src = load(name)
        assert added_blocks_not_on_page(src, run(src, as_of=AS_OF).diff) == []
    q = QUESTION_PAGE.format(lead=LEAD)
    assert added_blocks_not_on_page(q, run(q).diff) == []
    lst = TABLE.format(block="<p>1. Claim the profile.</p>\n<p>2. Add the hours.</p>\n<p>3. Ask for reviews.</p>\n")
    assert added_blocks_not_on_page(lst, run(lst).diff) == []


def test_the_sentence_checker_rejects_a_sentence_that_is_not_on_the_page():
    from tests._aeo_support import added_blocks_not_on_page
    src = load("define_en.html")
    fake = "--- a/x\n+++ b/x\n@@ -1 +1 @@\n+<p>Local SEO is the practice of helping a business grow.</p>\n"
    assert added_blocks_not_on_page(src, fake)


def test_the_word_checker_no_longer_strips_percent_or_currency_symbols():
    src = "<html><body><main><h1>T</h1><p>Sales grew 40 dollars.</p></main></body></html>"
    assert invented_words(src, "Sales grew 40% and cost $40.") == ["$40", "40%", "and", "cost"] \
        or set(invented_words(src, "Sales grew 40% and cost $40.")) >= {"40%", "$40"}


def fresh_el(inner: str, modified: str | None = "2024-05-01") -> str:
    return fresh_page(inner, modified)


def test_the_date_after_the_update_keyword_is_the_one_compared():
    src = fresh_el("<p>Published 2020-01-01, updated 2024-05-01</p>")
    res = run(src, as_of=__import__("datetime").date(2025, 1, 1))
    assert not [f for f in res.findings if f.id.startswith("aeo.freshness")]


def test_a_later_updated_phrase_wins_over_an_earlier_unrelated_year():
    src = fresh_el("<p>Updated for Windows 11, 2023. Last updated 3 Feb 2025</p>", "2025-02-03")
    res = run(src, as_of=__import__("datetime").date(2025, 6, 1))
    assert not [f for f in res.findings if f.id.startswith("aeo.freshness")]


def test_a_body_sentence_about_updating_something_is_not_the_page_date():
    src = fresh_el("<p>We updated the pricing table on 1 Jan 2019.</p>", "2025-02-03")
    res = run(src, as_of=__import__("datetime").date(2025, 6, 1))
    ids_ = {f.id for f in res.findings if f.id.startswith("aeo.freshness")}
    assert ids_ == {"aeo.freshness.not-visible"}


def test_an_unknown_month_name_does_not_raise():
    src = fresh_el("<p>Updated Foo 3, 2025</p>")
    run(src)


def test_time_element_datetime_is_used_inside_the_updated_element():
    src = fresh_el('<p>Updated: <time datetime="2024-05-01">last spring</time></p>')
    assert not [f for f in run(src, as_of=__import__("datetime").date(2025, 1, 1)).findings
                if f.id.startswith("aeo.freshness")]


def test_stale_freshness_is_correlational_per_the_spec():
    src = fresh_page("<p>Updated on 2021-01-05</p>", "2021-01-05")
    assert by_id(run(src, as_of=AS_OF), "aeo.freshness.stale")[0].evidence == "[correlational]"


def test_inserted_lines_use_the_files_own_line_ending(tmp_path):
    from tests._patch import git_apply
    src = load("define_en.html").replace("\n", "\r\n")
    res = analyse(src, source_path="index.html")
    assert res.diff
    (tmp_path / "index.html").write_bytes(src.encode())
    assert git_apply(tmp_path, res.diff).returncode == 0
    out = (tmp_path / "index.html").read_bytes()
    assert out.count(b"\n") == out.count(b"\r\n")


def test_a_heading_is_not_replaced_by_an_unrelated_or_call_to_action_question():
    cta = ("<html lang='en'><body><main><h1>Guide</h1><p>Intro.</p><h2>Pricing</h2>"
           "<p>Want to learn more? Plans start monthly.</p><h2>Other</h2><p>Text.</p></main></body></html>")
    assert by_id(run(cta), "aeo.question-heading.convert") == []
    unrelated = cta.replace("Want to learn more?", "Who writes the guide?")
    assert by_id(run(unrelated), "aeo.question-heading.convert") == []
    related = cta.replace("Want to learn more?", "How is pricing set?")
    assert by_id(run(related), "aeo.question-heading.convert")


def test_an_open_todo_block_is_reported_not_silently_accepted():
    src = ("<html lang='en'><body><main><h1>Pricing</h1>\n<p>Our plans are simple.</p>\n"
           "</main></body></html>")
    after = apply_diff(src, run(src).diff)
    again = by_id(run(after), "aeo.todo.open")
    assert len(again) == 1 and again[0].severity == "info" and not again[0].has_edit
    assert run(after).diff == ""
    assert after.splitlines()[again[0].line - 1].lstrip().startswith("<!-- OMNIRANK-TODO")


def test_a_hidden_link_is_not_a_source():
    src = FACTS.format(lead=LEAD40, body=('<p>Sales grew by 40% after the change.'
                                            '<a href="https://example.org/s" hidden>s</a></p>'))
    assert by_id(run(src), "aeo.facts.unsourced")


def test_wording_does_not_assert_how_answer_engines_work():
    src = load("define_en.html")
    for f in run(src).findings:
        assert "answer engines lift" not in f.message


# --- BLUF safety round ---------------------------------------------------------------------------------------------

def scoped_page(sentences_: list[str], h1: str = "What is Foo?") -> str:
    return (f"<html lang='en'><body><main><h1>{h1}</h1>\n<p>" + " ".join(sentences_)
            + "</p>\n</main></body></html>")


SCOPE = ("Everything on this page describes the discontinued legacy 1.x release only and is "
         "kept here for reference by the maintainers.")
DEFN = "Foo is a command line tool that converts documents between formats and runs on every major desktop platform."
HOWEVER = "However, Foo is not supported on any current release and receives no further fixes of any kind from its team."
SUPPORTS = "It supports fifteen output formats and reads input from files, pipes or network sockets in a single call."


def test_a_cut_that_would_strip_a_scope_qualifier_is_refused():
    src = scoped_page([SCOPE, DEFN, HOWEVER, SUPPORTS])
    res = run(src)
    found = by_id(res, "aeo.bluf.length") + by_id(res, "aeo.bluf.buried")
    assert len(found) == 1 and found[0].after is None and found[0].todo
    after = apply_diff(src, res.diff)
    assert f"<p>{SCOPE} {DEFN} {HOWEVER} {SUPPORTS}</p>" in after       # paragraph untouched


def test_a_cut_ending_on_a_sentence_that_leans_on_the_previous_one_is_refused():
    p1 = ("Monthly plans renew automatically on the first day of each billing period and can be "
          "cancelled at any time from the account page.")
    p2 = ("This does not apply to annual plans, which end on their anniversary date and are never renewed "
          "unless the owner opts in again by hand.")
    src = ("<html lang='en'><body><main><h1>Billing</h1>\n"
           f"<p>{p1}</p>\n<p>{p2} Support answers billing questions every weekday.</p>\n</main></body></html>")
    res = run(src)
    after = apply_diff(src, res.diff)
    assert f"<p>{p2} Support answers billing questions every weekday.</p>" in after
    assert by_id(res, "aeo.bluf.length")[0].after is None


@pytest.mark.parametrize("word", ["However", "But", "Also", "It", "These", "Moreover", "Then"])
def test_a_boundary_before_a_dependent_sentence_is_refused(word):
    base = ("Foo is a command line tool that converts documents between formats and runs on every "
            "major desktop platform used by small teams today.")
    second = "Foo reads input from files, pipes or network sockets in a single call without extra setup or any configuration file."
    dependent = f"{word} the converter keeps the original file untouched and writes a new copy beside it and it never asks the user a question first."
    src = scoped_page([base, second, dependent])
    found = by_id(run(src), "aeo.bluf.length")
    assert found and found[0].after is None


def test_a_cut_is_still_made_when_the_boundary_is_independent():
    base = ("Foo is a command line tool that converts documents between formats and runs on every "
            "major desktop platform used by small teams today.")
    second = "Foo reads input from files, pipes or network sockets in a single call without extra setup or any configuration file."
    third = "The converter keeps the original file untouched and writes a new copy beside it and it never asks the user a question first."
    src = scoped_page([base, second, third])
    found = by_id(run(src), "aeo.bluf.length")
    assert found and found[0].after == f"{base} {second}"


def test_sentences_do_not_split_after_abbreviations_or_before_digits_and_lowercase():
    assert sentences("The firm employs approx. 40 people across three offices.") == [
        "The firm employs approx. 40 people across three offices."]
    assert sentences("Acme Ltd. operates here. Next one.") == ["Acme Ltd. operates here.", "Next one."]
    assert sentences("It ended at no. 5 on the list. Done.") == ["It ended at no. 5 on the list.", "Done."]
    assert sentences("It was cheap. 40 people came.") == ["It was cheap. 40 people came."]
    assert sentences("We tried it. then left.") == ["We tried it. then left."]
    assert sentences("First one. Second one.") == ["First one.", "Second one."]


def test_the_page_checker_does_not_share_the_splitter_under_test():
    from tests._aeo_support import added_blocks_not_on_page
    src = load("define_en.html")
    reordered = ("--- a/x\n+++ b/x\n@@ -1 +1 @@\n+<p>Business owners use it to reach nearby customers who are "
                 "ready to visit or call. Local SEO is the practice of helping a business appear in searches "
                 "made near its location.</p>\n")
    assert added_blocks_not_on_page(src, reordered)          # words are all there, order is not


def test_a_heading_must_keep_every_word_of_the_old_heading():
    base = ("<html lang='en'><body><main><h1>Guide</h1><p>Intro.</p><h2>{h}</h2>"
            "<p>{q} Plans start monthly.</p><h2>Other</h2><p>Text.</p></main></body></html>")
    assert by_id(run(base.format(h="Build speed", q="Are you tired of slow builds?")),
                 "aeo.question-heading.convert") == []
    assert by_id(run(base.format(h="Pricing plans", q="How is pricing set?")),
                 "aeo.question-heading.convert") == []
    assert by_id(run(base.format(h="Pricing", q="How is your pricing set?")),
                 "aeo.question-heading.convert") == []
    assert by_id(run(base.format(h="Pricing", q="How is pricing set?")), "aeo.question-heading.convert")


def test_semantic_and_freshness_tags_are_the_documented_ones():
    src = ("<html lang='en'><body><h1>Topic</h1>\n<p>" + LEAD40 + "</p></body></html>")
    assert by_id(run(src), "aeo.semantic.main")[0].evidence == "[guideline]"


def test_a_qualifier_left_behind_by_the_cut_blocks_the_cut():
    a = "Foo is a command line tool that converts documents between formats and runs on every major desktop platform used by small teams today."
    b = "Foo reads input from files, pipes or network sockets in a single call without extra setup or any configuration file."
    c = "The project is maintained for the legacy 1.x release only and receives no new features or fixes of any other kind at all."
    src = scoped_page([a, b, c], h1="Foo overview")
    found = by_id(run(src), "aeo.bluf.length")
    assert found and found[0].after is None and "scopes or qualifies" in found[0].message
    assert f"<p>{a} {b} {c}</p>" in apply_diff(src, run(src).diff)


def test_the_scope_page_with_a_non_entity_heading_is_refused_on_the_contrast_word():
    src = scoped_page([SCOPE, DEFN, HOWEVER, SUPPORTS], h1="Foo overview")
    found = by_id(run(src), "aeo.bluf.length")
    assert found and found[0].after is None and "However" in found[0].message
