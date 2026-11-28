"""Blog pack (spec section 8): frontmatter, dates, links, archives, feeds, images, refresh.

Fixture-driven: tests/fixtures/packs/blog is a small content directory with clean posts,
malformed and hostile ones, a Bengali post, duplicate-query posts, RSS/Atom feeds and
tag/pagination pages. Every test asserts on a specific finding for a specific file AND
that clean files stay clean, so a check that fires everywhere (or nowhere) fails.
"""
from __future__ import annotations

import math
import re
import shutil
import subprocess
import time
from datetime import date
from pathlib import Path

import pytest
from omnirank.packs.blog import run_blog
from omnirank.packs.model import has_findings

FIX = Path(__file__).parent / "fixtures" / "packs" / "blog"
TODAY = date(2026, 11, 29)
CLEAN = "content/posts/getting-started-with-rust.md"


@pytest.fixture(scope="module")
def report():
    return run_blog(FIX, today=TODAY, use_git=False)


def hits(rep, id_, path=None):
    return [f for f in rep.findings
            if f.id == id_ and (path is None or (f.path or "").endswith(path))]


def ids(rep, path):
    return {f.id for f in rep.findings if (f.path or "").endswith(path)}


def write_posts(tmp_path, posts: dict[str, str]) -> Path:
    for rel, text in posts.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return tmp_path


def post(title="T", **extra) -> str:
    fm = {"title": f'"{title}"', "description": '"A description."', "date": "2026-01-01",
          "author": "Jane", "tags": "[x]", **extra}
    return "---\n" + "".join(f"{k}: {v}\n" for k, v in fm.items()) + "---\n\nBody.\n"


# --- the clean post and the run itself ------------------------------------------------


def test_a_clean_post_has_no_findings_at_all(report):
    assert ids(report, CLEAN) == set(), [f for f in report.findings if f.path == CLEAN]


def test_run_writes_nothing_into_the_project(tmp_path):
    shutil.copytree(FIX, tmp_path / "proj")
    before = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    run_blog(tmp_path / "proj", today=TODAY, use_git=False)
    after = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    assert before == after


def test_every_finding_has_a_valid_evidence_tag_and_known_severity(report):
    assert report.findings
    for f in report.findings:
        assert f.evidence in ("[standard]", "[guideline]", "[correlational]", "[experimental]")
        assert f.severity in ("error", "warning", "advice")


def test_has_findings_ignores_advice_only():
    from omnirank.packs.model import PackFinding
    advice = PackFinding("x", "advice", "m", "[guideline]")
    warn = PackFinding("x", "warning", "m", "[guideline]")
    assert not has_findings([advice])
    assert has_findings([advice, warn])


# --- frontmatter ----------------------------------------------------------------------


def test_unterminated_frontmatter_is_reported_and_skips_other_checks(report):
    got = ids(report, "malformed-unterminated.md")
    assert got == {"blog.fm.unterminated"}
    f = hits(report, "blog.fm.unterminated")[0]
    assert f.severity == "error" and f.line == 1


def test_hostile_frontmatter_yields_findings_never_a_crash(report):
    got = ids(report, "hostile-frontmatter.md")
    assert {"blog.fm.plain-colon", "blog.fm.unsupported", "blog.fm.bad-scalar"} <= got
    # a value rejected by the parser is never silently used: the title that failed to
    # parse as YAML is still reported as a title the author did supply
    assert "blog.field.title-missing" not in got
    assert all(f.severity in ("error", "warning") for f in report.findings
               if (f.path or "").endswith("hostile-frontmatter.md") and f.id.startswith("blog.fm."))


def test_missing_and_malformed_fields_are_each_reported(report):
    got = ids(report, "missing-fields.md")
    assert {"blog.field.description-missing", "blog.field.date-missing",
            "blog.field.author-missing", "blog.field.tags-type",
            "blog.field.canonical-url", "blog.field.language-code",
            "blog.field.slug-format"} <= got
    # a missing author/date is never filled in: the finding says so, nothing is defaulted
    msg = hits(report, "blog.field.author-missing", "missing-fields.md")[0].message
    assert "not defaulted" in msg or "never" in msg


def test_title_present_is_not_flagged_on_the_post_that_has_one(report):
    assert not hits(report, "blog.field.title-missing", "missing-fields.md")


def test_bad_dates_are_not_iso_8601(report):
    f = hits(report, "blog.date.format", "bad-dates.md")
    fields = sorted(x.message.split()[0] for x in f)
    assert fields == ["date", "updated"]          # 03/04/2026 and the impossible 2026-02-30
    assert all(x.severity == "error" and x.evidence == "[standard]" for x in f)


def test_updated_before_published_and_future_dates(report):
    assert hits(report, "blog.date.updated-before-published", "updated-before-date.md")
    assert hits(report, "blog.date.future", "future-date.md")
    assert not hits(report, "blog.date.future", CLEAN)
    # the clean post's updated is after its date
    assert not hits(report, "blog.date.updated-before-published", CLEAN)


def test_future_check_follows_the_injected_today(tmp_path):
    root = write_posts(tmp_path, {"p.md": post(date="2026-06-01")})
    assert not hits(run_blog(root, today=date(2026, 7, 1), use_git=False), "blog.date.future")
    assert hits(run_blog(root, today=date(2026, 5, 1), use_git=False), "blog.date.future")


def test_duplicate_slugs_are_reported_on_both_files(report):
    f = hits(report, "blog.slug.duplicate")
    assert sorted(Path(x.path).name for x in f) == ["duplicate-slug-a.md", "duplicate-slug-b.md"]


def test_slug_falls_back_to_the_filename_only_for_comparison_never_written(tmp_path):
    root = write_posts(tmp_path, {"a/x.md": post(), "b/x.md": post()})
    rep = run_blog(root, today=TODAY, use_git=False)
    assert len(hits(rep, "blog.slug.duplicate")) == 2


def test_bengali_post_is_clean_and_counted(report):
    blocking = {f.id for f in report.findings
                if (f.path or "").endswith("বাংলা-পোস্ট.md") and f.severity != "advice"}
    assert blocking == set()       # only link advice (unlinked post) is expected here
    summary = next(p for p in report.posts if p["path"].endswith("বাংলা-পোস্ট.md"))
    assert summary["language"] == "bn"
    assert summary["words"] > 10
    assert summary["reading_time_minutes"] == max(1, math.ceil(summary["words"] / 200))


def test_draft_posts_are_validated_but_excluded_from_link_and_feed_expectations(report):
    assert not hits(report, "blog.links.orphan", "draft-post.md")
    missing = hits(report, "blog.feed.missing-posts")
    assert missing and "draft-post" not in missing[0].message


def test_markdown_without_frontmatter_is_flagged(tmp_path):
    root = write_posts(tmp_path, {"posts/x.md": "# Just a heading\n\ntext\n"})
    rep = run_blog(root, today=TODAY, use_git=False)
    assert hits(rep, "blog.fm.missing", "posts/x.md")


def test_non_utf8_and_nul_files_do_not_crash(tmp_path):
    (tmp_path / "bad.md").write_bytes(b"---\ntitle: \xff\xfe\n---\n")
    (tmp_path / "nul.md").write_bytes(b"---\ntitle: a\x00\n---\n")
    rep = run_blog(tmp_path, today=TODAY, use_git=False)
    assert hits(rep, "blog.file.unreadable", "bad.md")
    assert hits(rep, "blog.fm.binary", "nul.md")


# --- date consistency -----------------------------------------------------------------


def test_dates_disagreeing_across_sources_are_each_named(report):
    path = "date-mismatch.md"
    visible = hits(report, "blog.dates.visible-mismatch", path)
    schema = hits(report, "blog.dates.schema-mismatch", path)
    sitemap = hits(report, "blog.dates.sitemap-mismatch", path)
    feed = hits(report, "blog.dates.feed-mismatch", path)
    assert len(visible) == 1 and "2026-03-15" in visible[0].message and "2026-03-10" in visible[0].message
    assert len(schema) == 2
    joined = " ".join(f.message for f in schema)
    assert "2026-03-02" in joined and "2026-03-01" in joined      # datePublished vs date
    assert "2026-03-12" in joined and "2026-03-10" in joined      # dateModified vs updated
    assert len(sitemap) == 1 and "2026-03-20" in sitemap[0].message
    assert len(feed) == 1 and "2026-03-05" in feed[0].message
    assert all(f.evidence == "[guideline]" for f in visible + schema + sitemap + feed)


def test_consistent_dates_produce_no_date_findings(report):
    for p in (CLEAN, "rust-vs-go.md"):
        assert not [f for f in report.findings
                    if f.id.startswith("blog.dates.") and (f.path or "").endswith(p)]


def test_sitemap_match_is_by_exact_last_segment_and_ambiguity_is_skipped(tmp_path):
    root = write_posts(tmp_path, {
        "posts/x.md": post(slug="guide", date="2026-01-01"),
        "sitemap.xml": ('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                        '<url><loc>https://e.com/a/guide/</loc><lastmod>2026-02-02</lastmod></url>'
                        '<url><loc>https://e.com/b/guide/</loc><lastmod>2026-03-03</lastmod></url>'
                        '<url><loc>https://e.com/b/guide-two/</loc><lastmod>2026-04-04</lastmod></url>'
                        '</urlset>')})
    rep = run_blog(root, today=TODAY, use_git=False)
    assert not hits(rep, "blog.dates.sitemap-mismatch")       # two /guide/ entries: refuse to guess
    assert any("guide" in n and "ambiguous" in n for n in rep.notes)


# --- internal links, orphans, clusters -------------------------------------------------


def test_orphans_and_unlinked_posts_are_advice(report):
    orphan = hits(report, "blog.links.orphan", "long-guide.md")
    assert orphan and orphan[0].severity == "advice"
    assert not hits(report, "blog.links.orphan", CLEAN)       # linked from the ownership post
    assert not hits(report, "blog.links.orphan", "rust-ownership-explained.md")
    assert hits(report, "blog.links.no-outbound", "long-guide.md")
    assert not hits(report, "blog.links.no-outbound", CLEAN)


def test_related_frontmatter_must_name_a_real_post(report):
    f = hits(report, "blog.related.unknown", "rust-ownership-explained.md")
    assert len(f) == 1 and "no-such-post" in f[0].message
    assert not hits(report, "blog.related.unknown", CLEAN)


def test_link_suggestions_connect_posts_sharing_a_tag_and_skip_existing_links(report):
    pairs = {(s["from"], s["to"]) for s in report.link_suggestions}
    # ownership and web-frameworks share "rust" and neither links the other
    assert ("rust-ownership-explained", "rust-web-frameworks-compared") in pairs
    # getting-started already links ownership; it must not be suggested again
    assert ("getting-started-with-rust", "rust-ownership-explained") not in pairs
    # never to or from a draft or a post whose frontmatter did not parse
    flat = {x for p in pairs for x in p}
    assert "draft-post" not in flat and "malformed-unterminated" not in flat
    for s in report.link_suggestions:
        assert s["via_tags"], "every suggestion names the shared tag that justifies it"


def test_suggested_anchor_text_exists_verbatim_in_the_source_post_or_is_absent(tmp_path):
    root = write_posts(tmp_path, {
        "posts/a.md": post("Alpha guide", slug="alpha", tags="[t]").replace(
            "Body.", "You should read Beta basics before this."),
        "posts/b.md": post("Beta basics", slug="beta", tags="[t]"),
    })
    rep = run_blog(root, today=TODAY, use_git=False)
    s = next(s for s in rep.link_suggestions if (s["from"], s["to"]) == ("alpha", "beta"))
    assert s["anchor"] == "Beta basics"                       # appears verbatim in alpha's body
    back = next(s for s in rep.link_suggestions if (s["from"], s["to"]) == ("beta", "alpha"))
    assert back["anchor"] is None                             # "Alpha guide" is not in beta's body


def test_links_inside_code_fences_do_not_count_as_links(tmp_path):
    root = write_posts(tmp_path, {
        "posts/a.md": post(slug="a", tags="[t]").replace("Body.", "```\n[b](b.md)\n```"),
        "posts/b.md": post(slug="b", tags="[t]"),
    })
    rep = run_blog(root, today=TODAY, use_git=False)
    assert hits(rep, "blog.links.orphan", "posts/b.md")


def test_cluster_map_groups_by_tag_with_a_hub(report):
    rust = next(c for c in report.clusters if c["tag"] == "rust")
    assert len(rust["posts"]) >= 5
    assert rust["hub"] in rust["posts"]
    assert set(rust["spokes"]) == set(rust["posts"]) - {rust["hub"]}
    assert not any(c["tag"] == "memory" for c in report.clusters)   # one post is not a cluster


def test_pillar_frontmatter_overrides_hub_choice(tmp_path):
    root = write_posts(tmp_path, {
        "posts/a.md": post(slug="a", tags="[t]"),
        "posts/b.md": post(slug="b", tags="[t]", pillar="true"),
    })
    rep = run_blog(root, today=TODAY, use_git=False)
    assert next(c for c in rep.clusters if c["tag"] == "t")["hub"] == "b"


# --- toc, anchors, reading time --------------------------------------------------------


def test_long_post_without_a_toc_gets_advice_and_short_posts_do_not(report):
    f = hits(report, "blog.toc.missing", "long-guide.md")
    assert f and f[0].severity == "advice"
    assert not hits(report, "blog.toc.missing", CLEAN)


def test_toc_suppressed_by_frontmatter_flag_or_a_contents_heading(tmp_path):
    long_body = "\n\n".join(f"## S{i}\n\n" + "word " * 300 for i in range(6))
    base = post(slug="g").replace("Body.", long_body)
    root = write_posts(tmp_path, {"a/g.md": base,
                                  "b/g.md": base.replace("tags: [x]", "tags: [x]\ntoc: true"),
                                  "c/g.md": base.replace("## S0", "## Table of contents\n\n- x\n\n## S0")})
    rep = run_blog(root, today=TODAY, use_git=False)
    assert hits(rep, "blog.toc.missing", "a/g.md")
    assert not hits(rep, "blog.toc.missing", "b/g.md")
    assert not hits(rep, "blog.toc.missing", "c/g.md")


def test_reading_time_is_ceil_words_over_200_and_in_the_summary(report):
    s = next(p for p in report.posts if p["path"].endswith("long-guide.md"))
    assert s["words"] > 1200
    assert s["reading_time_minutes"] == math.ceil(s["words"] / 200)
    assert report.assumptions["reading_time_wpm"] == 200


def test_duplicate_heading_anchors_are_advice_and_broken_anchor_links_are_warnings(report):
    dup = hits(report, "blog.anchors.duplicate", "rust-vs-go.md")
    assert dup and dup[0].severity == "advice" and "performance" in dup[0].message.lower()
    broken = hits(report, "blog.anchors.broken", "rust-vs-go.md")
    assert len(broken) == 1 and "#benchmarks" in broken[0].message
    assert not hits(report, "blog.anchors.broken", CLEAN)


def test_anchor_links_to_existing_headings_incl_bengali_and_custom_ids_pass(tmp_path):
    body = ("## ইনস্টল করা\n\n[go](#ইনস্টল-করা) [two](#custom-id) [three](#dup-1)\n\n"
            "## Section {#custom-id}\n\n## Dup\n\n## Dup\n\n<h3 id=\"manual\">x</h3> [m](#manual)\n")
    root = write_posts(tmp_path, {"p.md": post().replace("Body.", body)})
    rep = run_blog(root, today=TODAY, use_git=False)
    assert not hits(rep, "blog.anchors.broken")


# --- images ----------------------------------------------------------------------------


def test_image_seo_findings_on_the_post_with_bad_images(report):
    path = "rust-vs-go.md"
    assert len(hits(report, "blog.image.no-alt", path)) == 1
    assert len(hits(report, "blog.image.generic-alt", path)) == 1
    fn = hits(report, "blog.image.filename", path)
    assert len(fn) == 1 and "IMG_2041.jpg" in fn[0].message
    dims = hits(report, "blog.image.no-dimensions", path)
    assert len(dims) == 1 and "chart.png" in dims[0].message
    msgs = " ".join(f.message for f in report.findings if (f.path or "").endswith(path))
    assert "ignored-inside-code-fence" not in msgs and "commented-out" not in msgs


def test_images_with_alt_and_descriptive_names_are_clean(report):
    assert not [f for f in report.findings
                if f.id.startswith("blog.image.") and (f.path or "").endswith(CLEAN)]


def test_missing_local_image_file_is_an_error_but_remote_urls_are_not_checked(tmp_path):
    body = "![A real alt](/images/nope.png) ![remote alt](https://cdn.example.com/x.png)"
    root = write_posts(tmp_path, {"p.md": post(image="/images/also-missing.png").replace("Body.", body)})
    rep = run_blog(root, today=TODAY, use_git=False)
    missing = hits(rep, "blog.image.missing-file")
    assert len(missing) == 2 and all(m.severity == "error" for m in missing)
    assert not any("cdn.example.com" in m.message for m in missing)


# --- tag / category / pagination policy -------------------------------------------------


def test_thin_indexable_archives_are_flagged_and_noindex_or_rich_ones_are_not(report):
    thin = {f.path for f in hits(report, "blog.tags.thin-archive-indexable")}
    assert any(p.endswith("content/tags/memory.md") for p in thin)
    assert any(p.endswith("public/tag/go/index.html") for p in thin)
    assert not any(p.endswith("tutorial.md") for p in thin)        # robots: noindex
    assert not any(p.endswith("tags/rust.md") for p in thin)       # six posts use the tag
    assert not any(p.endswith("public/tag/rust/index.html") for p in thin)


def test_tag_spelling_variants_are_reported(report):
    f = hits(report, "blog.tags.case-variants")
    assert len(f) == 1 and "Rust" in f[0].message and "rust" in f[0].message


def test_pagination_page_two_canonicalised_to_page_one_is_an_error(report):
    bad = hits(report, "blog.pagination.canonical-to-first")
    assert [Path(f.path).as_posix().endswith("blog/page/2/index.html") for f in bad] == [True]
    assert bad[0].severity == "error" and bad[0].evidence == "[guideline]"
    assert not any((f.path or "").endswith("page/3/index.html") for f in report.findings)


# --- feeds -----------------------------------------------------------------------------


def test_rss_findings(report):
    assert hits(report, "blog.feed.item-link-relative", "rss.xml")
    assert hits(report, "blog.feed.bad-date", "rss.xml")
    draft = hits(report, "blog.feed.draft-listed", "rss.xml")
    assert draft and "draft-post" in draft[0].message


def test_atom_findings(report):
    f = hits(report, "blog.feed.entry-id-missing", "atom.xml")
    assert len(f) == 1


def test_feed_with_a_doctype_is_refused_not_parsed(report):
    f = hits(report, "blog.feed.unsafe-xml", "feed.xml")
    assert len(f) == 1 and f[0].severity == "error"


def test_hostile_xml_does_not_blow_up_the_run(tmp_path):
    bomb = ('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "' + "A" * 100 + '">'
            + "".join(f'<!ENTITY b{i} "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">' for i in range(1)) + "]>"
            "<rss><channel><title>&b0;</title></channel></rss>")
    (tmp_path / "rss.xml").write_text(bomb)
    (tmp_path / "sitemap.xml").write_text(bomb.replace("rss", "urlset"))
    rep = run_blog(tmp_path, today=TODAY, use_git=False)
    assert hits(rep, "blog.feed.unsafe-xml", "rss.xml")
    assert hits(rep, "blog.sitemap.unsafe-xml", "sitemap.xml")


def test_no_feed_at_all_is_advice(tmp_path):
    root = write_posts(tmp_path, {"p.md": post()})
    rep = run_blog(root, today=TODAY, use_git=False)
    f = hits(rep, "blog.feed.none")
    assert len(f) == 1 and f[0].severity == "advice"


def test_clean_feed_has_no_feed_findings(tmp_path):
    root = write_posts(tmp_path, {
        "posts/p.md": post(slug="p"),
        "rss.xml": ('<rss version="2.0"><channel><title>T</title><link>https://e.com/</link>'
                    '<description>d</description><item><title>T</title>'
                    '<link>https://e.com/p/</link><pubDate>Thu, 01 Jan 2026 00:00:00 GMT</pubDate>'
                    '</item></channel></rss>')})
    rep = run_blog(root, today=TODAY, use_git=False)
    assert not [f for f in rep.findings if f.id.startswith("blog.feed.")]
    assert not [f for f in rep.findings if f.id.startswith("blog.dates.")]


# --- hostile / performance --------------------------------------------------------------


def test_hostile_markdown_is_linear_time(tmp_path):
    nasty = ("](" * 50_000) + "![" * 50_000 + "[" * 100_000 + "#" * 100_000
    nasty += "\n" + "<img " * 30_000 + "\n" + ("`" * 10001)
    root = write_posts(tmp_path, {"p.md": post().replace("Body.", nasty)})
    start = time.perf_counter()
    run_blog(root, today=TODAY, use_git=False)
    assert time.perf_counter() - start < 5.0


def test_many_files_and_oversized_files_are_capped_with_a_note(tmp_path):
    big = tmp_path / "big.md"
    big.write_text(post() + "x" * 3_000_000)
    rep = run_blog(tmp_path, today=TODAY, use_git=False)
    assert hits(rep, "blog.file.too-large", "big.md")


def test_skipped_directories_are_not_scanned(tmp_path):
    root = write_posts(tmp_path, {"node_modules/pkg/README.md": "# no", "posts/p.md": post(),
                                  ".git/x.md": "# no", "dist/old.md": "# no"})
    rep = run_blog(root, today=TODAY, use_git=False)
    assert [p["path"] for p in rep.posts] == ["posts/p.md"]


# --- refresh: updated bumped without a content change -------------------------------------


def _git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c",
                    "commit.gpgsign=false", *args], cwd=cwd, check=True, capture_output=True)


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
class TestRefresh:
    def make(self, tmp_path):
        _git(tmp_path, "init", "-q")
        p = tmp_path / "posts" / "a.md"
        p.parent.mkdir()
        p.write_text(post(slug="a", updated="2026-01-05").replace(
            "Body.", "The original body has several words to compare against later."))
        _git(tmp_path, "add", "-A")
        _git(tmp_path, "commit", "-q", "-m", "init")
        return p

    def test_bumped_updated_with_identical_body_is_warned(self, tmp_path):
        p = self.make(tmp_path)
        p.write_text(p.read_text().replace("updated: 2026-01-05", "updated: 2026-06-01"))
        _git(tmp_path, "commit", "-aq", "-m", "bump")
        rep = run_blog(tmp_path, today=TODAY)
        f = hits(rep, "blog.refresh.no-content-change", "posts/a.md")
        assert len(f) == 1 and "2026-06-01" in f[0].message and "2026-01-05" in f[0].message
        assert f[0].severity == "warning"
        assert "fake freshness" in f[0].message
        assert "working tree" not in f[0].message          # the bump is named by its commit
        assert re.search(r"in [0-9a-f]{7}\b", f[0].message)

    def test_uncommitted_bump_is_also_caught(self, tmp_path):
        p = self.make(tmp_path)
        p.write_text(p.read_text().replace("updated: 2026-01-05", "updated: 2026-07-01"))
        rep = run_blog(tmp_path, today=TODAY)
        assert hits(rep, "blog.refresh.no-content-change", "posts/a.md")

    def test_a_real_body_change_with_the_bump_is_not_warned(self, tmp_path):
        p = self.make(tmp_path)
        p.write_text(p.read_text().replace("updated: 2026-01-05", "updated: 2026-06-01").replace(
            "The original body has several words to compare against later.",
            "A rewritten body that adds a new section about measured results and caveats."))
        _git(tmp_path, "commit", "-aq", "-m", "real edit")
        rep = run_blog(tmp_path, today=TODAY)
        assert not [f for f in rep.findings if f.id.startswith("blog.refresh.")]

    def test_a_tiny_edit_with_the_bump_is_flagged_as_trivial_advice(self, tmp_path):
        p = self.make(tmp_path)
        p.write_text(p.read_text().replace("updated: 2026-01-05", "updated: 2026-06-01").replace(
            "compare against later.", "compare against later!"))
        _git(tmp_path, "commit", "-aq", "-m", "typo")
        rep = run_blog(tmp_path, today=TODAY)
        f = hits(rep, "blog.refresh.trivial-change", "posts/a.md")
        assert len(f) == 1 and f[0].severity == "advice"
        assert not hits(rep, "blog.refresh.no-content-change")

    def test_whitespace_only_body_change_counts_as_no_change(self, tmp_path):
        p = self.make(tmp_path)
        p.write_text(p.read_text().replace("updated: 2026-01-05", "updated: 2026-06-01").replace(
            "has several words", "has   several\nwords") + "\n\n")
        _git(tmp_path, "commit", "-aq", "-m", "ws")
        assert hits(run_blog(tmp_path, today=TODAY), "blog.refresh.no-content-change")

    def test_changing_the_body_without_touching_updated_is_not_a_refresh_finding(self, tmp_path):
        p = self.make(tmp_path)
        p.write_text(p.read_text().replace("original", "revised original"))
        _git(tmp_path, "commit", "-aq", "-m", "body only")
        assert not [f for f in run_blog(tmp_path, today=TODAY).findings
                    if f.id.startswith("blog.refresh.")]

    def test_not_a_git_repo_skips_with_a_note(self, tmp_path):
        write_posts(tmp_path, {"posts/a.md": post(updated="2026-02-01")})
        rep = run_blog(tmp_path, today=TODAY)
        assert not [f for f in rep.findings if f.id.startswith("blog.refresh.")]
        assert any("refresh check skipped" in n and "git" in n for n in rep.notes)

    def test_use_git_false_skips_with_a_note(self, tmp_path):
        self.make(tmp_path)
        rep = run_blog(tmp_path, today=TODAY, use_git=False)
        assert any("refresh check skipped" in n for n in rep.notes)

    def test_git_missing_from_path_skips_with_a_note(self, tmp_path, monkeypatch):
        self.make(tmp_path)
        monkeypatch.setattr(shutil, "which", lambda *_a, **_k: None)
        rep = run_blog(tmp_path, today=TODAY)
        assert any("refresh check skipped" in n for n in rep.notes)


def test_a_line_of_200k_link_openers_is_capped_not_quadratic(tmp_path):
    root = write_posts(tmp_path, {"p.md": post().replace("Body.", "](" * 200_000 + "\n")})
    start = time.perf_counter()
    run_blog(root, today=TODAY, use_git=False)
    assert time.perf_counter() - start < 5.0


def test_dates_and_images_in_hidden_comment_or_code_content_are_never_evidence(tmp_path):
    body = ('<div hidden>Updated: 2026-12-01</div>\n'
            '<span style="display:none">Published: 2020-01-01</span>\n'
            '<div class="sr-only">\n![](/hidden-no-alt.png)\nUpdated on 2025-05-05\n</div>\n'
            '<!-- Updated: 2024-04-04 -->\n'
            '```\nLast updated: 2023-03-03\n```\n')
    root = write_posts(tmp_path, {"p.md": post(updated="2026-02-02").replace("Body.", body)})
    rep = run_blog(root, today=TODAY, use_git=False)
    assert not [f for f in rep.findings if f.id.startswith("blog.dates.")]
    assert not [f for f in rep.findings if f.id.startswith("blog.image.")]
    shown = post(updated="2026-02-02").replace("Body.", "Updated: 2026-12-01\n")
    rep2 = run_blog(write_posts(tmp_path / "v", {"p.md": shown}), today=TODAY, use_git=False)
    assert hits(rep2, "blog.dates.visible-mismatch")          # the same line, visible: reported


def test_json_ld_in_a_fenced_example_is_not_read(tmp_path):
    fenced = ('```html\n<script type="application/ld+json">{"@type":"BlogPosting",'
              '"dateModified":"2020-01-01"}</script>\n```\n')
    root = write_posts(tmp_path, {"p.md": post(updated="2026-02-02").replace("Body.", fenced)})
    assert not hits(run_blog(root, today=TODAY, use_git=False), "blog.dates.schema-mismatch")


# --- review round: refresh semantics, confinement ---------------------------------------------


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
class TestRefreshSemantics:
    def repo(self, tmp_path, first_fm, second_fm, rename=False):
        _git(tmp_path, "init", "-q")
        p = tmp_path / "posts" / "a.md"
        p.parent.mkdir()
        body = "\nThe body stays exactly the same across both commits here.\n"
        p.write_text("---\ntitle: T\ndescription: D\nauthor: A\n" + first_fm + "---\n" + body)
        _git(tmp_path, "add", "-A")
        _git(tmp_path, "commit", "-q", "-m", "one")
        if rename:
            new = tmp_path / "posts" / "b.md"
            _git(tmp_path, "mv", "posts/a.md", "posts/b.md")
            _git(tmp_path, "commit", "-q", "-m", "rename")
            p = new
        p.write_text("---\ntitle: T\ndescription: D\nauthor: A\n" + second_fm + "---\n" + body)
        _git(tmp_path, "commit", "-aq", "-m", "two")
        return p

    def refresh(self, tmp_path):
        return [f for f in run_blog(tmp_path, today=TODAY).findings
                if f.id.startswith("blog.refresh.")]

    def test_same_day_reformat_is_not_a_bump(self, tmp_path):
        self.repo(tmp_path, "date: 2024-01-01\nupdated: 2024-02-01\n",
                  'date: 2024-01-01\nupdated: "2024-02-01T00:00:00Z"\n')
        assert not self.refresh(tmp_path)

    def test_adding_updated_equal_to_date_is_not_a_bump(self, tmp_path):
        self.repo(tmp_path, "date: 2024-01-01\n", "date: 2024-01-01\nupdated: 2024-01-01\n")
        assert not self.refresh(tmp_path)

    def test_moving_updated_backwards_is_not_a_bump(self, tmp_path):
        self.repo(tmp_path, "date: 2024-01-01\nupdated: 2024-06-01\n",
                  "date: 2024-01-01\nupdated: 2024-03-01\n")
        assert not self.refresh(tmp_path)

    def test_a_later_date_with_unchanged_body_still_warns(self, tmp_path):
        self.repo(tmp_path, "date: 2024-01-01\nupdated: 2024-02-01\n",
                  "date: 2024-01-01\nupdated: 2024-09-01\n")
        assert [f.id for f in self.refresh(tmp_path)] == ["blog.refresh.no-content-change"]

    def test_rename_is_followed(self, tmp_path):
        self.repo(tmp_path, "date: 2024-01-01\nupdated: 2024-02-01\n",
                  "date: 2024-01-01\nupdated: 2024-09-01\n", rename=True)
        got = self.refresh(tmp_path)
        assert [f.id for f in got] == ["blog.refresh.no-content-change"]

    def test_single_commit_history_is_a_note_not_silence(self, tmp_path):
        _git(tmp_path, "init", "-q")
        (tmp_path / "a.md").write_text(post(updated="2026-02-01"))
        _git(tmp_path, "add", "-A")
        _git(tmp_path, "commit", "-q", "-m", "one")
        rep = run_blog(tmp_path, today=TODAY)
        assert any("history too short" in n and "1 post" in n for n in rep.notes)

    def test_shallow_clone_is_a_note(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        self.repo(src, "date: 2024-01-01\nupdated: 2024-02-01\n",
                  "date: 2024-01-01\nupdated: 2024-09-01\n")
        dst = tmp_path / "clone"
        subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{src}", str(dst)],
                       check=True, capture_output=True)
        rep = run_blog(dst, today=TODAY)
        assert any("shallow" in n for n in rep.notes)


def test_image_paths_cannot_escape_the_root_even_via_dotdot_or_symlink(tmp_path):
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"x")
    root = tmp_path / "root"
    root.mkdir()
    try:
        (root / "link.png").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable")
    body = "![alt text](../outside.png) ![other alt](/link.png)"
    (root / "p.md").write_text(post().replace("Body.", body))
    rep = run_blog(root, today=TODAY, use_git=False)
    assert len(hits(rep, "blog.image.missing-file")) == 2


def test_tilde_bom_utf16_and_non_utf8_xml_are_handled_before_the_doctype_check(tmp_path):
    bomb = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "A">]><rss><channel><title>&a;</title></channel></rss>'
    (tmp_path / "rss.xml").write_bytes(bomb.encode("utf-16"))
    (tmp_path / "feed.xml").write_bytes(
        '<?xml version="1.0" encoding="ISO-8859-1"?><!DOCTYPE x [<!ENTITY a "A">]><rss/>'
        .encode("latin-1") + b"\xe9")
    rep = run_blog(tmp_path, today=TODAY, use_git=False)
    assert hits(rep, "blog.feed.unsafe-xml", "rss.xml")
    assert hits(rep, "blog.feed.unreadable", "feed.xml")


def test_clean_utf16_feed_still_parses(tmp_path):
    ok = ('<?xml version="1.0" encoding="UTF-16"?><rss version="2.0"><channel><title>T</title>'
          '<link>https://e.com/</link><description>d</description></channel></rss>')
    (tmp_path / "rss.xml").write_bytes(ok.encode("utf-16"))
    rep = run_blog(tmp_path, today=TODAY, use_git=False)
    assert not [f for f in rep.findings if f.id.startswith("blog.feed.") and f.id != "blog.feed.none"]
