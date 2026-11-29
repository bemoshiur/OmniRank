"""Acceptance: crawling the 55-page fixture site gives the hand-computed counts.

Every number below is worked out from the page list in tests/_crawl_site.py, not from
the crawler's output. The arithmetic is in the comment next to each assertion.
"""
from __future__ import annotations

import pytest
from omnirank import __version__
from omnirank.crawl import CrawlConfig, build_report, crawl
from omnirank.mcp_server import EgressPolicy

from ._crawl_site import HOST, SiteTransport, build_site, public_resolver


@pytest.fixture(scope="module")
def fixture_run():
    transport = SiteTransport(build_site())
    cfg = CrawlConfig(start_url=f"{HOST}/", delay=0.0)
    result = crawl(cfg, transport=transport,
                   policy=EgressPolicy(resolver=public_resolver), sleep=lambda s: None)
    return transport, result, build_report(result)


def _page(report, path):
    return next(p for p in report["pages"] if p["url"] == f"{HOST}{path}")


def test_fetched_page_count_and_status_distribution(fixture_run):
    _, _, report = fixture_run
    s = report["summary"]
    # 58 served paths - robots.txt - sitemap.xml - /private/secret (robots) = 55
    assert s["pages_fetched"] == 55
    # 200: /, /about, /blog/, 20 posts, /products/, 15 items, /en/, /bn/, /en/guide,
    #      /bn/guide, /discontinued, /orphan-1, /orphan-2 = 46
    # 301: /old, /chain-1, /chain-2, /chain-3 = 4;  302: /loop-a, /loop-b = 2
    # 404: /missing, /gone = 2;  500: /error = 1
    assert s["status_counts"] == {"200": 46, "301": 4, "302": 2, "404": 2, "500": 1}


def test_requests_are_polite_and_identified(fixture_run):
    transport, _, _ = fixture_run
    assert "site.test/private/secret" not in transport.requests
    assert transport.user_agents == {(f"OmniRank/{__version__} "
                                     "(+https://github.com/bemoshiur/OmniRank)")}
    # never fetched twice: 55 pages + robots.txt + sitemap.xml + one soft-404 probe
    assert len(transport.requests) == 58
    assert len(set(transport.requests)) == 58
    assert not any(r.startswith("external.test") for r in transport.requests)


def test_redirect_chains_and_loops(fixture_run):
    _, _, report = fixture_run
    s = report["summary"]
    assert s["redirects"] == 3            # /old, /chain-1, /loop-a are linked and redirect
    assert s["redirect_chains"] == 1      # /chain-1: 3 hops
    assert s["redirect_loops"] == 1       # /loop-a -> /loop-b -> /loop-a
    chain = _page(report, "/chain-1")["redirect"]
    assert [h["url"] for h in chain["chain"]] == [
        f"{HOST}/chain-1", f"{HOST}/chain-2", f"{HOST}/chain-3", f"{HOST}/about"]
    assert [h["status"] for h in chain["chain"]] == [301, 301, 301, 200]
    assert chain["result"] == "ok" and chain["hops"] == 3
    assert _page(report, "/loop-a")["redirect"]["result"] == "loop"
    assert _page(report, "/old")["redirect"]["final_url"] == f"{HOST}/about"


def test_broken_links_orphans_and_sitemap_diff(fixture_run):
    _, _, report = fixture_run
    s = report["summary"]
    # home->/missing (404), home->/error (500), /about->/gone (404)
    assert s["broken_links"] == 3
    assert s["orphans"] == 2              # /orphan-1, /orphan-2: in sitemap, no inbound link
    assert s["sitemap_urls"] == 18        # 8 listed + post-1..10
    assert s["sitemap_offsite_ignored"] == 1   # https://other.test/x
    assert s["sitemap_not_linked"] == 2   # the two orphans
    # 46 OK pages - 18 in sitemap - item-15 (noindex) = 27
    assert s["crawled_not_in_sitemap"] == 27
    assert s["sitemap_url_not_ok"] == 0
    orphan_ids = sorted(i["url"] for i in report["issues"] if i["id"] == "crawl.orphan")
    assert orphan_ids == [f"{HOST}/orphan-1", f"{HOST}/orphan-2"]


def test_duplicates(fixture_run):
    _, _, report = fixture_run
    s = report["summary"]
    assert s["exact_duplicate_groups"] == 1       # post-1 == post-20 (<main>)
    assert s["near_duplicate_pairs"] == 1         # post-2 ~ post-19, Jaccard 54/58
    assert s["duplicate_title_groups"] == 1       # "Post 1" twice
    assert s["duplicate_description_groups"] == 1  # post-3, post-4
    near = report["duplicates"]["near"][0]
    assert sorted(near["urls"]) == [f"{HOST}/blog/post-19", f"{HOST}/blog/post-2"]
    assert near["jaccard"] == pytest.approx(54 / 58, abs=1e-4)
    exact = report["duplicates"]["exact"][0]
    assert sorted(exact) == [f"{HOST}/blog/post-1", f"{HOST}/blog/post-20"]


def test_hreflang_soft404_robots_external_images(fixture_run):
    _, _, report = fixture_run
    s = report["summary"]
    assert s["hreflang_invalid"] == 1            # "english" on /en/guide
    assert s["hreflang_non_reciprocal"] == 1     # /en/guide -> /bn/guide, no return
    assert s["hreflang_bad_target"] == 0
    assert s["soft_404"] == 1                    # /discontinued
    assert report["soft404_probe"]["status"] == 404
    assert s["blocked_by_robots"] == 1           # /private/secret
    assert s["external_links"] == 1              # https://external.test/x
    assert s["images_missing_alt"] == 1          # /a.png on home
    assert s["images_missing_dimensions"] == 1   # /b.png on home
    assert s["noindex"] == 1                     # item-15


def test_link_graph_degrees_and_depth(fixture_run):
    _, _, report = fixture_run
    assert report["summary"]["max_depth"] == 3   # / -> chain-1 -> chain-2 -> chain-3
    assert report["summary"]["unreachable"] == 2  # the orphans
    assert _page(report, "/")["out_degree"] == 12
    assert _page(report, "/blog/")["in_degree"] == 21   # home + 20 posts
    assert _page(report, "/blog/post-1")["in_degree"] == 1
    assert _page(report, "/blog/post-20")["in_degree"] == 2
    assert _page(report, "/blog/post-7")["depth"] == 2
    assert _page(report, "/orphan-1")["depth"] is None
    assert _page(report, "/chain-3")["depth"] == 3


def test_per_page_extraction(fixture_run):
    _, _, report = fixture_run
    home = _page(report, "/")
    assert home["title"] == "Home" and home["h1"] == ["Welcome"]
    assert home["description"] == "Home page"
    ext = [link for link in report["links"] if not link["internal"]]
    assert ext == [{"source": f"{HOST}/", "target": "https://external.test/x",
                    "text": "ext", "rel": ["nofollow", "noopener"], "internal": False}]
    about = _page(report, "/about")
    assert about["canonical"] == f"{HOST}/about"
    bn = _page(report, "/bn/")
    assert bn["title"] == "বাংলা হোম"
    assert bn["word_count"] == 6      # এটি বাংলা ভাষার একটি পাতা + link text গাইড
    assert {h["lang"] for h in bn["hreflang"]} == {"bn", "en"}
    item = _page(report, "/products/item-15")
    assert item["meta_robots"] == "noindex" and item["indexable"] is False
