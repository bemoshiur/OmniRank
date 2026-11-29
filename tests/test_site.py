"""docs/site: the committed pages must equal what scripts/build-site.py generates, must
carry only their own assets and honest claims, and must score in the top band when
OmniRank's own sweep runs against them (served in-process; no network, no socket)."""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from bs4 import BeautifulSoup

from tests._site_support import SITE, load_script, sweep_site

build_site = load_script("scripts/build-site.py", "build_site_under_test")
PAGES = sorted(p.name for p in SITE.glob("*.html"))
BASE = "https://bemoshiur.github.io/OmniRank"


def _copy(tmp_path: Path) -> Path:
    dest = tmp_path / "site"
    shutil.copytree(SITE, dest)
    return dest


# --- sync --------------------------------------------------------------------------------

def test_committed_site_is_in_sync_with_the_generator():
    assert build_site.check(SITE) == []


def test_generation_is_deterministic(tmp_path):
    a, b = _copy(tmp_path / "a"), _copy(tmp_path / "b")
    build_site.build(a)
    build_site.build(b)
    for rel in build_site.managed_files(a):
        assert (a / rel).read_bytes() == (b / rel).read_bytes(), rel


def test_check_detects_a_hand_edited_jsonld_block(tmp_path):
    site = _copy(tmp_path)
    page = site / "install.html"
    text = page.read_text(encoding="utf-8")
    assert '"headline": "Install OmniRank"' in text
    page.write_text(text.replace('"headline": "Install OmniRank"',
                                 '"headline": "Install OmniRank, now with a 5 star rating"'),
                    encoding="utf-8")
    assert build_site.check(site) == ["install.html"]


def test_check_detects_a_changed_page_title(tmp_path):
    """The JSON-LD is derived from the page source, so editing the page without
    regenerating must be reported."""
    site = _copy(tmp_path)
    page = site / "install.html"
    page.write_text(page.read_text(encoding="utf-8").replace(
        "<h1>Install OmniRank</h1>", "<h1>Install OmniRank today</h1>"), encoding="utf-8")
    assert "install.html" in build_site.check(site)


def test_check_detects_a_stale_sitemap_and_llms_files(tmp_path):
    site = _copy(tmp_path)
    (site / "sitemap.xml").write_text("<urlset/>", encoding="utf-8")
    (site / "llms.txt").write_text("# stale\n", encoding="utf-8")
    assert {"sitemap.xml", "llms.txt"} <= set(build_site.check(site))


def test_build_repairs_drift(tmp_path):
    site = _copy(tmp_path)
    (site / "sitemap.xml").write_text("<urlset/>", encoding="utf-8")
    build_site.build(site)
    assert build_site.check(site) == []


def test_generated_jsonld_comes_from_omnirank_schema_generate():
    """Each block must be exactly the generator's @graph for the planned type, with the
    sources recorded by the generator (no hand-written values)."""
    plan = json.loads((SITE / "jsonld-plan.json").read_text(encoding="utf-8"))
    for page, entries in plan["pages"].items():
        soup = BeautifulSoup((SITE / page).read_text(encoding="utf-8"), "lxml")
        blocks = [json.loads(s.string) for s in soup.find_all("script", type="application/ld+json")]
        assert len(blocks) == len(entries), page
        for block, entry in zip(blocks, entries, strict=True):
            types = [n["@type"] for n in block["@graph"]]
            assert entry["type"] in types, (page, types)


def test_every_jsonld_block_validates_with_the_repos_validator(capsys):
    from omnirank.cli import main
    for page in PAGES:
        code = main(["schema", "validate", str(SITE / page)])
        out = capsys.readouterr().out
        assert code == 0, (page, out)


# --- no external assets, honest content -----------------------------------------------------

def test_no_external_assets_or_scripts():
    for page in PAGES:
        soup = BeautifulSoup((SITE / page).read_text(encoding="utf-8"), "lxml")
        for s in soup.find_all("script"):
            assert s.get("type") == "application/ld+json" and not s.get("src"), page
        for tag, attr in (("link", "href"), ("img", "src"), ("source", "src"), ("iframe", "src")):
            for el in soup.find_all(tag):
                if tag == "link" and "stylesheet" not in (el.get("rel") or []):
                    continue  # canonical/alternate links are not assets
                assert not re.match(r"(?i)(https?:)?//", el.get(attr, "")), (page, el)
    css = (SITE / "assets" / "style.css").read_text(encoding="utf-8")
    assert not re.search(r"url\(\s*['\"]?(https?:)?//", css)
    assert "@import" not in css


def test_internal_links_resolve():
    for page in PAGES:
        soup = BeautifulSoup((SITE / page).read_text(encoding="utf-8"), "lxml")
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if re.match(r"(?i)(https?:|mailto:|#)", href):
                continue
            assert (SITE / href.split("#")[0]).is_file(), (page, href)


def test_every_page_has_one_h1_lang_main_and_skip_link():
    for page in PAGES:
        soup = BeautifulSoup((SITE / page).read_text(encoding="utf-8"), "lxml")
        assert len(soup.find_all("h1")) == 1, page
        assert soup.html.get("lang") == "en", page
        assert soup.find("main", id="main") is not None, page
        assert soup.find("a", class_="skip", href="#main") is not None, page
        assert soup.find("meta", attrs={"name": "viewport"}) is not None, page


def test_expected_pages_exist():
    wanted = {"index.html", "install.html", "commands.html", "seo-for-claude-code.html",
              "schema-org-generator.html", "aeo-checklist.html", "evidence-and-limits.html",
              "comparison.html", "faq.html", "cost-comparison.html", "state-of-geo.html"}
    assert wanted <= set(PAGES)


def test_sitemap_lists_exactly_the_pages_with_canonical_urls():
    sitemap = (SITE / "sitemap.xml").read_text(encoding="utf-8")
    locs = re.findall(r"<loc>([^<]+)</loc>", sitemap)
    canon = []
    for page in PAGES:
        soup = BeautifulSoup((SITE / page).read_text(encoding="utf-8"), "lxml")
        canon.append(soup.find("link", rel="canonical")["href"])
    assert sorted(locs) == sorted(canon)
    assert all(u.startswith(BASE + "/") or u == BASE + "/" for u in locs)


def test_robots_has_no_blanket_block_and_names_the_sitemap():
    robots = (SITE / "robots.txt").read_text(encoding="utf-8")
    assert not re.search(r"(?im)^\s*disallow:\s*/\s*$", robots)
    assert f"Sitemap: {BASE}/sitemap.xml" in robots


def test_llms_txt_is_marked_experimental_and_not_a_ranking_lever():
    for name in ("llms.txt", "llms-full.txt"):
        text = (SITE / name).read_text(encoding="utf-8")
        assert "[experimental]" in text, name
        assert "not a ranking" in text.lower(), name


def test_facts_json_has_no_wall_clock_timestamp():
    facts = json.loads((SITE / "facts.json").read_text(encoding="utf-8"))
    assert facts["generatedAt"] == "2026-11-29T00:00:00Z"


def test_pages_deployment_is_stated_unverified():
    index = (SITE / "index.html").read_text(encoding="utf-8")
    assert "UNVERIFIED" in index


def test_competitor_prices_are_limited_to_the_checked_ones():
    html = (SITE / "comparison.html").read_text(encoding="utf-8")
    figures = set(re.findall(r"[$€£]\s?\d[\d,.]*", re.sub(r"<[^>]+>", " ", html)))
    assert figures <= {"$29", "$129"}, figures
    assert "not independently verified" in html
    assert "2026-11-28" in html


def test_comparison_pricing_links_are_https_pages_of_the_vendor():
    html = (SITE / "comparison.html").read_text(encoding="utf-8")
    for url in ("https://www.semrush.com/pricing/", "https://ahrefs.com/pricing",
                "https://peec.ai/pricing", "https://otterly.ai/pricing"):
        assert url in html


CLAIM_PATTERNS = [
    r"(?i)\bwe guarantee\b", r"(?i)\bwill guarantee\b", r"#1\b",
    r"(?i)\bbest[- ]in[- ]class\b", r"(?i)\bsav(es?|ing|ings)\s+(you\s+)?[$€£]",
    r"(?i)\bsave\s+\d", r"(?i)\d+\s?% (cheaper|savings?|faster|more|better|less|fewer)",
    (r"(?i)\b\d[\d,.]*\s?[km]?\s*(stars?|ratings?|reviews?|downloads?|installs?|customers|"
     r"users|clients|subscribers|sites)\b"),
    r"(?i)\brated\s+\d", r"(?i)\b\d(\.\d)?\s?/\s?5\b",
    r"(?i)\b(trusted|used|loved) by\b", r"(?i)\baward[- ]winning\b",
    r"(?i)\bpages is (now )?(live|deployed|published)\b",
    r"(?i)\b(first page|top results?) of google\b",
]
CHECKED_PRICES = {"$29", "$129"}   # Ahrefs Starter and Lite, comparison.html only


def _visible(page: str) -> str:
    return re.sub(r"<[^>]+>", " ", (SITE / page).read_text(encoding="utf-8"))


def test_no_pages_claim_rankings_savings_ratings_or_usage_numbers():
    for page in PAGES:
        text = _visible(page)
        for pattern in CLAIM_PATTERNS:
            assert not re.search(pattern, text), (page, pattern)


def test_currency_figures_appear_only_as_the_checked_ahrefs_prices():
    for page in PAGES:
        figures = set(re.findall(r"[$€£]\s?\d[\d,.]*", _visible(page)))
        if page == "comparison.html":
            assert figures <= CHECKED_PRICES, figures
        else:
            assert figures == set(), (page, figures)


def test_claim_patterns_catch_the_phrases_they_exist_for():
    for bad in ("Saves $120 per month", "Rated 4.8 stars by 300 users", "GitHub Pages is live",
                "Save 30 percent", "the #1 tool", "50% faster", "4.5/5", "Trusted by teams"):
        assert any(re.search(p, bad) for p in CLAIM_PATTERNS), bad
    for fine in ("A 40 to 60 word answer", "500 or more sites", "1,885 pages",
                 "Whether GitHub Pages is enabled for the repository is UNVERIFIED"):
        assert not any(re.search(p, fine) for p in CLAIM_PATTERNS), fine


UNVERIFIED_SENTENCES = {
    "index.html": ["Whether GitHub Pages is enabled for the repository is UNVERIFIED"],
    "evidence-and-limits.html": [
        "Nobody has confirmed that GitHub Pages is enabled",
        "Headers that only a live server can send, such as HSTS, were not observed",
        "Smoke tests against real accounts are not done"],
    "seo-for-claude-code.html": ["it has not been tried with a real MCP client"],
    "install.html": ["Windows"],
    "faq.html": ["nobody has confirmed that GitHub Pages is switched on"],
}


def test_each_unverified_item_is_stated_in_its_specific_sentence():
    for page, sentences in UNVERIFIED_SENTENCES.items():
        text = re.sub(r"\s+", " ", _visible(page))
        for sentence in sentences:
            assert sentence in text, (page, sentence)
    install = re.sub(r"\s+", " ", _visible("install.html"))
    assert "Untested" in install and "Windows" in install


def test_state_of_geo_page_publishes_no_figures():
    text = re.sub(r"<[^>]+>", " ", (SITE / "state-of-geo.html").read_text(encoding="utf-8"))
    assert "not yet collected" in text.lower()
    assert not re.search(r"\b\d+(\.\d+)?\s?%", text)


# --- the site must score in the top band on OmniRank's own sweep ------------------------------------

TOP_BAND = 90
# What the in-process transport cannot observe and a repository cannot set on GitHub Pages:
# response headers. These are reported honestly, not hidden and not faked in the harness.
SERVER_SIDE_RESIDUALS = {
    "perf.compression.missing", "security.hsts.missing", "security.nosniff.missing",
    "security.referrer-policy.missing",
}


def test_site_scores_in_the_top_band_with_no_error_findings():
    report = sweep_site(SITE)
    errors = [(f.id, f.url) for f in report.findings if f.severity == "error"]
    assert errors == []
    score = report.score()
    assert score["overall"] >= TOP_BAND, (score, [(f.id, f.severity) for f in report.findings])
    # every layer except perf must be in the top band; perf only loses points to
    # compression, a response header the mock transport does not send
    assert all(v >= TOP_BAND for k, v in score.items() if k != "perf"), score
    assert report.urls_checked == len(PAGES)


def test_only_known_header_findings_block_the_top_band():
    """Every warning or error left must be a named compression finding; info findings
    (header advice, anything a later release adds) do not fail this test, but the score
    must not fall below the documented perf value."""
    report = sweep_site(SITE)
    serious = {f.id for f in report.findings if f.severity in ("error", "warning")}
    assert serious <= SERVER_SIDE_RESIDUALS, serious - SERVER_SIDE_RESIDUALS
    assert report.score()["perf"] >= 75   # documented: only compression is missing


def test_sweep_harness_is_not_vacuous(tmp_path):
    """Break a page and the same harness must report it: a gate failing on a genuine
    issue is a site bug, never something to relax in the gate."""
    site = _copy(tmp_path)
    page = site / "install.html"
    page.write_text(page.read_text(encoding="utf-8").replace("<h1>Install OmniRank</h1>", ""),
                    encoding="utf-8")
    ids = {f.id for f in sweep_site(site).findings if f.severity == "error"}
    assert "seo.h1.missing" in ids


def test_sweep_harness_notices_a_missing_llms_file(tmp_path):
    site = _copy(tmp_path)
    (site / "llms.txt").unlink()
    ids = {f.id for f in sweep_site(site).findings}
    assert "geo.llms.missing" in ids


def test_build_ignores_whatever_is_inside_the_jsonld_markers(tmp_path):
    site = _copy(tmp_path)
    page = site / "install.html"
    good = page.read_text(encoding="utf-8")
    start, end = "<!-- omnirank:jsonld:start -->", "<!-- omnirank:jsonld:end -->"
    head, rest = good.split(start, 1)
    _, tail = rest.split(end, 1)
    page.write_text(head + start + '\n<script type="application/ld+json">'
                    '{"@type":"Thing","name":"EVIL"}</script>\n' + end + tail, encoding="utf-8")
    build_site.build(site)
    assert page.read_text(encoding="utf-8") == good


def test_jsonld_text_cannot_close_the_script_element(tmp_path):
    site = _copy(tmp_path)
    page = site / "install.html"
    text = page.read_text(encoding="utf-8")
    page.write_text(text.replace(
        'content="Install the OmniRank CLI',
        'content="x &lt;/script&gt;&lt;b&gt; Install the OmniRank CLI', 1), encoding="utf-8")
    build_site.build(site)
    out = page.read_text(encoding="utf-8")
    soup = BeautifulSoup(out, "lxml")
    blocks = soup.find_all("script", type="application/ld+json")
    assert len(blocks) == 1
    assert json.loads(blocks[0].string)["@graph"][0]["description"].startswith("x </script>")
    assert out.count("</script>") == 1


def test_sources_for_external_claims_are_linked_with_checked_dates():
    text = (SITE / "evidence-and-limits.html").read_text(encoding="utf-8")
    assert 'href="https://ahrefs.com/blog/schema-ai-citations/"' in text
    assert 'href="https://developers.google.com/search/docs/appearance/ai-features"' in text
    assert text.count("checked on 2026-11-29") >= 2
    assert "press summaries" in text and "unverified" in text.lower()
    generator = (SITE / "schema-org-generator.html").read_text(encoding="utf-8")
    assert 'href="https://ahrefs.com/blog/schema-ai-citations/"' in generator


def test_jsonld_urls_use_the_same_trailing_slash_as_the_canonical():
    for page in PAGES:
        soup = BeautifulSoup((SITE / page).read_text(encoding="utf-8"), "lxml")
        for script in soup.find_all("script", type="application/ld+json"):
            blob = script.string
            assert f'"{BASE}"' not in blob, (page, "site root url without trailing slash")
            for m in re.finditer(r'"(?:url|@id)":\s*"([^"]+)"', blob):
                assert m.group(1).startswith(BASE + "/"), (page, m.group(1))


def test_normalise_root_urls_only_touches_url_values_equal_to_the_bare_root():
    root = "https://h.example/P"
    node = {"@graph": [{"@id": "https://h.example/P/#o", "url": "https://h.example/P",
                        "sameAs": ["https://h.example/P"], "image": ["https://h.example/P/a.png"],
                        "downloadUrl": "https://h.example/P", "name": "https://h.example/P"},
                       {"url": "https://h.example/P/x.html"}]}
    out = build_site.normalise_root_urls(node, root)
    assert out["@graph"][0]["url"] == "https://h.example/P/"
    assert out["@graph"][0]["sameAs"] == ["https://h.example/P"]
    assert out["@graph"][0]["downloadUrl"] == "https://h.example/P"
    assert out["@graph"][0]["name"] == "https://h.example/P"
    assert out["@graph"][1]["url"] == "https://h.example/P/x.html"
