"""Custom extraction (CSS / XPath / regex), hostile-regex budget, renderer, exports."""
from __future__ import annotations

import csv
import io
import json
import time

import pytest
from omnirank.crawl import CrawlConfig, build_report, crawl
from omnirank.crawl.custom import ExtractError, RegexRunner, parse_extractor
from omnirank.crawl.export import to_csv_pages, to_sarif_report
from omnirank.crawl.render import RenderUnavailable, playwright_renderer
from omnirank.mcp_server import EgressPolicy

from ._crawl_site import HOST, SiteTransport, build_site, public_resolver

HTML = {"content-type": "text/html"}


def _run(transport, **kw):
    cfg = CrawlConfig(start_url=f"{HOST}/", delay=0.0, **kw.pop("cfg", {}))
    return crawl(cfg, transport=transport, policy=EgressPolicy(resolver=public_resolver),
                 sleep=lambda s: None, **kw)


# --- parsing the --extract spec -----------------------------------------------------------

def test_parse_extractor_kinds():
    assert parse_extractor("price=css:.price").kind == "css"
    assert parse_extractor("sku=xpath://span[@class='sku']/text()").kind == "xpath"
    e = parse_extractor("year=regex:20\\d\\d")
    assert (e.name, e.kind, e.expr) == ("year", "regex", "20\\d\\d")


@pytest.mark.parametrize("bad", ["noequals", "=css:a", "x=foo:bar", "x=css:", "bad name=css:a",
                                 "x=regex:(a", "x=xpath:///[", "x=css:a[", "x=regex:" + "a" * 600,
                                 "x=regex:(a)\\1"])
def test_parse_extractor_rejects_bad_specs(bad):
    with pytest.raises(ExtractError):
        parse_extractor(bad)


def test_custom_extraction_on_fixture():
    extractors = [parse_extractor("price=css:.price"),
                  parse_extractor("sku=xpath://span[@class='sku']/text()"),
                  parse_extractor("year=regex:20\\d\\d")]
    report = build_report(_run(SiteTransport(build_site()), extractors=extractors))
    item3 = next(p for p in report["pages"] if p["url"] == f"{HOST}/products/item-3")
    assert item3["extract"] == {"price": ["$3.99"], "sku": ["SKU-3"], "year": ["2024"]}
    home = next(p for p in report["pages"] if p["url"] == f"{HOST}/")
    assert home["extract"] == {"price": [], "sku": [], "year": []}


def test_hostile_regex_is_stopped_by_the_time_budget():
    runner = RegexRunner(budget_seconds=0.5)
    try:
        start = time.monotonic()
        out = runner.findall("(a+)+$", "a" * 40 + "!")
        elapsed = time.monotonic() - start
    finally:
        runner.close()
    assert out is None                 # None = timed out, never a guess
    assert elapsed < 10


def test_regex_runner_returns_matches_and_caps_them():
    runner = RegexRunner(budget_seconds=5)
    try:
        assert runner.findall("b(\\d)", "b1 b2 b3") == ["1", "2", "3"]
        assert len(runner.findall("x", "x" * 1000)) == 100
    finally:
        runner.close()


def test_regex_timeouts_are_reported_per_page():
    pages = {"/robots.txt": (200, {}, "User-agent: *\nAllow: /\n"),
             "/": (200, HTML, "<p>" + "a" * 40 + "!</p>")}
    ex = [parse_extractor("bad=regex:(a+)+$")]
    report = build_report(_run(SiteTransport(pages), extractors=ex, regex_budget=0.5))
    assert report["pages"][0]["extract"]["bad"] is None
    assert report["pages"][0]["extract_errors"] == {"bad": "timeout"}


# --- rendering ----------------------------------------------------------------------------

class FakeRenderer:
    """Stands in for a browser: appends a link that only exists after JavaScript runs."""

    def __init__(self):
        self.calls = []

    def render(self, url: str, html: str) -> str:
        self.calls.append(url)
        return html.replace("</body>", "<a href='/js-only'>js</a><p>more words added</p>"
                                       "</body>")

    def close(self):
        pass


def test_renderer_output_drives_link_discovery():
    pages = {"/robots.txt": (200, {}, "User-agent: *\nAllow: /\n"),
             "/": (200, HTML, "<html><body><main><p>raw text</p></main></body></html>"),
             "/js-only": (200, HTML, "<html><body>js page</body></html>")}
    renderer = FakeRenderer()
    t = SiteTransport(pages)
    report = build_report(_run(t, renderer=renderer))
    assert "site.test/js-only" in t.requests
    home = report["pages"][0]
    assert home["raw_word_count"] == 2 and home["word_count"] == 2   # main unchanged
    assert home["rendered"] is True
    assert renderer.calls[0] == f"{HOST}/"


def test_without_renderer_js_links_are_not_seen():
    pages = {"/robots.txt": (200, {}, "User-agent: *\nAllow: /\n"),
             "/": (200, HTML, "<html><body><p>raw</p></body></html>")}
    t = SiteTransport(pages)
    _run(t)
    assert "site.test/js-only" not in t.requests


def test_playwright_missing_gives_install_guidance(monkeypatch):
    import importlib.util
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    with pytest.raises(RenderUnavailable, match="pip install playwright"):
        playwright_renderer(EgressPolicy(resolver=public_resolver))


# --- exports ------------------------------------------------------------------------------

def _tiny_report():
    pages = {"/robots.txt": (200, {}, "User-agent: *\nAllow: /\n"),
             "/": (200, HTML, ("<title>=HYPERLINK(\"http://x\")</title>"
                              "<meta name='description' content='+cmd'>"
                              "<a href='/x'>x</a>")),
             "/x": (404, HTML, "<title>-1</title>")}
    return build_report(_run(SiteTransport(pages)))


def test_csv_cells_cannot_start_a_formula():
    text = to_csv_pages(_tiny_report())
    rows = list(csv.DictReader(io.StringIO(text)))
    home = rows[0]
    assert home["title"] == "'=HYPERLINK(\"http://x\")"
    assert home["description"] == "'+cmd"
    for row in rows:
        for value in row.values():
            assert not value or value[0] not in "=+-@\t\r"


def test_sarif_export_carries_crawl_issues():
    sarif = to_sarif_report(_tiny_report())
    json.dumps(sarif)
    results = sarif["runs"][0]["results"]
    assert any(r["ruleId"] == "crawl.link.broken" for r in results)
    assert sarif["version"] == "2.1.0"
