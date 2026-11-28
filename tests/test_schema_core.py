import copy
import json
import random
from pathlib import Path

import httpx
import pytest
import respx
from omnirank.cli import main
from omnirank.config import load_config
from omnirank.schema.core import TYPES, generate, render_script_tag
from omnirank.schema.extract import (
    facts_from_config,
    facts_from_frontmatter,
    facts_from_html,
    merge_facts,
)
from omnirank.schema.gate import Fact, Gap, Gate
from omnirank.schema.validate import ELIGIBILITY_CHECKED_ON, extract_jsonld, validate

FIX = Path(__file__).parent / "fixtures" / "schema"
PAGE = "https://acme.example/blog/repot-monstera"


def _config_facts():
    return facts_from_config(load_config(FIX / "config.json"))


def _article_source(name="article.html", url=PAGE):
    html = (FIX / name).read_text(encoding="utf-8")
    # same order as runner.py: page facts first, so they win over config where both exist
    return merge_facts(facts_from_html(html, url), _config_facts())


def _nodes(result):
    return {n["@type"]: n for n in result.jsonld["@graph"]}


def _paths(node, scope, prefix=""):
    """Dotted source paths for every non-@ property in a node (lists/dicts flattened)."""
    out = []
    for key, value in node.items():
        if key.startswith("@"):
            continue
        path = f"{prefix}{key}"
        values = value if isinstance(value, list) else [value]
        nested = False
        for item in values:
            if isinstance(item, dict) and "@id" not in item or (
                    isinstance(item, dict) and len(item) > 1):
                nested = True
                out.extend(_paths(item, scope, prefix=path + "."))
        if not nested:
            out.append(path)
    return out


def _leaves(node):
    for key, value in node.items():
        if key.startswith("@"):
            continue
        values = value if isinstance(value, list) else [value]
        for item in values:
            if isinstance(item, dict):
                yield from _leaves(item)
            else:
                yield key, item


def _flat_values(facts):
    vals = set()
    for fact in facts.values():
        v = fact.value
        if isinstance(v, list):
            for item in v:
                vals.add(json.dumps(item, sort_keys=True) if isinstance(item, dict) else item)
                if isinstance(item, dict):
                    vals.update(item.values())
        elif isinstance(v, dict):
            vals.update(v.values())
        else:
            vals.add(v)
    if "page.url" in facts:  # the site root may be derived from the page URL's origin
        from omnirank.schema.extract import origin
        vals.add(origin(facts["page.url"].value))
    return vals


# --- gate -------------------------------------------------------------------


def test_gate_refuses_a_value_without_a_source():
    g, node = Gate(), {}
    assert not g.emit(node, "Article", "headline", Fact("Hi", ""))
    assert node == {}
    assert g.omitted and g.omitted[0].property == "Article.headline"
    assert "source" in g.omitted[0].reason


def test_gate_reports_a_gap_for_a_missing_fact_and_records_sources():
    g, node = Gate(), {}
    assert not g.emit(node, "Article", "headline", None, required=True)
    assert g.omitted == [Gap("Article.headline", g.omitted[0].reason, True)]
    assert g.emit(node, "Article", "headline", Fact("Hi", "html:h1"))
    assert node == {"headline": "Hi"}
    assert g.sources == {"Article.headline": "html:h1"}


def test_gate_refuses_malformed_dates_and_urls():
    g, node = Gate(), {}
    assert not g.emit(node, "Article", "datePublished", Fact("yesterday", "html:time"), kind="date")
    assert not g.emit(node, "Article", "url", Fact("not a url", "html:x"), kind="url")
    assert node == {} and len(g.omitted) == 2


# --- extraction ---------------------------------------------------------------


def test_html_extraction_records_where_each_fact_came_from():
    facts = facts_from_html((FIX / "article.html").read_text(encoding="utf-8"), PAGE)
    assert facts["page.url"].value == PAGE
    assert facts["article.headline"].value == "How to repot a monstera"
    assert facts["article.datePublished"].value == "2026-03-04T09:00:00+06:00"
    assert "time" in facts["article.datePublished"].where
    assert facts["article.dateModified"].value == "2026-05-01"
    assert facts["author.name"].value == "Rina Das"
    assert facts["author.url"].value == "https://acme.example/authors/rina-das"
    assert facts["page.image"].value == "https://acme.example/img/monstera.jpg"
    assert [c["name"] for c in facts["page.breadcrumbs"].value] == [
        "Home", "Blog", "How to repot a monstera"]
    assert facts["page.breadcrumbs"].value[-1]["url"] == PAGE
    assert facts["site.searchUrlTemplate"].value == (
        "https://acme.example/search?q={search_term_string}")


def test_frontmatter_extraction():
    facts = facts_from_frontmatter((FIX / "post.md").read_text(encoding="utf-8"))
    assert facts["article.headline"].value == "Composting for beginners"
    assert facts["article.datePublished"].value == "2026-01-15"
    assert facts["article.dateModified"].value == "2026-02-01T08:30:00Z"
    assert facts["author.name"].value == "Rina Das"
    assert facts["author.sameAs"].value == ["https://www.linkedin.com/in/rina-das"]
    assert facts["page.url"].value == "https://acme.example/blog/composting"
    assert facts["article.headline"].where == "frontmatter:title"


def test_config_extraction_drops_null_sameas():
    facts = _config_facts()
    assert facts["site.sameAs"].value == [
        "https://www.linkedin.com/company/acme-garden", "https://github.com/acme-garden"]
    assert facts["site.name"].where == "config:site.name"


# --- generation ----------------------------------------------------------------


def test_article_graph_links_entities_with_stable_ids():
    res = generate("Article", _article_source())
    nodes = _nodes(res)
    assert set(nodes) == {"Article", "WebPage", "WebSite", "Organization", "Person",
                          "BreadcrumbList"}
    art = nodes["Article"]
    assert art["@id"] == f"{PAGE}#article"
    assert art["author"] == {"@id": nodes["Person"]["@id"]}
    assert art["publisher"] == {"@id": "https://acme.example/#organization"}
    assert art["isPartOf"] == {"@id": f"{PAGE}#webpage"}
    assert nodes["WebPage"]["isPartOf"] == {"@id": "https://acme.example/#website"}
    assert nodes["WebPage"]["breadcrumb"] == {"@id": f"{PAGE}#breadcrumb"}
    assert nodes["WebSite"]["publisher"] == {"@id": "https://acme.example/#organization"}
    assert art["datePublished"] == "2026-03-04T09:00:00+06:00"
    assert "potentialAction" in nodes["WebSite"]


def test_ids_are_stable_across_runs():
    a = generate("Article", _article_source()).jsonld
    b = generate("Article", _article_source()).jsonld
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


@pytest.mark.parametrize("type_", sorted(TYPES))
def test_every_type_validates(type_):
    res = generate(type_, _article_source())
    assert res.jsonld["@graph"], type_
    report = validate(res.jsonld)
    assert report.invalid == [], (type_, report.invalid)
    assert type_ in {n["@type"] for n in res.jsonld["@graph"]}


def test_requested_subtype_is_used():
    for t in ("Article", "BlogPosting", "NewsArticle"):
        assert t in _nodes(generate(t, _article_source()))
    for t in ("AboutPage", "ContactPage", "CollectionPage", "ProfilePage", "WebPage"):
        assert t in _nodes(generate(t, _article_source()))
    for t in ("Organization", "Corporation", "NGO"):
        assert t in _nodes(generate(t, _article_source()))


def test_no_dates_are_invented_when_the_page_has_none():
    res = generate("Article", _article_source("about.html", "https://acme.example/about"))
    art = _nodes(res).get("Article", {})
    assert "datePublished" not in art and "dateModified" not in art
    gaps = {g.property for g in res.omitted}
    assert {"Article.datePublished", "Article.dateModified"} <= gaps


def test_search_action_only_when_a_search_form_exists():
    with_form = _nodes(generate("WebSite", _article_source("home.html", "https://acme.example/")))
    assert with_form["WebSite"]["potentialAction"]["target"]["urlTemplate"] == (
        "https://acme.example/search?s={search_term_string}")
    without = _nodes(generate("WebSite", _article_source("about.html", "https://acme.example/about")))
    assert "potentialAction" not in without["WebSite"]


def test_organization_from_config_only():
    res = generate("Organization", _config_facts())
    org = _nodes(res)["Organization"]
    assert org["name"] == "Acme Garden Supply"
    assert org["legalName"] == "Acme Garden Supply Ltd"
    assert org["address"]["addressLocality"] == "Dhaka"
    assert org["contactPoint"]["telephone"] == "+880-2-5550100"
    assert org["sameAs"] == [
        "https://www.linkedin.com/company/acme-garden", "https://github.com/acme-garden"]
    assert "logo" not in org
    assert "Organization.logo" in {g.property for g in res.omitted}
    assert validate(res.jsonld).invalid == []


def test_logo_only_from_a_real_source():
    src = _article_source("home.html", "https://acme.example/")
    assert _nodes(generate("Organization", src))["Organization"]["logo"] == (
        "https://acme.example/logo.png")


def test_markdown_frontmatter_drives_an_article():
    fm = facts_from_frontmatter((FIX / "post.md").read_text(encoding="utf-8"))
    res = generate("BlogPosting", merge_facts(fm, _config_facts()))
    nodes = _nodes(res)
    post = nodes["BlogPosting"]
    assert post["headline"] == "Composting for beginners"
    assert post["datePublished"] == "2026-01-15"
    assert post["dateModified"] == "2026-02-01T08:30:00Z"
    person = nodes["Person"]
    assert person["jobTitle"] == "Head Gardener"
    assert person["sameAs"] == ["https://www.linkedin.com/in/rina-das"]
    assert validate(res.jsonld).invalid == []


def test_bengali_survives_generation_and_script_tag():
    res = generate("Article", _article_source("bengali.html", "https://acme.example/bn/monstera"))
    nodes = _nodes(res)
    assert nodes["Article"]["headline"] == "মনস্টেরা গাছের যত্ন"
    assert nodes["Person"]["name"] == "রিনা দাস"
    assert nodes["WebPage"]["inLanguage"] == "bn"
    tag = render_script_tag(res.jsonld)
    assert "মনস্টেরা গাছের যত্ন" in tag
    assert "\\u" not in tag
    assert validate(res.jsonld).invalid == []
    assert extract_jsonld(f"<html><head>{tag}</head></html>").blocks[0] == res.jsonld


def test_script_tag_cannot_be_broken_out_of():
    tag = render_script_tag({"@context": "https://schema.org", "@graph": [
        {"@type": "WebPage", "name": "</script><script>alert(1)</script>"}]})
    assert tag.count("</script>") == 1
    assert tag.count("<script") == 1


def test_missing_url_omits_the_node_and_reports_a_required_gap():
    res = generate("Article", merge_facts(facts_from_html(
        (FIX / "article.html").read_text(encoding="utf-8").replace(
            '<link rel="canonical" href="https://acme.example/blog/repot-monstera">', ""), None)))
    assert "Article" not in _nodes(res)
    assert any(g.required and g.property == "Article.url" for g in res.omitted)


def test_unknown_type_is_a_value_error():
    with pytest.raises(ValueError):
        generate("Spaceship", {})


# --- the spec quality bar ---------------------------------------------------------


def _assert_fully_sourced(res, facts):
    values = _flat_values(facts)
    for node in res.jsonld["@graph"]:
        scope = node["@type"]
        for path in _paths(node, scope):
            assert f"{scope}.{path}" in res.sources, f"unsourced {scope}.{path}"
        for key, leaf in _leaves(node):
            if key == "position":
                assert res.sources[f"{scope}.itemListElement.position"].startswith("derived:")
            elif key in ("query-input", "@type"):
                continue
            else:
                assert leaf in values or isinstance(leaf, int) or "{search_term_string}" in str(leaf), (
                    scope, key, leaf)
        for value in res.sources.values():
            assert value.strip()


FIXTURE_CASES = [
    ("Article", "article.html", PAGE),
    ("BlogPosting", "bengali.html", "https://acme.example/bn/monstera"),
    ("WebSite", "home.html", "https://acme.example/"),
    ("AboutPage", "about.html", "https://acme.example/about"),
    ("Organization", "home.html", "https://acme.example/"),
    ("Person", "article.html", PAGE),
    ("ProfilePage", "article.html", PAGE),
    ("ContactPage", "about.html", "https://acme.example/about"),
    ("CollectionPage", "home.html", "https://acme.example/"),
    ("NewsArticle", "article.html", PAGE),
    ("BreadcrumbList", "article.html", PAGE),
]


@pytest.mark.parametrize("seed", range(25))
@pytest.mark.parametrize("type_,name,url", FIXTURE_CASES)
def test_random_removal_never_emits_an_unsourced_property(type_, name, url, seed):
    rng = random.Random(f"{type_}{name}{seed}")
    facts = dict(_article_source(name, url))
    for key in list(facts):
        if rng.random() < 0.4:
            del facts[key]
    res = generate(type_, facts)
    _assert_fully_sourced(res, facts)
    if res.jsonld["@graph"]:
        assert validate(res.jsonld).invalid == [], res.jsonld
    else:
        assert any(g.required for g in res.omitted)


@pytest.mark.parametrize("seed", range(10))
def test_random_html_element_removal_never_emits_unsourced(seed):
    from bs4 import BeautifulSoup

    rng = random.Random(seed)
    soup = BeautifulSoup((FIX / "article.html").read_text(encoding="utf-8"), "lxml")
    for tag in list(soup.find_all(True)):
        if tag.name not in ("html", "body", "head") and rng.random() < 0.3:
            tag.decompose()
    facts = merge_facts(facts_from_html(str(soup), PAGE), _config_facts())
    res = generate("Article", facts)
    _assert_fully_sourced(res, facts)
    if res.jsonld["@graph"]:
        assert validate(res.jsonld).invalid == []


def test_generated_values_always_come_from_a_fact_even_with_hostile_input():
    facts = {"page.url": Fact("https://acme.example/x", "input:page-url"),
             "page.name": Fact("   ", "html:title"),
             "article.headline": Fact("Real", "html:h1"),
             "article.datePublished": Fact("2026-13-45", "html:time")}
    res = generate("Article", facts)
    art = _nodes(res)["Article"]
    assert "datePublished" not in art
    assert art["headline"] == "Real"
    assert "WebPage" in _nodes(res) and "name" not in _nodes(res)["WebPage"]


# --- validator ---------------------------------------------------------------------


def _wrap(node):
    return {"@context": "https://schema.org", **node}


def test_validator_separates_invalid_from_not_eligible():
    ok_but_thin = validate(_wrap({"@type": "Article", "headline": "Hello"}))
    assert ok_but_thin.invalid == []
    assert ok_but_thin.is_valid
    assert {i.property for i in ok_but_thin.not_eligible} >= {"datePublished", "image", "author"}
    assert ok_but_thin.checked_on == ELIGIBILITY_CHECKED_ON


@pytest.mark.parametrize("doc,code", [
    ({"@type": "Article"}, "context.missing"),
    ({"@context": "https://example.com/ctx", "@type": "Article"}, "context.bad"),
    ({"@context": "https://schema.org", "@type": "article"}, "type.case"),
    ({"@context": "https://schema.org"}, "type.missing"),
    ({"@context": "https://schema.org", "@type": "Article", "datePublished": "yesterday"},
     "value.date"),
    ({"@context": "https://schema.org", "@type": "Article", "url": "not a url"}, "value.url"),
    ({"@context": "https://schema.org", "@type": "Article", "headline": 5}, "value.type"),
    ({"@context": "https://schema.org", "@type": "Article", "Headline": "x"}, "property.case"),
    ({"@context": "https://schema.org", "@type": "Article", "author": 12}, "value.type"),
    ({"@context": "https://schema.org", "@graph": [
        {"@type": "WebPage", "@id": "https://a.example/#x"},
        {"@type": "WebSite", "@id": "https://a.example/#x"}]}, "id.duplicate"),
    ({"@context": "https://schema.org", "@graph": []}, "graph.empty"),
])
def test_validator_flags_invalid(doc, code):
    report = validate(doc)
    assert not report.is_valid
    assert code in {i.code for i in report.invalid}, report.invalid


def test_validator_accepts_http_context_and_context_list():
    assert validate({"@context": "http://schema.org", "@type": "WebPage"}).invalid == []
    assert validate({"@context": ["https://schema.org"], "@type": "WebPage"}).invalid == []


def test_breadcrumb_eligibility_needs_two_items():
    one = validate(_wrap({"@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": 1, "name": "Home", "item": "https://a.example/"}]}))
    assert one.invalid == []
    assert any(i.property == "itemListElement" for i in one.not_eligible)


def test_eligibility_table_is_dated_and_not_claimed_live():
    assert ELIGIBILITY_CHECKED_ON == "2026-11-29"
    report = validate(_wrap({"@type": "Article", "headline": "x"}))
    assert any("not re-verified" in n for n in report.notes)


def test_extract_jsonld_reports_parse_errors_and_multiple_scripts():
    html = ('<script type="application/ld+json">{bad</script>'
            '<script type="application/ld+json">{"@context":"https://schema.org","@type":"WebPage"}</script>')
    ex = extract_jsonld(html)
    assert len(ex.blocks) == 1 and len(ex.errors) == 1


# --- CLI -------------------------------------------------------------------------------


def _run(argv, capsys):
    code = main(argv)
    cap = capsys.readouterr()
    return code, cap.out, cap.err


def test_cli_generate_from_file_prints_jsonld_and_gaps(capsys):
    code, out, _ = _run(["schema", "generate", "Article", "--file", str(FIX / "article.html"),
                         "--config", str(FIX / "config.json")], capsys)
    # the fixture's canonical link supplies the page URL, so nothing required is missing
    assert code == 0
    assert '"@graph"' in out and "Gaps" in out
    assert "Organization.logo" in out


def test_cli_generate_json_mode_is_pure_json(capsys):
    code, out, _ = _run(["schema", "generate", "BlogPosting", "--file", str(FIX / "bengali.html"),
                         "--config", str(FIX / "config.json"), "--json"], capsys)
    data = json.loads(out)
    assert code == 0
    assert set(data) >= {"jsonld", "omitted", "sources", "script"}
    assert "মনস্টেরা গাছের যত্ন" in out


def test_cli_exit_1_when_required_gaps_remain(capsys):
    code, out, _ = _run(["schema", "generate", "Article", "--file", str(FIX / "post.md")], capsys)
    # frontmatter gives a page URL and headline but there is no site: Organization/WebSite are gaps
    assert code == 1
    assert "required" in out.lower()


def test_cli_generate_markdown_with_config(capsys):
    code, out, _ = _run(["schema", "generate", "BlogPosting", "--file", str(FIX / "post.md"),
                         "--config", str(FIX / "config.json")], capsys)
    assert code == 0 and "Composting for beginners" in out


def test_cli_usage_errors_exit_2(capsys):
    assert _run(["schema", "generate", "Spaceship"], capsys)[0] == 2
    assert _run(["schema", "generate", "Article", "--file", "/nope/x.html"], capsys)[0] == 2
    assert _run(["schema", "generate", "Article", "--config", "/nope.json"], capsys)[0] == 2
    assert _run(["schema", "validate", "/nope/x.html"], capsys)[0] == 2
    with pytest.raises(SystemExit) as exc:
        main(["schema", "generate", "Article", "--file", "a", "--page", "https://x.example"])
    assert exc.value.code == 2


@respx.mock
def test_cli_generate_from_page_url(capsys):
    respx.get(PAGE).mock(return_value=httpx.Response(
        200, text=(FIX / "article.html").read_text(encoding="utf-8")))
    code, out, _ = _run(["schema", "generate", "Article", "--page", PAGE,
                         "--config", str(FIX / "config.json"), "--json"], capsys)
    assert code == 0
    assert json.loads(out)["jsonld"]["@graph"]


@respx.mock
def test_cli_generate_unreachable_page_exits_2(capsys):
    # an IO failure is not "required gaps remain" (1): it is exit 2, like `aeo`
    respx.get(PAGE).mock(return_value=httpx.Response(404, text="nope"))
    code, _, err = _run(["schema", "generate", "Article", "--page", PAGE], capsys)
    assert code == 2 and "404" in err


@respx.mock
def test_cli_validate_unreachable_url_exits_2(capsys):
    respx.get(PAGE).mock(return_value=httpx.Response(500, text="boom"))
    code, _, err = _run(["schema", "validate", PAGE], capsys)
    assert code == 2 and "500" in err


def test_cli_validate_file_exit_codes(tmp_path, capsys):
    good = generate("Article", _article_source())
    p = tmp_path / "good.html"
    p.write_text(f"<html><head>{render_script_tag(good.jsonld)}</head></html>", encoding="utf-8")
    assert _run(["schema", "validate", str(p)], capsys)[0] == 0
    code, out, _ = _run(["schema", "validate", str(FIX / "bad_jsonld.html")], capsys)
    assert code == 1 and "INVALID" in out
    plain = tmp_path / "x.html"
    plain.write_text("<html></html>")
    assert _run(["schema", "validate", str(plain)], capsys)[0] == 1


def test_cli_validate_json_file(tmp_path, capsys):
    p = tmp_path / "ld.json"
    p.write_text(json.dumps(generate("Organization", _config_facts()).jsonld), encoding="utf-8")
    code, out, _ = _run(["schema", "validate", str(p)], capsys)
    assert code == 0
    assert "NOT ELIGIBLE" in out or "eligib" in out.lower()


@respx.mock
def test_cli_validate_url(capsys):
    good = generate("Article", _article_source())
    respx.get(PAGE).mock(return_value=httpx.Response(
        200, text=f"<html><head>{render_script_tag(good.jsonld)}</head></html>"))
    assert _run(["schema", "validate", PAGE], capsys)[0] == 0


def test_cli_writes_no_files(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    _run(["schema", "generate", "Organization", "--config", str(FIX / "config.json")], capsys)
    assert list(tmp_path.iterdir()) == []


def test_generate_does_not_mutate_its_source():
    src = _article_source()
    before = copy.deepcopy(src)
    generate("Article", src)
    assert src == before


# --- review follow-up -----------------------------------------------------------------


def _times(body):
    return facts_from_html(f"<html><body><article><h1>T</h1>{body}</article></body></html>",
                           "https://a.example/p")


def test_one_time_never_fills_both_published_and_modified():
    f = _times('<p>Posted <time class="updated" datetime="2024-02-01">x</time></p>')
    assert f["article.dateModified"].value == "2024-02-01"
    assert "article.datePublished" not in f


def test_lone_time_equal_to_meta_modified_is_not_published():
    html = ('<html><head><meta property="article:modified_time" content="2024-03-01"></head>'
            '<body><article><h1>T</h1><p>Last edit <time datetime="2024-03-01">x</time></p>'
            '</article></body></html>')
    f = facts_from_html(html, "https://a.example/p")
    assert f["article.dateModified"].value == "2024-03-01"
    assert "article.datePublished" not in f


def test_unrecognised_type_is_not_invalid():
    report = validate(_wrap({"@type": "Volcano", "name": "Etna"}))
    assert report.is_valid and report.invalid == []
    assert [i.code for i in report.unrecognised] == ["type.unrecognised"]
    assert "bundled subset" in report.unrecognised[0].message
    assert report.to_dict()["unrecognised"]


def test_wrong_case_known_type_is_invalid():
    report = validate(_wrap({"@type": "organization"}))
    assert [i.code for i in report.invalid] == ["type.case"]


def test_vocab_context_object_is_accepted():
    doc = {"@context": {"@vocab": "https://schema.org/"}, "@type": "WebPage"}
    assert validate(doc).invalid == []
    assert validate({"@context": {"@vocab": "https://x.example/"}, "@type": "WebPage"}).invalid


def test_gate_requires_a_known_where_prefix():
    g, node = Gate(), {}
    assert not g.emit(node, "A", "name", Fact("x", "somewhere"))
    assert "source" in g.omitted[0].reason
    for where in ("html:h1", "config:site.name", "frontmatter:title", "input:page-url",
                  "derived:x"):
        assert g.emit({}, "A", "name", Fact("x", where))


def test_text_mode_escapes_angle_brackets(tmp_path, capsys):
    page = tmp_path / "p.html"
    page.write_text('<html lang="en"><head><title>a</script><b>x</title>'
                    '<link rel="canonical" href="https://a.example/p"></head>'
                    "<body><h1>h</h1></body></html>", encoding="utf-8")
    _, out, _ = _run(["schema", "generate", "WebPage", "--file", str(page)], capsys)
    assert "</script>" not in out
    assert "\\u003c" in out


def test_fetch_failure_message_only_mentions_redirects_for_redirects(capsys):
    with respx.mock:
        respx.get(PAGE).mock(side_effect=httpx.ConnectError("boom"))
        code, _, err = _run(["schema", "generate", "Article", "--page", PAGE], capsys)
    assert code == 2 and "redirect" not in err
    with respx.mock:
        respx.get(PAGE).mock(return_value=httpx.Response(301, headers={"location": "/x"}))
        _, _, err = _run(["schema", "generate", "Article", "--page", PAGE], capsys)
    assert "redirect" in err


def test_validate_json_file_with_deep_nesting_is_reported_not_raised(tmp_path, capsys):
    p = tmp_path / "deep.json"
    p.write_text("[" * 100000 + "]" * 100000)
    assert _run(["schema", "validate", str(p)], capsys)[0] == 1


def test_person_id_drops_the_author_url_fragment():
    facts = {"page.url": Fact("https://a.example/p", "input:page-url"),
             "author.name": Fact("A", "html:x"),
             "author.url": Fact("https://a.example/a#bio", "html:x")}
    person = _nodes(generate("Person", facts))["Person"]
    assert person["@id"] == "https://a.example/a#person"


def test_last_breadcrumb_source_names_the_page_url_fallback():
    f = facts_from_html((FIX / "article.html").read_text(encoding="utf-8"), PAGE)
    assert "page URL" in f["page.breadcrumbs"].where
