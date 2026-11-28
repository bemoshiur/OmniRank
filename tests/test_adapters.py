"""Framework adapters (HTML, Next.js App Router, Astro) and their path through
`omnirank apply`'s engine.

Every end-to-end test copies a fixture site from tests/fixtures/sites/ into a
real git repository under tmp_path and runs plan -> decide -> write -> undo ->
plan -> write through the SAME engine `omnirank apply --write` uses, so the
engine's guarantees (hash checks, journal, undo, idempotency, deny-list) are
exercised on adapter-written files, not assumed.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from omnirank import adapters as A
from omnirank import cli
from omnirank.adapters.base import Context, Edit, parse_js_string
from omnirank.adapters.nextjs import NextAdapter
from omnirank.apply import engine, journal
from omnirank.fixes.base import FixOutcome, unified_diff
from omnirank.framework import Detection
from omnirank.locator import Location, blast_radius, locate
from omnirank.report import Finding, Report
from omnirank.schema import Fact, generate

from tests.test_apply_engine import git_repo, snapshot

SITES = Path(__file__).parent / "fixtures" / "sites"
SITE = "https://x.example"

ORG = {"@context": "https://schema.org", "@type": "Organization",
       "name": "Acme <Widgets>", "url": f"{SITE}/"}


def site(tmp_path: Path, name: str) -> Path:
    """A git repository holding a fresh copy of fixture site `name`."""
    files = {}
    for path in sorted((SITES / name).rglob("*")):
        if path.is_file():
            files[path.relative_to(SITES / name).as_posix()] = path.read_bytes()
    return git_repo(tmp_path / name, files)


def every_edit() -> list[Edit]:
    return [A.set_title("Acme — widgets"), A.set_description("We make widgets & gadgets."),
            A.set_canonical(f"{SITE}/"), A.set_og("og:title", "Acme"),
            A.set_robots("index, follow"), A.set_lang("en"), A.inject_jsonld(ORG)]


def apply_edits(root: Path, url: str, edits: list[Edit], **kw) -> engine.Decision:
    _, candidates = engine.plan_edits(root, url, edits)
    return engine.decide(root, candidates, **kw)


def round_trip(root: Path, url: str, edits: list[Edit]) -> dict[str, bytes]:
    """apply -> idempotent re-plan -> undo -> apply again; returns the written tree."""
    original = snapshot(root)
    first = apply_edits(root, url, edits)
    assert first.changes, [s.reason for s in first.skipped]
    result = engine.write(root, first.changes, site=SITE)
    written = {k: v for k, v in snapshot(root).items() if not k.startswith(".omnirank")
               and k != ".gitignore"}

    again = apply_edits(root, url, edits)
    assert again.changes == [], "a second plan must find nothing to write"
    assert all(s.reason == engine.UP_TO_DATE or not s.blocked for s in again.skipped)

    engine.undo(root, last=True)
    restored = {k: v for k, v in snapshot(root).items() if not k.startswith(".omnirank")
                and k != ".gitignore"}
    assert restored == {k: v for k, v in original.items() if k != ".gitignore"}

    third = apply_edits(root, url, edits)
    assert [c.after for c in third.changes] == [c.after for c in first.changes]
    engine.write(root, third.changes, site=SITE)
    assert {k: v for k, v in snapshot(root).items() if not k.startswith(".omnirank")
            and k != ".gitignore"} == written
    data = journal.load(root, result.journal_id)
    assert data["status"] == "undone"
    return written


# --- edits: validation ---------------------------------------------------------------


@pytest.mark.parametrize("make", [
    lambda: A.set_title("  "), lambda: A.set_canonical("/relative"),
    lambda: A.set_og("og:nope", "x"), lambda: A.set_og("og:url", "not a url"),
    lambda: A.set_lang("english language"), lambda: A.set_description("a\x00b"),
    lambda: A.inject_jsonld({"@type": "Thing"}),
    lambda: A.inject_jsonld({"@context": "https://schema.org", "@graph": []}),
    lambda: A.inject_jsonld({"@context": "https://schema.org", "@graph": [{"name": "x"}]}),
])
def test_invalid_edits_are_rejected_up_front(make):
    with pytest.raises(ValueError):
        make()


def test_js_string_round_trip_including_bengali_and_escapes():
    for value in ("plain", "বাংলা \"quoted\" 'single'", "a\\b\nc", " "):
        for quote in ('"', "'"):
            assert parse_js_string(A.base.js_string(value, quote)) == value
    assert parse_js_string("`with ${x}`") is None
    assert parse_js_string('"\\u09AC\\x41"') == "বA"


# --- adapter choice --------------------------------------------------------------------


@pytest.mark.parametrize("framework", ["nuxt", "sveltekit", "eleventy", "wordpress",
                                       "next-pages-router", "unknown"])
def test_an_unsupported_framework_is_skipped_with_a_reason(tmp_path, framework):
    (tmp_path / "index.html").write_text("<html><head></head></html>")
    planned = A.plan(tmp_path, f"{SITE}/", [A.set_title("T")],
                     detection=Detection(framework, "high", ("marker",)))
    assert planned.adapter is None and planned.diff == ""
    assert "no adapter for framework" in planned.reason
    assert planned.refused and "nothing is guessed" in planned.refused[0][1]


def test_adapter_choice_comes_from_detection(tmp_path):
    assert A.for_detection(Detection("static", "high", ())).name == "html"
    assert A.for_detection(Detection("next-app-router", "high", ())).name == "nextjs"
    assert A.for_detection(Detection("astro", "high", ())).name == "astro"


# --- HTML adapter ---------------------------------------------------------------------------


def test_html_inserts_then_replaces_never_duplicates(tmp_path):
    root = site(tmp_path, "html")
    planned = A.plan(root, f"{SITE}/", every_edit())
    after = planned.after
    assert planned.refused == []
    assert '<html lang="en">' in after
    assert "<title>Acme — widgets</title>" in after
    assert 'content="We make widgets &amp; gadgets."' in after
    assert "decoy in a comment" in after          # the commented-out tag is untouched
    assert after.count('name="description"') == 2  # decoy + the one real tag
    assert '"name": "Acme \\u003cWidgets>"' in after   # `<` never reaches the HTML
    (root / "index.html").write_text(after, encoding="utf-8")
    assert A.plan(root, f"{SITE}/", every_edit()).diff == ""

    changed = A.plan(root, f"{SITE}/", [A.set_title("New"), A.inject_jsonld(
        {**ORG, "name": "Acme Ltd"})])
    assert changed.after.count("<title>") == 1
    assert changed.after.count("application/ld+json") == 1
    assert "Acme Ltd" in changed.after


def test_html_refuses_two_candidate_tags_but_makes_the_other_edits(tmp_path):
    root = site(tmp_path, "html")
    planned = A.plan(root, f"{SITE}/twice/", [A.set_description("x"), A.set_title("T2")])
    assert [e.kind for e, _ in planned.refused] == ["description"]
    assert "2 <meta name=description> tags" in planned.refused[0][1]
    assert "<title>T2</title>" in planned.after


def test_html_refuses_when_an_existing_jsonld_block_does_not_parse(tmp_path):
    (tmp_path / "index.html").write_text(
        '<html><head><script type="application/ld+json">{oops</script></head></html>')
    planned = A.plan(tmp_path, f"{SITE}/", [A.inject_jsonld(ORG)],
                     detection=Detection("static", "high", ("index.html",)))
    assert "does not parse" in planned.refused[0][1]


def test_html_one_line_head_is_spliced_inline(tmp_path):
    (tmp_path / "index.html").write_text(
        "<!doctype html><html><head><title>A</title></head><body></body></html>")
    planned = A.plan(tmp_path, f"{SITE}/", [A.set_canonical(f"{SITE}/")],
                     detection=Detection("static", "high", ("index.html",)))
    assert planned.after.startswith("<!doctype html><html><head><title>A</title>"
                                    f'<link rel="canonical" href="{SITE}/"></head>')


def schema_graph() -> dict:
    result = generate("WebPage", {
        "site.name": Fact("Acme", "config:site.name"),
        "site.url": Fact(f"{SITE}/", "config:site.url"),
        "page.url": Fact(f"{SITE}/", "input:page-url"),
        "page.name": Fact("Acme", "html:title")})
    assert result.jsonld["@graph"]
    return result.jsonld


def test_jsonld_from_the_schema_generator_is_injected_and_replaced(tmp_path):
    graph = schema_graph()
    root = site(tmp_path, "html")
    planned = A.plan(root, f"{SITE}/", [A.inject_jsonld(graph)])
    assert planned.refused == []
    body = planned.after.split('<script type="application/ld+json">')[1].split("</script>")[0]
    assert json.loads(body) == graph
    (root / "index.html").write_text(planned.after)
    assert A.plan(root, f"{SITE}/", [A.inject_jsonld(graph)]).diff == ""
    graph["@graph"][0]["name"] = "Acme Ltd"
    again = A.plan(root, f"{SITE}/", [A.inject_jsonld(graph)])
    assert again.after.count("application/ld+json") == 1 and "Acme Ltd" in again.after


def test_an_empty_schema_graph_is_never_injected():
    with pytest.raises(ValueError, match="nothing sourced"):
        A.inject_jsonld(generate("Organization", {}).jsonld)


def test_a_block_holding_extra_nodes_is_not_replaced(tmp_path):
    (tmp_path / "index.html").write_text(
        '<html><head><script type="application/ld+json">' + json.dumps(
            {"@context": "https://schema.org", "@graph": [
                {"@type": "Organization", "name": "A"}, {"@type": "Event", "name": "E"}]})
        + "</script></head></html>")
    planned = A.plan(tmp_path, f"{SITE}/", [A.inject_jsonld(ORG)],
                     detection=Detection("static", "high", ("index.html",)))
    assert "would drop those" in planned.refused[0][1]


def test_html_round_trip_through_the_engine(tmp_path):
    root = site(tmp_path, "html")
    written = round_trip(root, f"{SITE}/", every_edit())
    assert b"Acme \\u003cWidgets>" in written["index.html"]


def test_html_bengali_crlf_round_trip_keeps_bytes_outside_the_edit(tmp_path):
    root = site(tmp_path, "html")
    before = (root / "bn/index.html").read_bytes()
    written = round_trip(root, f"{SITE}/bn/", [A.set_title("নতুন শিরোনাম"),
                                               A.set_description("নতুন বিবরণ — পরীক্ষা")])
    after = written["bn/index.html"]
    assert after.count(b"\r\n") == before.count(b"\r\n") and b"\n" not in after.replace(
        b"\r\n", b"")
    assert "নতুন শিরোনাম".encode() in after and "স্বাগতম".encode() in after


# --- Next.js adapter --------------------------------------------------------------------------


def test_next_edits_the_metadata_object_in_place(tmp_path):
    root = site(tmp_path, "nextjs")
    planned = A.plan(root, f"{SITE}/", [A.set_description("New description"),
                                        A.set_og("og:title", "Acme home"),
                                        A.set_robots("noindex")])
    assert planned.refused == []
    assert planned.diff.count("\n-") == 2      # description and og title only
    assert 'description: "New description",' in planned.after
    assert '    title: "Acme home",' in planned.after
    assert '  robots: "noindex",\n};' in planned.after
    assert "// Shown in search results." in planned.after


def test_next_title_under_a_layout_template_is_written_absolute(tmp_path):
    root = site(tmp_path, "nextjs")
    planned = A.plan(root, f"{SITE}/", [A.set_title("Exactly this")])
    assert 'title: { absolute: "Exactly this" },' in planned.after


def test_next_title_without_a_template_stays_a_string(tmp_path):
    root = site(tmp_path, "nextjs")
    layout = root / "app/layout.tsx"
    layout.write_text(layout.read_text().replace(
        'title: { default: "Acme", template: "%s | Acme" },\n', ""))
    planned = A.plan(root, f"{SITE}/", [A.set_title("Plain")])
    assert '  title: "Plain",' in planned.after


def test_next_inserts_a_metadata_export_when_there_is_none(tmp_path):
    root = site(tmp_path, "nextjs")
    planned = A.plan(root, f"{SITE}/about", [A.set_description("About us"),
                                             A.set_canonical(f"{SITE}/about")])
    assert planned.after.startswith(
        'export const metadata = {\n  description: "About us",\n'
        f'  alternates: {{ canonical: "{SITE}/about" }},\n}};\n\nexport default')


@pytest.mark.parametrize(("page", "expected"), [
    ("live", "generateMetadata"),
    ("press", "not a simple object literal (a spread (...))"),
])
def test_next_refuses_computed_metadata_and_says_why(tmp_path, page, expected):
    root = site(tmp_path, "nextjs")
    planned = A.plan(root, f"{SITE}/{page}", [A.set_title("T")])
    assert planned.diff == ""
    assert expected in planned.refused[0][1]


@pytest.mark.parametrize("value", [
    "title: siteTitle,", "title: `Hi ${name}`,", "title: t(),", "[key]: 'x',", "title,",
])
def test_next_refuses_any_dynamic_value(tmp_path, value):
    root = site(tmp_path, "nextjs")
    page = root / "app/page.tsx"
    page.write_text(page.read_text().replace('  title: "Home",', f"  {value}"))
    planned = A.plan(root, f"{SITE}/", [A.set_description("x")])
    assert planned.diff == "" and "not a simple object literal" in planned.refused[0][1]


def test_next_refuses_to_shadow_a_layout_object(tmp_path):
    root = site(tmp_path, "nextjs")
    layout = root / "app/layout.tsx"
    layout.write_text(layout.read_text().replace(
        '  description: "Acme makes widgets.",\n',
        '  description: "Acme makes widgets.",\n  alternates: { languages: { bn: "/bn" } },\n'))
    planned = A.plan(root, f"{SITE}/", [A.set_canonical(f"{SITE}/")])
    assert planned.diff == ""
    assert "would replace the whole `alternates` object set by app/layout.tsx" in \
        planned.refused[0][1]


def test_next_refuses_lang_and_client_components(tmp_path):
    root = site(tmp_path, "nextjs")
    assert "root layout" in A.plan(root, f"{SITE}/", [A.set_lang("bn")]).refused[0][1]
    page = root / "app/about/page.tsx"
    page.write_text('"use client";\n\n' + page.read_text())
    assert "Client Component" in A.plan(root, f"{SITE}/about",
                                        [A.set_title("x")]).refused[0][1]


def test_next_jsonld_is_placed_replaced_and_never_duplicated(tmp_path):
    root = site(tmp_path, "nextjs")
    planned = A.plan(root, f"{SITE}/about", [A.inject_jsonld(ORG)])
    line = next(ln for ln in planned.after.splitlines() if "ld+json" in ln)
    assert line.startswith('      <script type="application/ld+json" '
                           "dangerouslySetInnerHTML={{ __html: ")
    literal = line.split("__html: ", 1)[1].rsplit(" }} />", 1)[0]
    assert json.loads(parse_js_string(literal)) == ORG
    (root / "app/about/page.tsx").write_text(planned.after)
    assert A.plan(root, f"{SITE}/about", [A.inject_jsonld(ORG)]).diff == ""
    again = A.plan(root, f"{SITE}/about", [A.inject_jsonld({**ORG, "name": "Acme Ltd"})])
    assert again.after.count("application/ld+json") == 1 and "Acme Ltd" in again.after


def test_next_refuses_jsonld_beside_a_computed_block(tmp_path):
    root = site(tmp_path, "nextjs")
    page = root / "app/about/page.tsx"
    page.write_text(page.read_text().replace(
        '    <main className="about">\n',
        '    <main className="about">\n      <script type="application/ld+json" '
        "dangerouslySetInnerHTML={{ __html: JSON.stringify(data) }} />\n"))
    assert "computed" in A.plan(root, f"{SITE}/about",
                                [A.inject_jsonld(ORG)]).refused[0][1]


def test_next_dynamic_route_is_never_written(tmp_path):
    root = site(tmp_path, "nextjs")
    planned = A.plan(root, f"{SITE}/blog/hello", [A.set_title("T")])
    assert planned.diff == "" and "routes" in planned.reason


def test_next_round_trip_through_the_engine(tmp_path):
    root = site(tmp_path, "nextjs")
    round_trip(root, f"{SITE}/", [A.set_title("Acme — widgets"),
                                  A.set_description("We make widgets & gadgets."),
                                  A.set_og("og:description", "Widgets"),
                                  A.inject_jsonld(schema_graph())])
    data = journal.load(root, journal.list_ids(root)[-1])
    assert data["files"][0]["adapter"] == "nextjs"
    assert data["files"][0]["path"] == "app/page.tsx"


def test_next_bengali_round_trip(tmp_path):
    root = site(tmp_path, "nextjs")
    written = round_trip(root, f"{SITE}/bn", [A.set_title("নতুন শিরোনাম"),
                                              A.set_description("নতুন বিবরণ")])
    text = written["app/bn/page.tsx"].decode("utf-8")
    assert 'title: { absolute: "নতুন শিরোনাম" },' in text
    assert "description: 'নতুন বিবরণ'," in text       # the file's own quote is kept


def test_next_generate_metadata_refusal_through_the_engine(tmp_path):
    root = site(tmp_path, "nextjs")
    decision = apply_edits(root, f"{SITE}/live", [A.set_title("T")])
    assert decision.changes == []
    assert "generateMetadata" in decision.skipped[0].reason


# --- Astro adapter ----------------------------------------------------------------------------


def test_astro_page_head_follows_a_single_use_const(tmp_path):
    root = site(tmp_path, "astro")
    planned = A.plan(root, f"{SITE}/", [A.set_title("Acme — widgets"),
                                        A.set_description("Widgets & more")])
    assert planned.refused == []
    assert 'const title = "Acme — widgets";' in planned.after
    assert "<title>{title}</title>" in planned.after
    assert '<meta name="description" content={"Widgets & more"} />' in planned.after


def test_astro_refuses_a_const_used_twice(tmp_path):
    root = site(tmp_path, "astro")
    page = root / "src/pages/index.astro"
    page.write_text(page.read_text().replace("<h1>Acme widgets</h1>", "<h1>{title}</h1>"))
    reason = A.plan(root, f"{SITE}/", [A.set_title("X")]).refused[0][1]
    assert "used 2 times" in reason


def test_astro_layout_props_are_set_on_the_page_not_the_layout(tmp_path):
    root = site(tmp_path, "astro")
    layout_before = (root / "src/layouts/Base.astro").read_bytes()
    planned = A.plan(root, f"{SITE}/about", [A.set_title("About Acme"),
                                             A.set_description("Who we are"),
                                             A.set_canonical(f"{SITE}/about")])
    assert '<Base description="Who we are" title="About Acme">' in planned.after
    assert [e.kind for e, _ in planned.refused] == ["canonical"]
    assert "does not render <link rel=canonical> from a prop" in planned.refused[0][1]
    assert (root / "src/layouts/Base.astro").read_bytes() == layout_before


def test_astro_refuses_a_computed_title(tmp_path):
    root = site(tmp_path, "astro")
    planned = A.plan(root, f"{SITE}/news", [A.set_title("News")])
    assert planned.diff == "" and "expression" in planned.refused[0][1]


def test_astro_round_trip_through_the_engine(tmp_path):
    root = site(tmp_path, "astro")
    written = round_trip(root, f"{SITE}/", every_edit())
    text = written["src/pages/index.astro"].decode()
    assert text.count("application/ld+json") == 1
    data = journal.load(root, journal.list_ids(root)[-1])
    assert data["files"][0]["adapter"] == "astro"


def test_astro_layout_page_round_trip(tmp_path):
    root = site(tmp_path, "astro")
    round_trip(root, f"{SITE}/about", [A.set_title("About Acme"), A.inject_jsonld(ORG)])


def test_astro_bengali_round_trip(tmp_path):
    root = site(tmp_path, "astro")
    written = round_trip(root, f"{SITE}/bn", [A.set_title("নতুন শিরোনাম"),
                                              A.set_description("নতুন বিবরণ")])
    text = written["src/pages/bn.astro"].decode()
    assert "<title>নতুন শিরোনাম</title>" in text and "{heading}" in text


# --- locator: Astro ---------------------------------------------------------------------------


ASTRO = Detection("astro", "high", ("astro.config.mjs",))


def test_astro_static_pages_are_located_exactly(tmp_path):
    root = site(tmp_path, "astro")
    assert locate(f"{SITE}/", detection=ASTRO, root=root).path == "src/pages/index.astro"
    found = locate(f"{SITE}/about/", detection=ASTRO, root=root)
    assert (found.path, found.confidence) == ("src/pages/about.astro", "exact")
    assert blast_radius(found, detection=ASTRO, root=root) == 1


def test_astro_ambiguous_dynamic_private_and_based_routes_are_not_located(tmp_path):
    root = site(tmp_path, "astro")
    (root / "src/pages/about").mkdir()
    (root / "src/pages/about/index.astro").write_text("<html></html>")
    assert locate(f"{SITE}/about", detection=ASTRO, root=root).path is None
    (root / "src/pages/[slug].astro").write_text("<html></html>")
    assert locate(f"{SITE}/anything", detection=ASTRO, root=root).path is None
    assert locate(f"{SITE}/_hidden", detection=ASTRO, root=root).path is None
    (root / "astro.config.mjs").write_text("export default { base: '/docs' };\n")
    assert locate(f"{SITE}/", detection=ASTRO, root=root).path is None


# --- the engine's rules for adapter-owned file types ------------------------------------------


def forged(root: Path, rel: str, after: str, *, adapter: str | None,
           confidence: str = "exact") -> engine.Candidate:
    before = (root / rel).read_bytes()
    out = FixOutcome(finding_id="edit.title", url=f"{SITE}/", fix_tier="mechanical",
                     applicability="safe", path=rel,
                     diff=unified_diff(rel, before.decode(), after), reason=None,
                     adapter=adapter)
    return engine.Candidate(None, Location(path=rel, confidence=confidence), out,
                            before, True)


def test_a_tsx_edit_without_an_adapter_is_refused(tmp_path):
    root = site(tmp_path, "nextjs")
    cand = forged(root, "app/page.tsx", "// x\n", adapter=None)
    decision = engine.decide(root, [cand])
    assert decision.changes == [] and "not an .html/.htm file" in decision.skipped[0].reason


def test_adapter_file_types_need_an_exact_location_even_with_allow_inferred(tmp_path):
    root = site(tmp_path, "nextjs")
    cand = forged(root, "app/page.tsx", "// x\n", adapter="nextjs", confidence="inferred")
    decision = engine.decide(root, [cand], allow_inferred=True)
    assert decision.changes == []
    assert "only when the locator found the file exactly" in decision.skipped[0].reason


@pytest.mark.parametrize("rel", [".env.production.tsx", "app/.env.js", "yarn.lock",
                                 "node_modules/x/page.tsx", "app/page.css"])
def test_the_deny_list_still_applies_to_adapter_files(tmp_path, rel):
    root = site(tmp_path, "nextjs")
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x\n")
    cand = forged(root, rel, "y\n", adapter="nextjs")
    decision = engine.decide(root, [cand], force=True)
    assert decision.changes == [] and decision.skipped[0].reason.startswith("refused:")


def test_a_dirty_adapter_file_is_skipped(tmp_path):
    root = site(tmp_path, "nextjs")
    page = root / "app/page.tsx"
    page.write_text(page.read_text() + "// local edit\n")
    decision = apply_edits(root, f"{SITE}/", [A.set_description("x")])
    assert decision.changes == [] and "uncommitted changes" in decision.skipped[0].reason


def test_undo_refuses_a_journal_naming_an_unknown_adapter(tmp_path):
    root = site(tmp_path, "nextjs")
    decision = apply_edits(root, f"{SITE}/", [A.set_description("x")])
    result = engine.write(root, decision.changes, site=SITE)
    data = journal.load(root, result.journal_id)
    data["files"][0]["adapter"] = "wordpress"
    journal.save(result.journal_path, data)
    with pytest.raises(engine.UndoRefused, match="unknown adapter"):
        engine.undo(root, last=True)


def test_a_hand_edit_after_apply_blocks_undo(tmp_path):
    root = site(tmp_path, "astro")
    decision = apply_edits(root, f"{SITE}/", [A.set_title("T")])
    engine.write(root, decision.changes, site=SITE)
    page = root / "src/pages/index.astro"
    page.write_text(page.read_text() + "\n")
    with pytest.raises(engine.UndoRefused, match="changed since apply wrote it"):
        engine.undo(root, last=True)


# --- `omnirank apply`: mechanical canonical fixes routed through adapters ---------------------


def missing(url: str) -> Finding:
    return Finding(id="seo.canonical.missing", severity="error", layer="seo", url=url,
                   gate="canonical", observed="no rel=canonical", expected="x", fix="x")


def mock_audit(monkeypatch, findings):
    def fake(config):
        report = Report(site=SITE, kind="audit")
        report.extend(findings)
        return report
    monkeypatch.setattr(cli, "audit_site", fake)


def run(argv, capsys):
    code = cli.main(argv)
    out = capsys.readouterr()
    return code, out.out, out.err


@pytest.mark.parametrize(("name", "url", "rel", "expect"), [
    ("nextjs", f"{SITE}/about", "app/about/page.tsx",
     f'alternates: {{ canonical: "{SITE}/about" }}'),
    ("astro", f"{SITE}/", "src/pages/index.astro",
     f'<link rel="canonical" href="{SITE}/" />'),
])
def test_apply_writes_a_canonical_through_the_adapter(tmp_path, monkeypatch, capsys,
                                                       name, url, rel, expect):
    root = site(tmp_path, name)
    mock_audit(monkeypatch, [missing(url)])
    code, out, _ = run(["apply", SITE, "--root", str(root), "--write"], capsys)
    assert code == 0, out
    assert f"wrote {rel}" in out
    assert expect in (root / rel).read_text()
    code, out, _ = run(["apply", SITE, "--root", str(root), "--write"], capsys)
    assert code == 0 and "Nothing to write" in out
    code, out, _ = run(["undo", "--last", "--root", str(root)], capsys)
    assert code == 0
    assert expect not in (root / rel).read_text()


def test_prescribe_output_is_unchanged_for_next_pages(tmp_path, monkeypatch, capsys):
    root = site(tmp_path, "nextjs")
    mock_audit(monkeypatch, [missing(f"{SITE}/about")])
    _, out, _ = run(["prescribe", SITE, "--root", str(root)], capsys)
    assert "metadataBase" in out and "alternates: {" not in out


def test_apply_refuses_canonical_missing_when_one_exists(tmp_path):
    root = site(tmp_path, "astro")
    page = root / "src/pages/index.astro"
    page.write_text(page.read_text().replace(
        "</head>", f'<link rel="canonical" href="{SITE}/" />\n  </head>'))
    detection = Detection("astro", "high", ("astro.config.mjs",))
    made = A.route_finding(missing(f"{SITE}/"), Location("src/pages/index.astro", None,
                                                         "exact"), root, [], detection)
    assert not made.fixed and "already declares a rel=canonical" in made.reason


def test_generate_metadata_reason_reaches_the_apply_skip_list(tmp_path, monkeypatch,
                                                              capsys):
    root = site(tmp_path, "nextjs")
    mock_audit(monkeypatch, [missing(f"{SITE}/live")])
    code, out, _ = run(["apply", SITE, "--root", str(root)], capsys)
    assert "generateMetadata" in out and code == 0


def test_next_adapter_describe_names_generate_metadata(tmp_path):
    root = site(tmp_path, "nextjs")
    text = (root / "app/live/page.tsx").read_text()
    assert "generateMetadata" in NextAdapter().describe(Context(root, "app/live/page.tsx"),
                                                        text)


def test_fixture_sites_are_untouched_by_the_suite():
    # Every test copies; nothing may write into tests/fixtures/sites itself.
    for path in SITES.rglob("*"):
        assert ".omnirank" not in path.parts


def test_next_refuses_to_insert_beside_a_commented_out_metadata_export(tmp_path):
    # Round 2 textual guard: any other mention of `metadata` blocks an insertion.
    root = site(tmp_path, "nextjs")
    page = root / "app/about/page.tsx"
    page.write_text('/*\nexport const metadata = { title: "old" };\n*/\n' + page.read_text())
    planned = A.plan(root, f"{SITE}/about", [A.set_description("D")])
    assert planned.diff == "" and "mentions `metadata`" in planned.refused[0][1]


def test_next_single_line_metadata_gets_inline_properties(tmp_path):
    root = site(tmp_path, "nextjs")
    planned = A.plan(root, f"{SITE}/about", [A.set_description("D")])
    (root / "app/about/page.tsx").write_text(planned.after.replace(
        'export const metadata = {\n  description: "D",\n};',
        'export const metadata = { description: "D" };'))
    again = A.plan(root, f"{SITE}/about", [A.set_robots("noindex")])
    assert 'export const metadata = { description: "D", robots: "noindex" };' in again.after


def test_html_svg_title_makes_the_title_edit_refuse(tmp_path):
    (tmp_path / "index.html").write_text(
        "<html><head><title>A</title></head><body><svg><title>i</title></svg></body></html>")
    planned = A.plan(tmp_path, f"{SITE}/", [A.set_title("B")],
                     detection=Detection("static", "high", ("index.html",)))
    assert "parser sees 1" in planned.refused[0][1]


def test_undo_refuses_a_malformed_adapter_field(tmp_path):
    root = site(tmp_path, "nextjs")
    decision = apply_edits(root, f"{SITE}/", [A.set_description("x")])
    result = engine.write(root, decision.changes, site=SITE)
    data = journal.load(root, result.journal_id)
    data["files"][0]["adapter"] = ["nextjs"]
    journal.save(result.journal_path, data)
    with pytest.raises(engine.UndoRefused, match="unknown adapter"):
        engine.undo(root, last=True)


# --- review round 1: ambiguous inputs must be refused, never edited -------------------------


def next_page(tmp_path: Path, body: str, rel: str = "app/about/page.tsx") -> Path:
    root = site(tmp_path, "nextjs")
    (root / rel).write_text(body, encoding="utf-8")
    return root


def test_r1_a_comment_marker_inside_a_string_does_not_hide_the_metadata_export(tmp_path):
    root = next_page(tmp_path, (
        'const G = "/api/*";\n'
        'export const metadata = { title: "Home" };\n\n'
        "export default function P() {\n  return (\n    <main>\n"
        "      {/* hero */}\n      <h1>x</h1>\n    </main>\n  );\n}\n"))
    planned = A.plan(root, f"{SITE}/about", [A.set_description("D")])
    assert planned.refused == []
    assert planned.after.count("export const metadata") == 1
    assert 'export const metadata = { title: "Home", description: "D" };' in planned.after


def test_r1_an_export_inside_a_template_literal_is_never_edited(tmp_path):
    root = next_page(tmp_path, (
        "const doc = `\nexport const metadata = { title: \"Doc\" };\n`;\n\n"
        "export default function P() {\n  return (\n    <main>{doc}</main>\n  );\n}\n"))
    planned = A.plan(root, f"{SITE}/about", [A.set_description("D")])
    assert planned.diff == ""          # neither the template edited nor a twin added
    assert "mentions `metadata`" in planned.refused[0][1]


def test_r1_a_template_literal_beside_the_real_export_is_refused(tmp_path):
    root = next_page(tmp_path, (
        'export const metadata = { title: "Home" };\n'
        "const doc = `export const metadata = { title: \"Doc\" };`;\n"
        "export default function P() {\n  return (\n    <main>{doc}</main>\n  );\n}\n"))
    planned = A.plan(root, f"{SITE}/about", [A.set_description("D")])
    assert planned.diff == "" and "disagrees" in planned.refused[0][1]


def test_r1_jsx_text_with_an_apostrophe_does_not_confuse_the_scanner(tmp_path):
    root = next_page(tmp_path, (
        "export default function P() {\n  return (\n    <main>\n"
        "      <p>Don't panic</p>\n    </main>\n  );\n}\n\n"
        'export const metadata = { title: "Home" };\n'))
    planned = A.plan(root, f"{SITE}/about", [A.set_description("D")])
    assert planned.refused == []
    assert planned.after.count("export const metadata") == 1


def test_r2_a_nested_helper_return_is_not_the_component_return(tmp_path):
    root = next_page(tmp_path, (
        "export default function P() {\n"
        "  const items = [1, 2].map((n) => {\n    return (\n      <li key={n}>{n}</li>\n"
        "    );\n  });\n  return <ul>{items}</ul>;\n}\n"))
    planned = A.plan(root, f"{SITE}/about", [A.inject_jsonld(ORG)])
    assert planned.diff == ""
    assert "return (" in planned.refused[0][1]


def test_r2_the_component_level_return_is_found_beside_a_nested_one(tmp_path):
    root = next_page(tmp_path, (
        "export default function P() {\n"
        "  const items = [1, 2].map((n) => {\n    return (\n      <li key={n}>{n}</li>\n"
        "    );\n  });\n  return (\n    <ul>\n      {items}\n    </ul>\n  );\n}\n"))
    planned = A.plan(root, f"{SITE}/about", [A.inject_jsonld(ORG)])
    assert planned.refused == []
    lines = planned.after.splitlines()
    assert lines[lines.index("    <ul>") + 1].startswith('      <script type="application/ld+json"')
    assert planned.after.count("ld+json") == 1


@pytest.mark.parametrize("existing", [
    ('<Script id="org" type="application/ld+json" '
     "dangerouslySetInnerHTML={{ __html: JSON.stringify(org) }} />"),
    '<Script type="application/ld+json">{JSON.stringify(org)}</Script>',
    '<script type="application/ld+json">{JSON.stringify(org)}</script>',
])
def test_r3_an_unparsed_ldjson_occurrence_refuses_injection(tmp_path, existing):
    root = next_page(tmp_path, (
        'import Script from "next/script";\n\n'
        "export default function P() {\n  return (\n    <main>\n"
        f"      {existing}\n    </main>\n  );\n}}\n"))
    planned = A.plan(root, f"{SITE}/about", [A.inject_jsonld(ORG)])
    assert planned.diff == ""
    assert planned.refused and "ld+json" in planned.refused[0][1].replace(
        "JSON-LD", "ld+json")


def test_r4_a_tag_inside_an_astro_expression_is_refused(tmp_path):
    root = site(tmp_path, "astro")
    page = root / "src/pages/index.astro"
    page.write_text(page.read_text().replace(
        "    <title>{title}</title>\n",
        "    <title>{title}</title>\n"
        '    {noindex && <meta name="robots" content="noindex" />}\n').replace(
        'const title = "Home";', 'const title = "Home";\nconst noindex = false;'))
    planned = A.plan(root, f"{SITE}/", [A.set_robots("index, follow")])
    assert planned.diff == ""
    assert "expression" in planned.refused[0][1]


def test_r5_a_spread_on_the_layout_component_is_refused(tmp_path):
    root = site(tmp_path, "astro")
    page = root / "src/pages/about.astro"
    page.write_text(page.read_text().replace(
        '<Base title="About">', '<Base {...Astro.props} title="About">'))
    planned = A.plan(root, f"{SITE}/about", [A.set_description("D")])
    assert planned.diff == "" and "spread" in planned.refused[0][1]


def test_r6_an_unterminated_quote_is_a_refusal_not_a_crash(tmp_path):
    root = next_page(tmp_path, (
        "export default function P() {\n  return (\n    <main className=\"oops>\n"
        "      <h1>x</h1>\n    </main>\n  );\n}\n"))
    planned = A.plan(root, f"{SITE}/about", [A.inject_jsonld(ORG), A.set_title("T")])
    assert planned.diff == "" and len(planned.refused) == 2


def test_r6_an_unscannable_file_is_not_reported_as_an_omnirank_bug(tmp_path):
    root = next_page(tmp_path, "const s = 'unterminated;\nexport default function P() {}\n")
    rel = "app/about/page.tsx"
    git = __import__("tests.test_apply_engine", fromlist=["git"]).git
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "x")
    before = (root / rel).read_text()
    cand = forged(root, rel, before + "// x\n", adapter="nextjs")
    decision = engine.decide(root, [cand])
    assert decision.changes == []
    assert "OmniRank bug" not in decision.skipped[0].reason
    assert "cannot read" in decision.skipped[0].reason


def test_r7_a_bom_before_use_client_is_still_a_client_component(tmp_path):
    root = next_page(tmp_path, "﻿'use client';\n\nexport default function P() {\n"
                               "  return (\n    <main>x</main>\n  );\n}\n")
    planned = A.plan(root, f"{SITE}/about", [A.set_title("T")])
    assert planned.diff == "" and "Client Component" in planned.refused[0][1]


def test_r8_export_star_is_treated_as_a_re_export(tmp_path):
    root = next_page(tmp_path, 'export * from "./seo";\n\nexport default function P() {\n'
                               "  return (\n    <main>x</main>\n  );\n}\n")
    planned = A.plan(root, f"{SITE}/about", [A.set_title("T")])
    assert planned.diff == "" and "re-export" in planned.refused[0][1]


@pytest.mark.parametrize("url", ["javascript:alert(1)", "https://x.example/a\x01b"])
def test_r9_route_finding_validates_the_canonical_url(tmp_path, url):
    root = site(tmp_path, "nextjs")
    made = A.route_finding(missing(url), Location("app/about/page.tsx", None, "exact"),
                           root, [], Detection("next-app-router", "high", ("x",)))
    assert not made.fixed and "canonical" in made.reason


def test_r10_prescribe_names_the_astro_adapter_for_astro_pages(tmp_path, monkeypatch,
                                                                capsys):
    root = site(tmp_path, "astro")
    mock_audit(monkeypatch, [missing(f"{SITE}/")])
    _, out, _ = run(["prescribe", SITE, "--root", str(root)], capsys)
    assert "an Astro page's <head> is a template" in out
    assert "Astro adapter" in out and "metadataBase" not in out


def test_r10_an_astro_html_page_is_located(tmp_path):
    root = site(tmp_path, "astro")
    (root / "src/pages/contact.html").write_text("<html><head></head></html>")
    found = locate(f"{SITE}/contact", detection=ASTRO, root=root)
    assert (found.path, found.confidence) == ("src/pages/contact.html", "exact")


def test_r10_an_astro_src_dir_is_not_located(tmp_path):
    root = site(tmp_path, "astro")
    (root / "astro.config.mjs").write_text("export default { srcDir: './site' };\n")
    assert locate(f"{SITE}/", detection=ASTRO, root=root).path is None


def test_r11_a_canonical_inside_noscript_is_refused(tmp_path):
    (tmp_path / "index.html").write_text(
        '<html><head><title>A</title>\n<noscript><link rel="canonical" '
        'href="https://x.example/old"></noscript>\n</head></html>')
    planned = A.plan(tmp_path, f"{SITE}/", [A.set_canonical(f"{SITE}/")],
                     detection=Detection("static", "high", ("index.html",)))
    assert planned.diff == "" and "noscript" in planned.refused[0][1]


# --- review round 2: regex/division ambiguity and textual guards ----------------------------

PAGE_TAIL = "export default function P() {\n  return (\n    <main>x</main>\n  );\n}\n"


def refused_page(tmp_path: Path, head: str, balance: str = "") -> A.Planned:
    root = next_page(tmp_path, head + balance + PAGE_TAIL)
    return A.plan(root, f"{SITE}/about", [A.set_description("D")])


@pytest.mark.parametrize("head", [
    ('export const metadata = { title: "Home" };\n'
    "function f(s) { if (s) /`/.test(s); return `x`; }\n"),
    ('export const metadata = { title: "Home" };\nconst total = 4;\n'
    "const h = total! / 2 + `/`;\n"),
    'export const metadata = { title: "Home" };\nlet i = 0;\nconst h = i++ / 2 + `/`;\n',
    'export const metadata = { title: "Home" };\nfunction f(){}\n/`/.test("x");\n',
    "if (s) /'/.test(s); export const metadata = { title: \"Home\" }; // it's\n",
    ("function f(s) { if (s) /`/.test(s); }\n"
    'const doc = `export const metadata = {title:"Fake"}`;\n'),
], ids=["paren-regex", "non-null", "postfix", "block-regex", "one-line", "fake-export"])
@pytest.mark.parametrize("balance", ["", "// `\n"], ids=["odd", "balanced"])
def test_n1_an_ambiguous_slash_refuses(tmp_path, head, balance):
    # "balanced": a later backtick in a comment keeps a MISREAD file balanced,
    # so the lexer cannot rely on running off the end to notice.
    planned = refused_page(tmp_path, head, balance)
    assert planned.diff == ""
    assert planned.refused, "an ambiguous file must be refused, not silently skipped"


def test_n1_a_keyword_named_property_is_division(tmp_path):
    root = next_page(tmp_path, 'export const metadata = { title: "Home" };\n'
                               "const m = { default: 4 };\nconst h = m.default / 2 + `/`;\n"
                               + PAGE_TAIL)
    planned = A.plan(root, f"{SITE}/about", [A.set_description("D")])
    assert planned.refused == []
    assert 'export const metadata = { title: "Home", description: "D" };' in planned.after
    assert planned.after.count("metadata") == 1


def test_n2_a_metadata_declared_after_another_binding_is_not_duplicated(tmp_path):
    planned = refused_page(tmp_path, 'export const a = 1, metadata = { title: "Home" };\n')
    assert planned.diff == "" and "metadata" in planned.refused[0][1]


def test_n3_use_client_after_another_directive(tmp_path):
    planned = refused_page(tmp_path, "'use strict';\n\"use client\";\n\n")
    assert planned.diff == "" and "Client Component" in planned.refused[0][1]


def test_n1_textual_guard_refuses_any_other_metadata_mention(tmp_path):
    planned = refused_page(tmp_path, "// export const metadata = {};\n")
    assert planned.diff == "" and "metadata" in planned.refused[0][1]
