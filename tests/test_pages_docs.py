"""Docs that ship with the Pages task: the launch checklist, the State-of-GEO method and the
integration notes. They must stay honest: nothing is pre-checked, no data is claimed."""
from __future__ import annotations

import re

from tests._site_support import ROOT, load_script

DOCS = ROOT / "docs"
agg = load_script("scripts/state-of-geo/aggregate.py", "geo_aggregate_for_docs")


def _lines(path):
    return path.read_text(encoding="utf-8").splitlines()


def test_launch_checklist_items_are_honest_about_their_state():
    lines = _lines(DOCS / "launch-checklist.md")
    items = [ln for ln in lines if re.match(r"\s*- \[[ xX]\]", ln)]
    assert len(items) >= 25
    done = 0
    for ln in items:
        if re.match(r"\s*- \[ \]", ln):
            assert "NOT DONE" in ln, f"unchecked item without NOT DONE: {ln}"
        else:
            # A checked item is allowed only when it states a date, so it can be audited.
            assert re.search(r"DONE \(\d{4}-\d{2}-\d{2}\)", ln), f"checked item without a date: {ln}"
            assert "NOT DONE" not in ln, f"checked item that says NOT DONE: {ln}"
            done += 1
    # Only the three items that really happened on 2026-11-29: the PyPI release, the
    # Marketplace listing and the GitHub Pages deployment.
    assert done <= 3, "more items checked than were actually done"


def test_launch_checklist_covers_the_spec_section_14_off_repo_items():
    text = (DOCS / "launch-checklist.md").read_text(encoding="utf-8")
    for needle in ("PyPI", "GitHub Marketplace", "MCP", "awesome", "Show HN", "Reddit",
                   "Product Hunt", "dev.to", "Hashnode", "Medium", "LinkedIn", "Bengali",
                   "YouTube", "Bangladesh", "48-hour", "48 h", "sameAs", "Discussions",
                   "State of GEO"):
        assert needle in text, needle


def test_launch_checklist_forbids_fake_engagement_and_prewritten_copy():
    text = (DOCS / "launch-checklist.md").read_text(encoding="utf-8").lower()
    for needle in ("no fake stars", "purchased engagement", "sock-puppet", "no spam"):
        assert needle in text, needle
    assert "no pre-written post copy" in text


def test_launch_checklist_links_only_verified_rule_pages():
    text = (DOCS / "launch-checklist.md").read_text(encoding="utf-8")
    urls = set(re.findall(r"https?://[^\s)>\]`]+", text))
    allowed = {
        "https://news.ycombinator.com/showhn.html",
        ("https://docs.github.com/en/actions/sharing-automations/creating-actions/"
         "publishing-actions-in-github-marketplace"),
        "https://packaging.python.org/en/latest/tutorials/packaging-projects/",
        "https://help.producthunt.com/en/collections/19793093-launch-guide",
        "https://github.com/bemoshiur/OmniRank",
        "https://bemoshiur.github.io/OmniRank/",
    }
    assert urls <= allowed, urls - allowed


def test_state_of_geo_docs_state_the_method_and_that_no_data_exists():
    base = DOCS / "state-of-geo"
    text = "\n".join(p.read_text(encoding="utf-8") for p in sorted(base.glob("*.md")))
    low = text.lower()
    for needle in ("sampling frame", "opt-in", "selection bias", "cc by 4.0",
                   "dataset not yet collected", "dataset schema", "500", "manifest.json",
                   "aggregate.py", "cost_comparison.py", "not measured yet"):
        assert needle in low, needle
    assert not re.search(r"\b\d+(\.\d+)?\s?% of (sites|websites)", low)


def test_state_of_geo_schema_doc_lists_every_dataset_column():
    text = (DOCS / "state-of-geo" / "dataset-schema.md").read_text(encoding="utf-8")
    cols, _ = agg.dataset_rows([])
    for col in cols:
        if not col.startswith("f."):
            assert f"`{col}`" in text, col
    assert "`f.<finding id>`" in text


def test_integration_notes_have_the_three_sections():
    text = (DOCS / "integration" / "pages.md").read_text(encoding="utf-8")
    for needle in ("CHANGELOG", "README", "ROADMAP", "AGENTS.md", "CLI registration"):
        assert needle in text, needle
    assert "UNVERIFIED" in text


def test_pages_deployment_instructions_are_correct_and_the_example_is_inert():
    notes = (DOCS / "integration" / "pages.md").read_text(encoding="utf-8")
    assert "source to the `docs/site` folder" not in notes
    assert "only offers `/` or `/docs`" in notes
    assert "GitHub Actions" in notes and "pages-deploy.workflow.yml.example" in notes
    assert "assume the site is served at https://bemoshiur.github.io/OmniRank/" in notes
    example = DOCS / "integration" / "pages-deploy.workflow.yml.example"
    text = example.read_text(encoding="utf-8")
    assert "path: docs/site" in text and "UNRUN" in text
    assert "actions/deploy-pages" in text and "actions/upload-pages-artifact" in text
    # nothing may deploy by itself
    assert [p.name for p in (ROOT / ".github" / "workflows").glob("*pages*")] == ["pages.yml"]
    assert example.suffix == ".example"


def test_pages_source_instruction_is_correct_and_the_workflow_is_an_unrun_example():
    text = (DOCS / "integration" / "pages.md").read_text(encoding="utf-8")
    assert "source to the `docs/site` folder" not in text
    assert "only offers `/` or `/docs`" in text
    assert "GitHub Actions" in text and "unrun" in text.lower()
    assert "https://bemoshiur.github.io/OmniRank/" in text and "canonical" in text.lower()
    example = DOCS / "integration" / "pages-deploy.workflow.yml.example"
    body = example.read_text(encoding="utf-8")
    assert "path: docs/site" in body and "deploy-pages" in body
    assert "UNRUN" in body
    # The example is the unrun template. The site is now deployed by exactly one live
    # workflow, pages.yml (pinned, least privilege: see the next test); no other workflow
    # may deploy it.
    for wf in (ROOT / ".github" / "workflows").glob("*"):
        if wf.name != "pages.yml":
            assert "deploy-pages" not in wf.read_text(encoding="utf-8"), wf


def test_pages_workflow_is_pinned_and_least_privilege():
    text = (ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.strip().startswith(("- uses:", "uses:")):
            assert re.search(r"@[0-9a-f]{40}\s+#\s*v", line), f"unpinned action: {line}"
    assert "path: docs/site" in text
    assert "contents: read" in text and "pages: write" in text
    # It deploys what is committed; it must never write back to the repository.
    assert "contents: write" not in text
    assert "pull_request" not in text
