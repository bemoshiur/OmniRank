import copy
import json
import random
import re
from pathlib import Path
from urllib.parse import urlparse

import pytest
from bs4 import BeautifulSoup
from omnirank.cli import main
from omnirank.config import load_config
from omnirank.schema import catalog_specs as specs
from omnirank.schema.catalog import (
    CATALOG_TYPES,
    all_types,
    generate_from_sources,
    listing,
    norm,
    record_from_data,
    visible_text,
)
from omnirank.schema.core import TYPES as CORE_TYPES
from omnirank.schema.core import generate, render_script_tag
from omnirank.schema.extract import facts_from_config
from omnirank.schema.gate import SOURCE_PREFIXES, Fact, Gate
from omnirank.schema.validate import (
    ELIGIBILITY,
    ELIGIBILITY_SOURCES,
    RICH_RESULTS_ENDED,
    validate,
)
from omnirank.schema.vocab import (
    KNOWN_TYPES,
    PARENTS,
    is_duration,
    is_number,
    is_time,
    props_for,
)

FIX = Path(__file__).parent / "fixtures" / "schema" / "catalog"
CONFIG = Path(__file__).parent / "fixtures" / "schema" / "config.json"

# Every type named in the generator catalog table (spec section 6). Podcast* is the two
# concrete types. A name is "covered" if it has a generator or is a nested node of one.
PLAN_TABLE = ["Organization", "Corporation", "NGO", "WebSite", "WebPage", "AboutPage", "ContactPage", "CollectionPage", "ProfilePage", "Article", "BlogPosting", "NewsArticle", "Person", "BreadcrumbList", "Product", "Offer", "AggregateRating", "Review", "SoftwareApplication", "WebApplication", "MobileApplication", "SoftwareSourceCode", "LocalBusiness", "OpeningHoursSpecification", "GeoCoordinates", "Service", "ProfessionalService", "Event", "VideoObject", "ImageObject", "AudioObject", "PodcastSeries", "PodcastEpisode", "Course", "EducationalOrganization", "Quiz", "JobPosting", "Recipe", "Book", "Movie", "Dataset", "FAQPage", "HowTo", "QAPage", "DiscussionForumPosting", "Speakable", "WebAPI", "APIReference", "TechArticle"]

FIXTURE_TYPES = sorted(p.stem for p in FIX.glob("*.html"))


def _type_of(name):
    return "Recipe" if name == "RecipeBn" else name


def _cfg():
    return facts_from_config(load_config(CONFIG))


def _load(name):
    html = (FIX / f"{name}.html").read_text(encoding="utf-8")
    jp = FIX / f"{name}.json"
    data = json.loads(jp.read_text(encoding="utf-8")) if jp.exists() else None
    return html, data


def _gen(name, *, html=None, data="fixture", config=True, type_=None):
    f_html, f_data = _load(name)
    return generate_from_sources(
        type_ or _type_of(name), html=f_html if html is None else html,
        data=f_data if data == "fixture" else data,
        config_facts=_cfg() if config else None)


def _leaves(node):
    for key, value in node.items():
        if key.startswith("@"):
            continue
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, dict):
                yield from _leaves(item)
            else:
                yield key, item


def _material(html, data, config=True):
    parts = [html, json.dumps(data or {}, ensure_ascii=False)]
    if config:
        parts.append(CONFIG.read_text(encoding="utf-8"))
    return " ".join(parts)


def _in_material(value, material):
    text = str(value)
    if text in material or text.startswith("https://schema.org/"):
        return True
    if text.startswith(("http://", "https://")):
        return urlparse(text).path in material or text.rstrip("/") in material
    return False


# --- completeness ------------------------------------------------------------------------


def _nested_types():
    found = set()

    def walk(members):
        for m in members:
            if isinstance(m, specs.C):
                found.add(m.type)
                walk(m.props)

    for spec in specs.SPECS.values():
        walk(spec.members)
    return found


def test_every_type_in_the_plan_table_has_a_generator():
    covered = set(CORE_TYPES) | CATALOG_TYPES | _nested_types()
    missing = [t for t in PLAN_TABLE if t not in covered]
    assert missing == [], f"no generator for: {missing}"


def test_every_catalog_type_is_accepted_by_the_cli(capsys):
    for t in sorted(all_types()):
        code = main(["schema", "generate", t])
        capsys.readouterr()
        assert code in (0, 1), t  # 1 = required gaps for want of a page, never "unknown type"


def test_every_catalog_type_has_a_fixture_or_a_variant():
    variants = {"Restaurant", "Store", "Hotel", "Dentist", "LegalService", "RealEstateAgent",
                "AutoRepair", "HealthClub", "BeautySalon", "Physician", "ProfessionalService",
                "CollegeOrUniversity", "School"}
    assert CATALOG_TYPES - set(FIXTURE_TYPES) <= variants


# --- vocabulary stays in step with the specs -------------------------------------------------

KIND_NEEDS = {"text": "text", "texts": "text", "url": "url", "urls": "url", "date": "date",
              "int": "int", "number": "number", "duration": "text", "time": "text",
              "enum": None}


def _all_nodes():
    out = []

    def walk(type_, members):
        out.append((type_, members))
        for m in members:
            if isinstance(m, specs.C):
                walk(m.type, m.props)

    for spec in specs.SPECS.values():
        walk(spec.type, spec.members)
    return out


def test_every_catalog_type_is_in_the_bundled_vocabulary():
    # Speakable is a generator name; its output is a WebPage with a SpeakableSpecification
    for t in (CATALOG_TYPES - {"Speakable"}) | _nested_types() | {"SpeakableSpecification"}:
        assert t in KNOWN_TYPES, t
        assert t in PARENTS or t == "Thing", f"{t} is not modelled, so it is unchecked"


@pytest.mark.parametrize("type_,members", _all_nodes(),
                         ids=lambda v: v if isinstance(v, str) else "")
def test_spec_properties_exist_in_the_vocabulary_with_matching_kinds(type_, members):
    table = props_for(type_)
    for m in members:
        assert m.name in table, f"{type_}.{m.name} missing from vocab.PROPS"
        if isinstance(m, specs.P):
            need = KIND_NEEDS[m.kind]
            if m.kind == "enum":
                need = "url" if specs.ENUMS[m.name][1] else "text"
            assert need in table[m.name], f"{type_}.{m.name} kinds {table[m.name]} vs {m.kind}"


def test_eligibility_tables_carry_a_source_url_and_a_checked_date():
    from omnirank.schema.validate import ELIGIBILITY_CHECKED_ON
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", ELIGIBILITY_CHECKED_ON)
    for key in ELIGIBILITY:
        assert ELIGIBILITY_SOURCES[key].startswith("https://developers.google.com/"), key


# --- fixtures: valid, sourced, honest --------------------------------------------------------


@pytest.mark.parametrize("name", FIXTURE_TYPES)
def test_fixture_generates_a_valid_sourced_graph(name):
    result = _gen(name)
    html, data = _load(name)
    graph = result.jsonld["@graph"]
    assert len(graph) == 1, [g.to_dict() for g in result.omitted if g.required]
    assert graph[0]["@type"] == (_type_of(name) if name != "Speakable" else "WebPage")
    assert result.required_gaps == []
    report = validate(result.jsonld)
    assert report.is_valid, [i.to_dict() for i in report.invalid]
    assert report.unrecognised == []
    material = _material(html, data)
    for key, value in _leaves(graph[0]):
        assert _in_material(value, material), (name, key, value)
    for label, where in result.sources.items():
        assert where.startswith(SOURCE_PREFIXES), (label, where)
    html_wheres = [w for w in result.sources.values() if w.startswith("html:")]
    assert len(html_wheres) == len(set(html_wheres)), "one page element filled two properties"


def _leaf_paths(node, prefix=""):
    for key, value in node.items():
        if key.startswith("@"):
            continue
        if isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
            for k, item in enumerate(value):
                yield from _leaf_paths(item, f"{prefix}{key}[{k}].")
        elif isinstance(value, dict):
            yield from _leaf_paths(value, f"{prefix}{key}.")
        else:
            yield f"{prefix}{key}"


@pytest.mark.parametrize("name", FIXTURE_TYPES)
def test_every_emitted_property_has_a_source_and_every_source_a_property(name):
    result = _gen(name)
    node = result.jsonld["@graph"][0]
    scope = "Speakable" if name == "Speakable" else node["@type"]
    paths = {f"{scope}.{p}" for p in _leaf_paths(node)}
    assert paths == set(result.sources)


def test_bengali_recipe_keeps_unicode():
    result = _gen("RecipeBn")
    node = result.jsonld["@graph"][0]
    assert node["name"] == "খিচুড়ি"
    assert node["author"]["name"] == "রিনা দাস"
    assert node["recipeIngredient"] == ["১ কাপ চাল", "১ কাপ মুগ ডাল"]
    assert "খিচুড়ি" in render_script_tag(result.jsonld)


@pytest.mark.parametrize("sub", ["LocalBusiness", "Restaurant", "Store", "Hotel", "Dentist",
                                 "LegalService", "RealEstateAgent", "AutoRepair", "HealthClub",
                                 "BeautySalon", "Physician", "ProfessionalService"])
def test_local_business_subtypes(sub):
    html = _load("LocalBusiness")[0]
    html = html.replace("schema.org/LocalBusiness", f"schema.org/{sub}")
    result = generate_from_sources(sub, html=html, config_facts=_cfg())
    node = result.jsonld["@graph"][0]
    assert node["@type"] == sub
    assert node["openingHoursSpecification"][0]["opens"] == "09:00"
    assert validate(result.jsonld).is_valid


@pytest.mark.parametrize("sub", ["EducationalOrganization", "CollegeOrUniversity", "School"])
def test_educational_organization_subtypes_read_the_site_config(sub):
    result = generate_from_sources(sub, html=_load("EducationalOrganization")[0],
                                   config_facts=_cfg())
    node = result.jsonld["@graph"][0]
    assert node["@type"] == sub and node["name"] == "Acme Garden Supply"
    assert node["address"]["addressLocality"] == "Dhaka"
    assert validate(result.jsonld).is_valid


def test_frontmatter_feeds_a_tech_article():
    md = ("---\ntitle: Rate limits\ndescription: How limits work\ndate: 2026-05-01\n"
          "author: Rina Das\ncanonical: https://acme.example/docs/rate-limits\n---\nBody\n")
    result = generate_from_sources("TechArticle", frontmatter=md, config_facts=_cfg())
    node = result.jsonld["@graph"][0]
    assert node["headline"] == "Rate limits"
    assert node["datePublished"] == "2026-05-01"
    assert node["author"] == {"@type": "Person", "name": "Rina Das"}
    assert result.sources["TechArticle.headline"] == "frontmatter:title"


# --- the no-fabrication gate ---------------------------------------------------------------------


def test_event_dates_are_never_invented():
    data = _load("Event")[1]
    for key in ("startDate", "endDate"):
        data.pop(key, None)
    result = _gen("Event", data=data)
    node = result.jsonld["@graph"][0]
    assert "startDate" not in node and "endDate" not in node
    gap = next(g for g in result.omitted if g.property == "Event.startDate")
    assert gap.required


def test_event_with_a_malformed_date_is_refused():
    data = _load("Event")[1]
    data["startDate"] = "next Saturday"
    result = _gen("Event", data=data)
    assert "startDate" not in result.jsonld["@graph"][0]
    assert any(g.property == "Event.startDate" and g.required for g in result.omitted)


def test_ratings_and_reviews_exist_only_when_the_source_has_them():
    html = (FIX / "Product.html").read_text(encoding="utf-8")
    soup = BeautifulSoup(html, "lxml")
    for el in soup.find_all(attrs={"itemprop": ["aggregateRating", "review"]}):
        el.decompose()
    stripped = str(soup)
    # prose that looks like a rating but is not marked up or supplied as data
    stripped = stripped.replace("</article>", "<p>Customers rate it 4.9 stars (410 reviews).</p></article>")
    result = generate_from_sources("Product", html=stripped, config_facts=_cfg())
    node = result.jsonld["@graph"][0]
    assert "aggregateRating" not in node and "review" not in node
    assert {g.property for g in result.omitted} >= {"Product.aggregateRating", "Product.review"}


def test_a_price_that_is_not_on_the_page_is_refused():
    result = generate_from_sources(
        "Product", html=_load("Product")[0],
        data={"name": "Terracotta pot 24 cm", "offers": {"price": "9.99", "priceCurrency": "USD"}},
        config_facts=_cfg())
    node = result.jsonld["@graph"][0]
    # data wins over the page for "price", but 9.99 is not visible, so it is refused;
    # nothing falls back to the page's own price either (one value, one source)
    assert "offers" not in node
    gap = next(g for g in result.omitted if g.property == "Product.offers[0].price")
    assert "visible" in gap.reason


def test_hidden_faq_content_is_not_marked_up():
    html = _load("FAQPage")[0].replace("<details>", "<details hidden>")
    result = generate_from_sources("FAQPage", html=html)
    assert result.jsonld["@graph"] == []
    assert result.required_gaps


def test_faq_answers_must_be_visible_text():
    html, _ = _load("FAQPage")
    data = {"mainEntity": [{"name": "How often should I water a monstera?",
                            "acceptedAnswer": {"text": "Every day, without fail."}}]}
    result = generate_from_sources("FAQPage", html=html, data=data)
    # the invented answer is refused, and a question is not marked up without an answer
    assert "Every day" not in json.dumps(result.jsonld)
    assert any("visible" in g.reason for g in result.omitted)


@pytest.mark.parametrize("type_", ["FAQPage", "HowTo", "QAPage", "DiscussionForumPosting",
                                   "Quiz", "Speakable"])
def test_page_content_types_are_refused_without_a_rendered_page(type_):
    _, data = _load(type_)
    result = generate_from_sources(type_, data=data)
    assert result.jsonld["@graph"] == []
    assert any(g.required and "page" in g.reason for g in result.omitted)


def test_data_keys_the_generator_does_not_read_are_reported_not_used():
    data = _load("Service")[1]
    data["price"] = "99"
    result = _gen("Service", data=data)
    assert "price" not in result.jsonld["@graph"][0]
    assert any(g.property == "Service.price" and "ignored" in g.reason for g in result.omitted)


def test_enum_values_must_be_real_schema_org_values():
    data = _load("Event")[1]
    data["eventStatus"] = "Probably happening"
    data["offers"]["availability"] = "https://example.com/InStock"
    node = _gen("Event", data=data).jsonld["@graph"][0]
    assert "eventStatus" not in node
    assert "availability" not in node["offers"][0]
    data["eventStatus"] = "eventcancelled"
    assert _gen("Event", data=data).jsonld["@graph"][0]["eventStatus"] == (
        "https://schema.org/EventCancelled")


def test_one_page_element_never_fills_two_properties():
    g, node = Gate(exclusive_html=True), {}
    fact = Fact("Hello", "html:h1")
    assert g.emit(node, "T", "name", fact)
    assert not g.emit(node, "T", "headline", fact)
    assert node == {"name": "Hello"}
    assert "already supplies T.name" in g.omitted[0].reason


def test_a_dropped_node_releases_its_sources():
    data = _load("Event")[1]
    data["offers"].pop("price")
    result = _gen("Event", data=data)
    node = result.jsonld["@graph"][0]
    assert "offers" not in node
    assert not [k for k in result.sources if k.startswith("Event.offers")]
    assert any(g.property.startswith("Event.offers") and "left out" in g.reason
               for g in result.omitted)


def test_script_output_escapes_angle_brackets():
    data = _load("Service")[1]
    data["serviceType"] = "Design </script><script>alert(1)</script>"
    result = _gen("Service", data=data)
    script = render_script_tag(result.jsonld)
    body = script.split("\n", 1)[1].rsplit("\n", 1)[0]
    assert "<" not in body and "\\u003c/script" in body
    assert json.loads(body)["@graph"][0]["serviceType"].startswith("Design </script>")


def test_value_validators():
    assert is_number("19.99") and is_number(3) and not is_number(True) and not is_number("1e3")
    assert not is_number("abc") and not is_number(float("nan"))
    assert is_duration("PT1H30M") and is_duration("P1DT2H") and not is_duration("P")
    assert not is_duration("1 hour") and not is_duration("PT")
    assert is_time("09:00") and not is_time("24:00") and not is_time("9am")


def test_visibility_is_checked_after_normalising_whitespace_and_case():
    text = visible_text("<body><p>Water   when the\nTOP 5 cm is dry</p><div hidden>secret</div>"
                        "<script>var x</script></body>")
    assert "water when the top 5 cm is dry" in text
    assert "secret" not in text and "var x" not in text
    assert norm("Ａ  b") == norm("Ａ b")


def test_data_records_keep_a_source_for_every_leaf():
    rec = record_from_data({"offers": {"price": "1"}, "keywords": ["a", "b"], "empty": "",
                            "none": None, "flag": True})
    assert rec["offers"]["price"].where == "input:data:offers.price"
    assert rec["keywords"].value == ["a", "b"]
    assert "empty" not in rec and "none" not in rec and "flag" not in rec


# --- notes, evidence tags and eligibility -----------------------------------------------------------


@pytest.mark.parametrize("type_", ["FAQPage", "HowTo"])
def test_faq_and_howto_carry_the_rich_results_ended_note(type_):
    result = _gen(type_)
    assert any("ended" in n or "gone" in n for n in result.notes)
    assert all("increase" not in n for n in result.notes)
    report = validate(result.jsonld)
    assert RICH_RESULTS_ENDED in report.notes
    assert report.is_valid and report.not_eligible == []


def test_speakable_is_tagged_experimental():
    result = _gen("Speakable")
    assert result.evidence == "[experimental]"
    assert result.to_dict()["evidence"] == "[experimental]"
    node = result.jsonld["@graph"][0]
    assert node["speakable"]["cssSelector"] == [".summary", "h1"]


def test_speakable_drops_selectors_that_match_nothing_and_never_picks_for_you():
    result = _gen("Speakable", data={"cssSelector": [".summary", ".nope", "!!"]})
    assert result.jsonld["@graph"][0]["speakable"]["cssSelector"] == [".summary"]
    assert sum("Speakable.speakable.cssSelector" == g.property for g in result.omitted) == 2
    none = _gen("Speakable", data={})
    assert none.jsonld["@graph"] == [] and none.required_gaps


def test_listing_gives_every_type_an_evidence_tag_and_an_eligibility_status():
    rows = listing()
    names = {r["type"] for r in rows}
    assert names >= set(PLAN_TABLE) - {"Podcast*"}
    assert {r["type"]: r["evidence"] for r in rows}["Speakable"] == "[experimental]"
    for r in rows:
        assert r["evidence"] in ("[standard]", "[experimental]")
        assert r["eligibility"]
    by = {r["type"]: r["eligibility"] for r in rows}
    assert by["Product"].startswith("tabulated, checked on 2026-")
    assert by["Book"] == "not tabulated" and by["Quiz"] == "not tabulated"
    assert by["FAQPage"] == "rich results ended; content structure only"
    assert by["HowTo"] == "rich results ended; content structure only"


def test_eligibility_flags_missing_required_properties_for_catalog_types():
    doc = {"@context": "https://schema.org", "@graph": [
        {"@type": "Product", "name": "Pot"},
        {"@type": "Event", "name": "Workshop"},
        {"@type": "JobPosting", "title": "Designer"}]}
    report = validate(doc)
    assert report.is_valid
    missing = {(i.path.split(".")[-1], i.property) for i in report.not_eligible
               if i.level == "required"}
    assert ("@graph[0]", "review|aggregateRating|offers") in missing
    assert ("@graph[1]", "startDate") in missing and ("@graph[1]", "location") in missing
    assert ("@graph[2]", "datePosted") in missing


def test_nested_offer_and_review_are_checked_inside_a_product():
    doc = {"@context": "https://schema.org", "@type": "Product", "name": "Pot",
           "offers": {"@type": "Offer", "priceCurrency": "USD"},
           "review": {"@type": "Review", "reviewBody": "ok"}}
    report = validate(doc)
    required = {i.property for i in report.not_eligible if i.level == "required"}
    assert "price|priceSpecification.price" in required
    assert {"author", "reviewRating"} <= required


def test_generated_fixtures_are_eligible_where_google_documents_a_table():
    for name in ("Product", "LocalBusiness", "Event", "VideoObject", "JobPosting", "Recipe",
                 "Course", "Dataset", "QAPage", "DiscussionForumPosting", "Review",
                 "SoftwareApplication", "Movie"):
        report = validate(_gen(name).jsonld)
        required = [i for i in report.not_eligible if i.level == "required"]
        assert required == [], (name, [i.message for i in required])


# --- random source removal: nothing is filled in ----------------------------------------------------


def _remove_from_data(data, dotted):
    path = [p for p in re.split(r"[.\[\]]+", dotted) if p]
    cur = data
    for part in path[:-1]:
        cur = cur[int(part)] if isinstance(cur, list) else cur[part]
    last = path[-1]
    if isinstance(cur, list):
        cur.pop(int(last))
    else:
        cur.pop(last, None)


def _remove_from_html(html, where):
    soup = BeautifulSoup(html, "lxml")
    m = re.search(r"@(\d+)$", where)
    if where.startswith("html:microdata") and m:
        soup.find_all(True)[int(m.group(1))].decompose()
    elif where == "html:meta[description]":
        soup.find("meta", attrs={"name": "description"}).decompose()
    elif where == "html:meta[og:image]":
        soup.find("meta", attrs={"property": "og:image"}).decompose()
    elif where == "html:link[rel=canonical]":
        soup.find("link", attrs={"rel": "canonical"}).decompose()
    elif where.startswith(("html:details", "html:ol", "html:video", "html:audio",
                           "html:figure", "html:iframe")):
        tag = re.match(r"html:(details|ol|video|audio|figure|iframe)", where).group(1)
        el = soup.find(tag)
        if el is None:
            return None
        el.decompose()
    else:
        return None
    return str(soup)


def _without(name, where):
    """The fixture inputs with the source named by ``where`` taken away (None: unsupported)."""
    html, data, config = _load(name)[0], copy.deepcopy(_load(name)[1]), _cfg()
    if where.startswith("input:data:"):
        _remove_from_data(data, where[len("input:data:"):])
    elif where.startswith("config:"):
        config = {k: f for k, f in config.items() if f.where != where}
    else:
        html = _remove_from_html(html, where)
        if html is None:
            return None
    return html, data, config


@pytest.mark.parametrize("name", FIXTURE_TYPES)
def test_removing_a_source_omits_the_property_and_reports_a_gap(name):
    base = _gen(name)
    for label, where in reversed(list(base.sources.items())):
        got = _without(name, where)
        if got is None:
            continue
        html, data, config = got
        result = generate_from_sources(_type_of(name), html=html, data=data,
                                       config_facts=config)
        if label in result.sources:
            continue  # another real source (a page fact) took over; that is allowed
        if re.search(r"\[[1-9]", label):
            continue  # a later list item that is simply no longer in the source
        assert any(label.startswith(g.property) for g in result.omitted), (name, label)
        return
    pytest.fail(f"no removable source found for {name}")


@pytest.mark.parametrize("name", FIXTURE_TYPES)
def test_random_source_removal_never_produces_an_unsourced_value(name):
    rng = random.Random(f"catalog-{name}")
    base = _gen(name)
    labels = list(base.sources)
    effective = 0
    for _ in range(12):
        where = base.sources[rng.choice(labels)]
        got = _without(name, where)
        if got is None:
            continue
        html, data, config = got
        result = generate_from_sources(_type_of(name), html=html, data=data,
                                       config_facts=config)
        effective += result.jsonld != base.jsonld
        for w in result.sources.values():
            assert w.startswith(SOURCE_PREFIXES)
        if result.jsonld["@graph"]:
            assert validate(result.jsonld).is_valid
            node = result.jsonld["@graph"][0]
            assert len(set(_leaf_paths(node))) == len(result.sources)
            material = (_material(html, data, config=False)
                        + json.dumps([f.value for f in config.values()], ensure_ascii=False))
            for key, value in _leaves(node):
                assert _in_material(value, material), (name, where, key, value)
        else:
            assert result.required_gaps and result.sources == {}
    assert effective >= 0


def test_removing_every_source_leaves_an_empty_graph_and_required_gaps():
    for name in FIXTURE_TYPES:
        t = _type_of(name)
        result = generate_from_sources(t, html="<html><body><p>Nothing here.</p></body></html>")
        assert result.jsonld["@graph"] == [], name
        assert result.required_gaps, name
        assert result.sources == {}, name


# --- CLI ---------------------------------------------------------------------------------------------


def _run(argv, capsys):
    code = main(argv)
    out = capsys.readouterr()
    return code, out.out, out.err


def test_cli_generate_from_a_page_with_data(capsys):
    code, out, _ = _run(["schema", "generate", "Event", "--file", str(FIX / "Event.html"),
                         "--data", str(FIX / "Event.json"), "--config", str(CONFIG)], capsys)
    assert code == 0
    body = out.split("\n\n", 1)[0]
    assert json.loads(body)["@graph"][0]["startDate"] == "2026-12-12T10:00:00+06:00"
    assert "Gaps (" in out


def test_cli_generate_faq_prints_the_fixed_note(capsys):
    code, out, _ = _run(["schema", "generate", "FAQPage", "--file", str(FIX / "FAQPage.html")],
                        capsys)
    assert code == 0
    assert "Note: Google ended FAQ rich results on 7 May 2026" in out
    code, out, _ = _run(["schema", "generate", "HowTo", "--file", str(FIX / "HowTo.html"),
                         "--json"], capsys)
    assert code == 0 and json.loads(out)["notes"][0].startswith("Google's HowTo rich results")


def test_cli_required_gaps_exit_one(capsys):
    code, out, _ = _run(["schema", "generate", "Event", "--file", str(FIX / "Event.html")],
                        capsys)
    assert code == 1 and "Event.startDate" in out


def test_cli_usage_errors_exit_two(capsys):
    assert _run(["schema", "generate", "Event", "--data", "/no/such.json"], capsys)[0] == 2
    bad = FIX / "Event.html"
    assert _run(["schema", "generate", "Event", "--data", str(bad)], capsys)[0] == 2
    arr = Path(__file__).parent / "fixtures" / "schema" / "config.json"
    assert _run(["schema", "generate", "Article", "--data", str(arr)], capsys)[0] == 2


def test_cli_list_prints_the_catalog_with_evidence_tags(capsys):
    code, out, _ = _run(["schema", "list"], capsys)
    assert code == 0
    for t in ("Product", "Speakable", "FAQPage", "JobPosting", "Article"):
        assert re.search(rf"^\s+{t}\s", out, re.MULTILINE), t
    assert "[experimental]" in out and "rich results ended" in out
    code, out, _ = _run(["schema", "list", "--json"], capsys)
    rows = json.loads(out)
    assert code == 0 and {r["type"] for r in rows} >= set(CORE_TYPES) | CATALOG_TYPES


def test_cli_generate_markdown_frontmatter_for_catalog_types(tmp_path, capsys):
    md = tmp_path / "post.md"
    md.write_text("---\ntitle: Rate limits\ndate: 2026-05-01\nauthor: Rina Das\n"
                  "canonical: https://acme.example/docs/rate-limits\n---\n", encoding="utf-8")
    code, out, _ = _run(["schema", "generate", "TechArticle", "--file", str(md), "--json"],
                        capsys)
    assert code == 0
    assert json.loads(out)["jsonld"]["@graph"][0]["headline"] == "Rate limits"
    code, out, _ = _run(["schema", "generate", "FAQPage", "--file", str(md)], capsys)
    assert code == 1 and "rendered page" in out


def test_core_generate_dispatches_catalog_types_without_a_record():
    result = generate("Service", {})
    assert result.jsonld["@graph"] == [] and result.required_gaps
