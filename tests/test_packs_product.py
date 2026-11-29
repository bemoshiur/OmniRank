"""AI-product pack (spec section 9): manifest -> SoftwareApplication, docs health, agent
discovery, trust pages, pricing, llms.txt and the AI-crawler policy taxonomy.

Fixture: tests/fixtures/packs/product (package.json, README, openapi.yaml, docs with
versioned directories, changelog, robots.txt, AGENTS.md, server.json, .well-known/).
Every value in the generated JSON-LD must trace to a file in that repo.
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

import pytest
from omnirank.packs.crawlers import (
    CATEGORIES,
    CRAWLERS,
    TABLE_CHECKED_ON,
    render_snippet,
)
from omnirank.packs.model import PackError, has_findings
from omnirank.packs.product import run_product
from omnirank.schema import validate

FIX = Path(__file__).parent / "fixtures" / "packs" / "product"


@pytest.fixture(scope="module")
def report():
    return run_product(FIX)


def hits(rep, id_, path=None):
    return [f for f in rep.findings
            if f.id == id_ and (path is None or (f.path or "").endswith(path))]


def make(tmp_path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return tmp_path


def node(rep):
    return rep.schema["jsonld"]["@graph"][0]


# --- SoftwareApplication from the real manifest ---------------------------------------------


def test_software_application_is_built_only_from_manifest_values(report):
    n = node(report)
    assert n["@type"] == "SoftwareApplication"
    assert n["name"] == "acme-agent"
    assert n["softwareVersion"] == "1.4.0"
    assert n["description"] == "Runtime for building tool-using agents."
    assert n["url"] == "https://acme.example/"
    assert n["featureList"] == ["Tool calling with typed schemas", "Streaming responses"]
    offers = n["offers"]
    assert [(o["price"], o["priceCurrency"]) for o in offers] == [(0, "USD"), (29, "USD")]


def test_every_emitted_value_has_a_recorded_source_file(report):
    sources = report.schema["sources"]
    assert sources["SoftwareApplication.softwareVersion"] == "input:package.json:version"
    assert sources["SoftwareApplication.name"] == "input:package.json:name"
    assert sources["SoftwareApplication.url"] == "input:package.json:homepage"
    assert "README.md" in sources["SoftwareApplication.featureList"]
    assert "pricing.json" in sources["SoftwareApplication.offers[1].price"]
    emitted = {k.split(".", 1)[1].split("[")[0] for k in sources}
    assert {"name", "softwareVersion", "description", "url", "featureList", "offers"} <= emitted


def test_properties_with_no_real_source_are_omitted_and_listed_as_gaps(report):
    n = node(report)
    for prop in ("applicationCategory", "operatingSystem", "screenshot", "downloadUrl",
                 "aggregateRating", "review", "license", "releaseNotes", "datePublished"):
        assert prop not in n
    gaps = {g["property"]: g["reason"] for g in report.schema["omitted"]}
    assert "applicationCategory" in " ".join(gaps)
    license_gap = next(r for p, r in gaps.items() if p.endswith("license"))
    assert "MIT" in license_gap and "URL" in license_gap
    assert any("Enterprise" in r for r in gaps.values())          # no numeric price
    assert any(p.endswith("releaseNotes") for p in gaps)


def test_generated_markup_validates_and_never_claims_rich_result_eligibility(report):
    v = report.schema["validation"]
    assert v["valid"] is True
    assert validate(report.schema["jsonld"]).is_valid


def test_billing_period_is_not_representable_and_the_result_says_so(report):
    assert any("period" in n.lower() for n in report.schema["notes"])


def test_package_json_with_only_a_name_emits_only_a_name(tmp_path):
    root = make(tmp_path, {"package.json": '{"name": "solo"}'})
    rep = run_product(root)
    assert node(rep) == {"@type": "SoftwareApplication", "name": "solo"}
    assert {"description", "softwareVersion", "offers", "url"}.isdisjoint(node(rep))


def test_no_manifest_means_no_markup_and_a_finding(tmp_path):
    rep = run_product(make(tmp_path, {"README.md": "hello"}))
    assert rep.schema["jsonld"]["@graph"] == []
    assert hits(rep, "product.manifest.none")


def test_readme_h1_is_only_a_name_fallback_and_never_fills_two_properties(tmp_path):
    root = make(tmp_path, {"package.json": '{"version": "2.0.0"}',
                           "README.md": "# Fancy Tool\n\nIntro paragraph that is not a description.\n"})
    n = node(run_product(root))
    assert n["name"] == "Fancy Tool" and "description" not in n


def test_manifest_name_beats_readme_h1(tmp_path):
    root = make(tmp_path, {"package.json": '{"name": "pkg-name"}', "README.md": "# Display Name\n"})
    assert node(run_product(root))["name"] == "pkg-name"


def test_readme_feature_items_with_markup_are_skipped_not_cleaned(tmp_path):
    readme = "# T\n\n## Features\n\n- Plain item\n- Has `code`\n- **Bold** item\n- Has [link](x)\n"
    rep = run_product(make(tmp_path, {"package.json": '{"name": "t"}', "README.md": readme}))
    assert node(rep)["featureList"] == ["Plain item"]
    assert any("3 feature" in n and "markup" in n for n in rep.notes)


def test_pyproject_is_read_and_dynamic_version_is_a_gap(tmp_path):
    toml = ('[project]\nname = "pyacme"\ndescription = "A python tool"\ndynamic = ["version"]\n'
            'classifiers = ["Operating System :: POSIX :: Linux", "Operating System :: MacOS", '
            '"Topic :: Software Development"]\n[project.urls]\nHomepage = "https://py.example/"\n'
            'Documentation = "https://py.example/docs"\n')
    rep = run_product(make(tmp_path, {"pyproject.toml": toml}))
    n = node(rep)
    assert (n["name"], n["description"], n["url"]) == ("pyacme", "A python tool", "https://py.example/")
    assert n["operatingSystem"] == "Linux, MacOS"
    assert "softwareVersion" not in n
    assert any("dynamic" in g["reason"] for g in rep.schema["omitted"])
    assert rep.schema["sources"]["SoftwareApplication.operatingSystem"].startswith(
        "input:pyproject.toml:")


def test_conflicting_versions_between_manifests_are_reported_not_merged(tmp_path):
    rep = run_product(make(tmp_path, {
        "package.json": '{"name": "x", "version": "1.0.0"}',
        "pyproject.toml": '[project]\nname = "x"\nversion = "2.0.0"\n'}))
    f = hits(rep, "product.manifest.version-conflict")
    assert len(f) == 1 and "1.0.0" in f[0].message and "2.0.0" in f[0].message
    assert node(rep)["softwareVersion"] == "1.0.0"     # package.json wins, deterministically


@pytest.mark.parametrize("text", ["{not json", "[1, 2]", "[" * 200_000, "", '{"name": 5}'])
def test_hostile_or_malformed_package_json_is_a_finding_not_a_crash(tmp_path, text):
    start = time.perf_counter()
    rep = run_product(make(tmp_path, {"package.json": text}))
    assert hits(rep, "product.manifest.unreadable") or hits(rep, "product.manifest.none")
    assert time.perf_counter() - start < 3
    assert rep.schema["jsonld"]["@graph"] == []          # nothing is emitted from a bad manifest


def test_non_http_homepage_is_not_used_as_url(tmp_path):
    rep = run_product(make(tmp_path, {"package.json":
                                      '{"name": "x", "homepage": "javascript:alert(1)"}'}))
    assert "url" not in node(rep)


# --- pricing --------------------------------------------------------------------------------------


def test_no_pricing_file_means_no_offers_and_advice(tmp_path):
    rep = run_product(make(tmp_path, {"package.json": '{"name": "x"}'}))
    assert "offers" not in node(rep)
    assert hits(rep, "product.pricing.none")[0].severity == "advice"


@pytest.mark.parametrize("plan,why", [
    ('{"name": "A", "price": "29", "currency": "USD"}', "price-format"),
    ('{"name": "A", "price": -1, "currency": "USD"}', "price-format"),
    ('{"name": "A", "price": true, "currency": "USD"}', "price-format"),
    ('{"name": "A", "price": 5}', "currency-missing"),
    ('{"name": "A", "price": 5, "currency": "dollars"}', "currency-missing"),
])
def test_bad_plans_are_reported_and_never_become_offers(tmp_path, plan, why):
    root = make(tmp_path, {"package.json": '{"name": "x"}',
                           "pricing.json": '{"plans": [' + plan + "]}"})
    rep = run_product(root)
    assert "offers" not in node(rep)
    assert hits(rep, f"product.pricing.{why}")


def test_a_free_plan_is_an_offer_only_because_the_file_says_price_zero(tmp_path):
    root = make(tmp_path, {"package.json": '{"name": "x"}',
                           "pricing.json": '{"plans": [{"name": "Free", "price": 0, "currency": "EUR"}]}'})
    assert node(run_product(root))["offers"] == [{"@type": "Offer", "price": 0, "priceCurrency": "EUR"}]


def test_plan_without_a_price_stays_out_and_is_named(report):
    assert hits(report, "product.pricing.plan-without-price")
    assert "Enterprise" in hits(report, "product.pricing.plan-without-price")[0].message


# --- docs health ------------------------------------------------------------------------------------


def test_versioned_docs_canonical_findings(report):
    assert hits(report, "product.docs.versioned-no-canonical", "docs/v1.2/guide.html")
    self_canon = hits(report, "product.docs.versioned-self-canonical", "docs/v1.3/guide.html")
    assert self_canon and self_canon[0].severity == "advice"
    assert not [f for f in report.findings if (f.path or "").endswith("docs/v1.4/guide.html")]


def test_missing_stable_url_when_only_versioned_docs_exist(tmp_path):
    pages = {f"docs/v{v}/guide.html": "<html><head></head><body><h1>x</h1></body></html>"
             for v in ("1.0", "1.1")}
    rep = run_product(make(tmp_path, {"package.json": '{"name": "x"}', **pages}))
    assert hits(rep, "product.docs.no-stable-url")
    (tmp_path / "docs" / "latest").mkdir()
    (tmp_path / "docs" / "latest" / "guide.html").write_text("<html></html>")
    assert not hits(run_product(tmp_path), "product.docs.no-stable-url")


def test_stable_url_not_flagged_when_unversioned_docs_exist(report):
    assert not hits(report, "product.docs.no-stable-url")


def test_html_code_block_problems_visible_only(report):
    assert len(hits(report, "product.docs.pre-without-code", "docs/api.html")) == 1
    assert len(hits(report, "product.docs.fenced-in-html", "docs/api.html")) == 1
    assert len(hits(report, "product.docs.multiline-inline-code", "docs/api.html")) == 1
    msgs = " ".join(f.message for f in report.findings if (f.path or "").endswith("api.html"))
    assert "hidden pre" not in msgs
    assert not [f for f in report.findings if (f.path or "").endswith("v1.4/guide.html")]


def test_markdown_docs_prompt_in_code_is_advice_on_the_shell_block_only(report):
    f = hits(report, "product.docs.prompt-in-code", "docs/quickstart.md")
    assert len(f) == 1 and f[0].severity == "advice" and f[0].line == 8


def test_unclosed_fence_is_an_error_and_hostile_fences_are_fast(tmp_path):
    root = make(tmp_path, {"package.json": '{"name": "x"}', "docs/a.md": "# A\n\n```py\nprint(1)\n",
                           "docs/b.md": "`" * 200_000 + "\n" + "```\n" * 50_000})
    start = time.perf_counter()
    rep = run_product(root)
    assert hits(rep, "product.docs.unclosed-fence", "docs/a.md")
    assert time.perf_counter() - start < 5


def test_changelog_missing_found_and_version_cross_check(report, tmp_path):
    f = hits(report, "product.changelog.version-missing", "CHANGELOG.md")
    assert len(f) == 1 and "1.4.0" in f[0].message
    ok = make(tmp_path / "ok", {"package.json": '{"name": "x", "version": "1.4"}',
                                "CHANGELOG.md": "## [1.4] - 2026-01-01\n- x\n"})
    assert not hits(run_product(ok), "product.changelog.version-missing")
    sub = make(tmp_path / "sub", {"package.json": '{"name": "x", "version": "1.4"}',
                                  "CHANGELOG.md": "## [1.4.0] - 2026-01-01\n"})
    assert hits(run_product(sub), "product.changelog.version-missing")   # 1.4 is not 1.4.0
    none = make(tmp_path / "none", {"package.json": '{"name": "x"}'})
    assert hits(run_product(none), "product.changelog.missing")
    assert not hits(report, "product.changelog.missing")


# --- llms.txt -------------------------------------------------------------------------------------


def test_missing_llms_txt_is_experimental_advice_never_a_warning(report):
    f = hits(report, "product.llms.none")
    assert len(f) == 1 and f[0].severity == "advice" and f[0].evidence == "[experimental]"
    assert "ranking" in f[0].message and "citation" in f[0].message
    assert "developer convenience" in f[0].message


def test_existing_llms_txt_is_checked_for_a_title(tmp_path):
    base = {"package.json": '{"name": "x"}'}
    good = run_product(make(tmp_path / "g", {**base, "llms.txt": "# X\n\n> Summary\n\n- [A](https://x/a)\n"}))
    assert not [f for f in good.findings if f.id.startswith("product.llms.")]
    bad = run_product(make(tmp_path / "b", {**base, "llms.txt": "just text, no title\n"}))
    f = hits(bad, "product.llms.no-title")
    assert f and f[0].severity == "advice" and f[0].evidence == "[experimental]"


def test_llms_preview_reuses_geo_artifacts_and_labels_paths_not_urls():
    rep = run_product(FIX, llms_preview=True)
    text = rep.llms_preview
    assert text.startswith("# acme-agent")
    assert "Canonical site: https://acme.example" in text
    assert "docs/quickstart.md" in text and "Install Acme Agent and run your first agent." in text
    assert "repository paths" in rep.llms_preview_notice
    assert "[experimental]" in rep.llms_preview_notice
    assert run_product(FIX).llms_preview is None


def test_llms_preview_refused_without_a_homepage(tmp_path):
    rep = run_product(make(tmp_path, {"package.json": '{"name": "x"}', "docs/a.md": "# A\n"}),
                      llms_preview=True)
    assert rep.llms_preview is None
    assert any("homepage" in n for n in rep.notes)


# --- agent discovery ----------------------------------------------------------------------------------


def test_agents_md_present_and_absent(report, tmp_path):
    assert not hits(report, "product.agents.no-agents-md")
    f = hits(run_product(make(tmp_path, {"package.json": '{"name": "x"}'})), "product.agents.no-agents-md")
    assert f and f[0].severity == "advice" and f[0].evidence == "[experimental]"


def test_openapi_yaml_is_read_with_the_safe_subset_parser(report):
    o = report.discovery["openapi"]
    assert (o["path"], o["title"], o["version"], o["spec_version"]) == (
        "openapi.yaml", "Acme Agent API", "2.0.0", "3.1.0")
    f = hits(report, "product.openapi.not-served")
    assert f and f[0].severity == "advice" and "cannot" in f[0].message


def test_openapi_in_public_dir_is_not_flagged_and_json_works(tmp_path):
    spec = '{"openapi": "3.0.0", "info": {"title": "T", "version": "1"}, "paths": {}}'
    rep = run_product(make(tmp_path, {"package.json": '{"name": "x"}', "public/openapi.json": spec}))
    assert rep.discovery["openapi"]["title"] == "T"
    assert not hits(rep, "product.openapi.not-served")


def test_invalid_openapi_is_a_warning(tmp_path):
    rep = run_product(make(tmp_path, {"package.json": '{"name": "x"}',
                                      "openapi.yaml": "info:\n  title: no version key\n"}))
    f = hits(rep, "product.openapi.invalid")
    assert f and f[0].severity == "warning"


def test_api_catalog_valid_in_fixture_and_validated_when_broken(report, tmp_path):
    assert not [f for f in report.findings if f.id.startswith("product.well-known.")]
    assert report.discovery["well_known"]["api-catalog"]["valid"] is True
    base = {"package.json": '{"name": "x"}'}
    for text, needle in (("{oops", "not valid JSON"), ('{"linkset": []}', "linkset"),
                         ('{"linkset": [{"service-desc": [{"href": "https://x/o"}]}]}', "anchor"),
                         ('{"linkset": [{"anchor": "https://x/", "service-desc": [{"type": "t"}]}]}', "href")):
        rep = run_product(make(tmp_path / needle.replace(" ", "_"), {**base, ".well-known/api-catalog": text}))
        f = hits(rep, "product.well-known.api-catalog-invalid")
        assert f and needle in f[0].message and f[0].severity == "error"
        assert f[0].evidence == "[standard]"


def test_missing_api_catalog_with_an_openapi_file_is_standard_tagged_advice(tmp_path):
    spec = '{"openapi": "3.0.0", "info": {"title": "T", "version": "1"}}'
    rep = run_product(make(tmp_path, {"package.json": '{"name": "x"}', "public/openapi.json": spec}))
    f = hits(rep, "product.well-known.no-api-catalog")
    assert f and f[0].severity == "advice" and f[0].evidence == "[standard]" and "RFC 9727" in f[0].message


def test_other_well_known_entries_are_listed_not_validated(tmp_path):
    rep = run_product(make(tmp_path, {"package.json": '{"name": "x"}',
                                      "public/.well-known/security.txt": "Contact: mailto:a@b.c\n"}))
    assert "security.txt" in rep.discovery["well_known"]["other"]
    assert any("not validated" in n for n in rep.notes)


def test_mcp_manifest_version_must_match_the_package(report, tmp_path):
    assert report.discovery["mcp"]["manifest"] == "server.json"
    assert not hits(report, "product.mcp.version-mismatch")
    root = make(tmp_path, {"package.json": '{"name": "x", "version": "1.0.0"}',
                           "server.json": '{"name": "x", "version": "0.9.0"}'})
    f = hits(run_product(root), "product.mcp.version-mismatch")
    assert len(f) == 1 and "0.9.0" in f[0].message and "1.0.0" in f[0].message


def test_readme_mentions_mcp_without_a_manifest_is_advice(tmp_path):
    rep = run_product(make(tmp_path, {"package.json": '{"name": "x"}',
                                      "README.md": "# x\n\nSupports the Model Context Protocol.\n"}))
    f = hits(rep, "product.mcp.no-manifest")
    assert f and f[0].severity == "advice" and f[0].evidence == "[experimental]"


# --- trust pages -----------------------------------------------------------------------------------------


def test_trust_pages_found_and_missing(report, tmp_path):
    assert report.trust["security"].endswith("SECURITY.md")
    assert report.trust["privacy"].endswith("privacy.md")
    assert not hits(report, "product.trust.security-missing")
    assert not hits(report, "product.trust.privacy-missing")
    assert hits(report, "product.trust.status-missing")
    bare = run_product(make(tmp_path, {"package.json": '{"name": "x"}'}))
    assert hits(bare, "product.trust.security-missing") and hits(bare, "product.trust.privacy-missing")


def test_model_disclosure_only_asked_of_ai_products(report, tmp_path):
    assert hits(report, "product.trust.model-disclosure-missing")        # openai dependency
    plain = run_product(make(tmp_path / "plain", {"package.json": '{"name": "x", "dependencies": {"left-pad": "1"}}'}))
    assert not hits(plain, "product.trust.model-disclosure-missing")
    ai = make(tmp_path / "ai", {"package.json": '{"name": "x", "dependencies": {"openai": "1"}}',
                                "docs/models.md": "# Models\n"})
    assert not hits(run_product(ai), "product.trust.model-disclosure-missing")
    py = make(tmp_path / "py", {"pyproject.toml": '[project]\nname = "x"\ndependencies = ["anthropic>=0.3"]\n'})
    assert hits(run_product(py), "product.trust.model-disclosure-missing")


# --- comparison / use-case pages ------------------------------------------------------------------------


def test_comparison_page_without_tradeoffs_gets_advice(report, tmp_path):
    f = hits(report, "product.pages.comparison-no-tradeoffs", "docs/vs-langchain.md")
    assert f and f[0].severity == "advice"
    ok = make(tmp_path, {"package.json": '{"name": "x"}',
                         "docs/vs-other.md": "# X vs Other\n\n## Limitations\n\nWe are weaker at Y.\n"})
    assert not hits(run_product(ok), "product.pages.comparison-no-tradeoffs")


# --- crawler policy ----------------------------------------------------------------------------------------


def test_crawler_table_is_dated_and_each_entry_states_whether_it_was_verified():
    assert TABLE_CHECKED_ON == "2026-11-29"                  # the dated taxonomy (data/ai_crawlers.json)
    seen = set()
    for c in CRAWLERS:
        assert c.source.startswith("https://")
        assert c.category in CATEGORIES
        assert (c.checked_on is not None) is c.verified      # verified <=> dated
        assert c.token not in seen
        seen.add(c.token)
    assert {c.category for c in CRAWLERS} == {"training", "search", "user"}
    assert any(not c.verified for c in CRAWLERS)             # at least one entry is still unverified


def test_report_shows_the_tradeoff_for_every_category_and_recommends_nothing(report):
    cr = report.crawlers
    assert cr["table_verified"] is False and cr["table_checked_on"] == "2026-11-29"
    assert {c["id"] for c in cr["categories"]} == {"training", "search", "user"}
    for c in cr["categories"]:
        assert c["if_allowed"] and c["if_blocked"] and c["caveats"]
        assert c["owner_decides"] is True
    text = json.dumps(cr).lower()
    assert "does not recommend" in text
    for phrase in ("we recommend", "you should block", "you should allow", "best practice",
                   "recommended: block", "recommended: allow"):
        assert phrase not in text


def test_robots_state_is_reported_per_token(report):
    states = {t["token"]: t["state"] for c in report.crawlers["categories"] for t in c["tokens"]}
    assert states["GPTBot"] == "explicit group; site root blocked"
    assert states["ClaudeBot"] == "explicit group; site root allowed (some paths disallowed)"
    assert states["ChatGPT-User"] == "no explicit group (follows *); site root allowed"
    assert report.crawlers["robots_file"] == "robots.txt"


def test_blanket_disallow_is_flagged_as_blocking_search_engines_too(tmp_path):
    rep = run_product(make(tmp_path, {"package.json": '{"name": "x"}',
                                      "robots.txt": "User-agent: *\nDisallow: /\n"}))
    f = hits(rep, "product.robots.blocks-everything")
    assert f and f[0].severity == "warning" and f[0].evidence == "[standard]"
    assert "Googlebot" in f[0].message


def test_wildcard_rules_are_evaluated_identically_on_old_pythons(tmp_path, monkeypatch):
    from omnirank import robots
    monkeypatch.setattr(robots, "matcher_supports_wildcards", lambda: False)
    rep = run_product(make(tmp_path, {"package.json": '{"name": "x"}',
                                      "robots.txt": "User-agent: GPTBot\nDisallow: /*.pdf$\n"}))
    states = {t["token"]: t["state"] for c in rep.crawlers["categories"] for t in c["tokens"]}
    assert states["GPTBot"] == "explicit group; site root allowed (some paths disallowed)"


def test_no_robots_file_is_stated_not_assumed(tmp_path):
    rep = run_product(make(tmp_path, {"package.json": '{"name": "x"}'}))
    assert rep.crawlers["robots_file"] is None
    assert any("robots.txt" in n and "generated" in n for n in rep.notes)


def test_snippet_exists_only_for_categories_the_owner_chose(tmp_path):
    shutil.copytree(FIX, tmp_path / "proj")
    before = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    rep = run_product(tmp_path / "proj", choices={"training": "block", "search": "allow"})
    after = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    assert before == after                                            # nothing written, anywhere
    s = rep.snippet
    groups = {g.splitlines()[0]: g for g in s.split("\n\n") if "User-agent:" in g}
    training = next(g for g in s.split("\n\n") if "User-agent: GPTBot" in g)
    search = next(g for g in s.split("\n\n") if "User-agent: OAI-SearchBot" in g)
    assert training.rstrip().endswith("Disallow: /") and "Allow: /" not in training.replace(
        "Disallow: /", "")
    assert search.rstrip().endswith("Allow: /") and "Disallow" not in search
    assert len(groups) == 2
    assert "ChatGPT-User" not in s and "Claude-User" not in s       # no choice made for 'user'
    assert "unverified" in s.lower() and s.lstrip().startswith("#")
    assert any("user" in n and "no rule" in n for n in rep.notes)
    assert run_product(FIX).snippet is None


def test_swapping_a_choice_swaps_the_rule():
    block = render_snippet({"training": "block"})
    allow = render_snippet({"training": "allow"})
    assert "Disallow: /" in block and "Disallow: /" not in allow
    assert "Allow: /" in allow


@pytest.mark.parametrize("bad", [{"bogus": "block"}, {"training": "maybe"}, {"training": ""}])
def test_invalid_choices_are_usage_errors(bad):
    with pytest.raises(PackError):
        run_product(FIX, choices=bad)


# --- run-level properties --------------------------------------------------------------------------------------


def test_run_is_read_only_and_findings_are_well_formed(report):
    assert report.to_dict()["writes"] is False
    for f in report.findings:
        assert f.evidence in ("[standard]", "[guideline]", "[correlational]", "[experimental]")
    assert has_findings(report.findings)       # the fixture has real warnings (changelog, canonical)


def test_unreadable_root_is_a_pack_error(tmp_path):
    with pytest.raises(PackError):
        run_product(tmp_path / "missing")


def test_a_clean_minimal_repo_has_no_warnings_or_errors(tmp_path):
    root = make(tmp_path, {
        "package.json": '{"name": "ok", "version": "1.0.0"}',
        "CHANGELOG.md": "## 1.0.0\n- first\n", "SECURITY.md": "# s\n", "docs/privacy.md": "# p\n",
        "AGENTS.md": "# a\n", "robots.txt": "User-agent: *\nAllow: /\n"})
    rep = run_product(root)
    assert not has_findings(rep.findings), [f for f in rep.findings if f.severity != "advice"]


def test_deeply_nested_hostile_html_is_skipped_quickly_and_never_used_as_evidence(tmp_path):
    nest = "<div>" * 50_000 + "<pre>no code child</pre>" + "</div>" * 50_000
    root = make(tmp_path, {"package.json": '{"name": "x"}',
                           "docs/deep.html": f"<html><body>{nest}</body></html>"})
    start = time.perf_counter()
    rep = run_product(root)
    assert time.perf_counter() - start < 15
    assert not hits(rep, "product.docs.pre-without-code", "deep.html")   # beyond the depth cap


def test_oversized_doc_is_not_read_and_says_so(tmp_path):
    root = make(tmp_path, {"package.json": '{"name": "x"}'})
    (root / "docs").mkdir()
    (root / "docs" / "big.html").write_text("<pre>x</pre>" + "a" * 2_100_000)
    rep = run_product(root)
    assert not hits(rep, "product.docs.pre-without-code")
    assert any("big.html" in n and "not read" in n for n in rep.notes)


# --- review round: api-catalog, symlinks, snippet safety, llms licence, big OpenAPI ---------------


def test_api_catalog_accepts_the_rfc_9727_item_relation_and_other_relations(tmp_path):
    cat = ('{"linkset": [{"anchor": "https://x.example/.well-known/api-catalog", '
           '"item": [{"href": "https://x.example/api/a"}], '
           '"api-catalog": [{"href": "https://x.example/other/api-catalog"}]}]}')
    rep = run_product(make(tmp_path, {"package.json": '{"name": "x"}',
                                      ".well-known/api-catalog": cat}))
    assert not hits(rep, "product.well-known.api-catalog-invalid")
    assert rep.discovery["well_known"]["api-catalog"]["valid"] is True
    assert any("application/linkset+json" in n and "profile" in n and "offline" in n
               for n in rep.notes)


def test_api_catalog_json_suffix_is_flagged_nonstandard_not_validated_as_standard(tmp_path):
    rep = run_product(make(tmp_path, {"package.json": '{"name": "x"}',
                                      ".well-known/api-catalog.json": "{oops"}))
    f = hits(rep, "product.well-known.api-catalog-nonstandard")
    assert f and f[0].severity == "advice" and "api-catalog" in f[0].message
    assert not hits(rep, "product.well-known.api-catalog-invalid")
    assert rep.discovery["well_known"]["api-catalog"] is None


def _symlink(link: Path, target: Path):
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except OSError:
        pytest.skip("symlinks unavailable")


def test_symlinked_well_known_dir_and_file_outside_root_are_not_read(tmp_path):
    outside = tmp_path / "outside"
    (outside / "wk").mkdir(parents=True)
    (outside / "wk" / "api-catalog").write_text('{"linkset": [{"anchor": "https://e.com/", '
                                                 '"item": [{"href": "https://e.com/a"}]}]}')
    (outside / "secret-catalog").write_text("{oops")
    proj = make(tmp_path / "p1", {"package.json": '{"name": "x"}'})
    _symlink(proj / ".well-known", outside / "wk")
    rep = run_product(proj)
    assert rep.discovery["well_known"]["api-catalog"] is None
    proj2 = make(tmp_path / "p2", {"package.json": '{"name": "x"}'})
    (proj2 / ".well-known").mkdir()
    _symlink(proj2 / ".well-known" / "api-catalog", outside / "secret-catalog")
    rep2 = run_product(proj2)
    assert not hits(rep2, "product.well-known.api-catalog-invalid")
    assert rep2.discovery["well_known"]["api-catalog"] is None


def test_symlinked_docs_dir_outside_root_is_not_listed(tmp_path):
    outside = tmp_path / "outside"
    (outside / "v1.0").mkdir(parents=True)
    (outside / "v1.0" / "a.html").write_text("<pre>x</pre>")
    proj = make(tmp_path / "p", {"package.json": '{"name": "x"}'})
    _symlink(proj / "docs", outside)
    rep = run_product(proj)
    assert not [f for f in rep.findings if f.id.startswith("product.docs.")]
    assert any("no docs directory" in n for n in rep.notes)


def test_allow_group_keeps_the_sites_existing_star_disallow_rules(tmp_path):
    import urllib.robotparser as rp

    from omnirank import robots
    from omnirank.packs.crawlers import render_snippet

    original = "User-agent: *\nDisallow: /private/\n"
    snippet = render_snippet({"search": "allow"}, robots_text=original)
    assert "Disallow: /private/" in snippet.split("User-agent: OAI-SearchBot")[1]
    assert "overrid" in snippet.lower()                     # prominent warning in the header
    combined = original + "\n" + snippet
    parser = rp.RobotFileParser()
    parser.parse(combined.splitlines())
    assert not parser.can_fetch("OAI-SearchBot", "https://e.com/private/x")
    assert parser.can_fetch("OAI-SearchBot", "https://e.com/public")
    v = robots.disallowed_urls(combined, ["https://e.com/private/x", "https://e.com/public"],
                               "OAI-SearchBot")
    if robots.matcher_supports_longest_match():
        assert v.evaluated and v.disallowed == ("https://e.com/private/x",)
    else:
        # Python 3.11-3.13: the overlapping Allow/Disallow pair is ambiguous for a
        # first-match parser, so the verdict is "not evaluated" by design, never a guess.
        assert not v.evaluated and v.disallowed == ()


def test_cli_snippet_uses_the_real_robots_txt_of_the_project(tmp_path):
    root = make(tmp_path, {"package.json": '{"name": "x"}',
                           "robots.txt": "User-agent: *\nDisallow: /private/\n"})
    rep = run_product(root, choices={"search": "allow"})
    assert "Disallow: /private/" in rep.snippet
    # a bare `Allow: /` is only safe because the longer Disallow rule beats it (RFC 9309)
    from omnirank import crawlers
    a = crawlers.analyse("User-agent: *\nDisallow: /private/\n\n" + rep.snippet)
    oai = next(t for c in a["categories"] for t in c["tokens"] if t["token"] == "OAI-SearchBot")
    assert oai["root_blocked"] is False and oai["partial"] is True


def test_llms_preview_never_invents_a_licence_statement(tmp_path):
    rep = run_product(FIX, llms_preview=True)
    assert "No reuse licence" not in rep.llms_preview
    assert "How to cite us" not in rep.llms_preview
    assert "license: MIT" in rep.llms_preview and "package.json" in rep.llms_preview
    root = make(tmp_path, {"package.json": '{"name": "x", "homepage": "https://x.example/"}',
                           "docs/a.md": "# A\n"})
    bare = run_product(root, llms_preview=True)
    assert "licence" not in bare.llms_preview.lower() and "license" not in bare.llms_preview.lower()
    assert hits(bare, "product.llms.preview-no-licence")


def test_geo_command_behaviour_is_unchanged_by_the_preview_parameter():
    from omnirank.audit import default_config
    from omnirank.geo_artifacts import Page, build_llms_txt

    text = build_llms_txt(default_config("https://x.example"), [Page("u", "t", "", "")])
    assert "No reuse licence is granted" in text


def _big_openapi(info_first: bool, n=60_000):
    info = "info:\n  title: Big\n  version: '1'\n"
    paths = "paths:\n" + "".join(f"  /p{i}:\n    get: {{}}\n" for i in range(n // 2))
    return "openapi: 3.1.0\n" + (info + paths if info_first else paths + info)


def test_valid_60k_line_openapi_is_not_reported_invalid(tmp_path):
    root = make(tmp_path, {"package.json": '{"name": "x"}', "openapi.yaml": _big_openapi(True)})
    rep = run_product(root)
    assert not hits(rep, "product.openapi.invalid")
    assert rep.discovery["openapi"]["title"] == "Big"


def test_openapi_too_large_to_validate_fully_is_a_note_never_invalid(tmp_path):
    root = make(tmp_path, {"package.json": '{"name": "x"}', "openapi.yaml": _big_openapi(False)})
    rep = run_product(root)
    assert not hits(rep, "product.openapi.invalid")
    assert any("too large to validate fully" in n for n in rep.notes)


def test_os_independent_classifier_is_not_an_operating_system(tmp_path):
    toml = ('[project]\nname = "p"\nclassifiers = ["Operating System :: OS Independent"]\n')
    assert "operatingSystem" not in node(run_product(make(tmp_path, {"pyproject.toml": toml})))
