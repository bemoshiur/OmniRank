"""Politeness, SSRF, redirect re-validation, budgets and size caps of `omnirank crawl`."""
from __future__ import annotations

import httpx
import pytest
from omnirank.crawl import CrawlConfig, CrawlError, build_report, crawl
from omnirank.crawl.urls import normalize, same_site
from omnirank.mcp_server import EgressPolicy

from ._crawl_site import HOST, SiteTransport, public_resolver

HTML = {"content-type": "text/html"}


def _site(pages: dict) -> SiteTransport:
    full = {"/robots.txt": (200, {"content-type": "text/plain"}, "User-agent: *\nAllow: /\n")}
    full.update({p: (v if isinstance(v, tuple) else (200, HTML, v)) for p, v in pages.items()})
    return SiteTransport(full)


def _run(transport, **kw):
    policy = kw.pop("policy", EgressPolicy(resolver=public_resolver))
    cfg = CrawlConfig(start_url=kw.pop("start", f"{HOST}/"), delay=kw.pop("delay", 0.0), **kw)
    return crawl(cfg, transport=transport, policy=policy, sleep=kw.get("sleep", lambda s: None))


# --- URL handling -----------------------------------------------------------------------

def test_normalize_drops_fragment_default_port_and_lowercases_host():
    assert normalize("HTTPS://Site.TEST:443/a?b=1#frag") == "https://site.test/a?b=1"
    assert normalize("http://site.test") == "http://site.test/"
    assert normalize("/x", base="https://site.test/a/b") == "https://site.test/x"
    assert normalize("mailto:a@b.c") is None
    assert normalize("javascript:alert(1)") is None
    assert normalize("https://user:pw@site.test/") is None


def test_same_site_is_exact_host_either_scheme():
    assert same_site("https://site.test/a", "site.test")
    assert same_site("http://site.test/a", "site.test")
    assert not same_site("https://evil.site.test/a", "site.test")
    assert not same_site("https://site.test.evil/a", "site.test")


# --- SSRF -------------------------------------------------------------------------------

def test_private_start_url_is_refused():
    with pytest.raises(CrawlError, match="not a public address"):
        _run(_site({}), start="http://127.0.0.1/")


def test_start_host_resolving_to_private_address_is_refused():
    with pytest.raises(CrawlError, match="not allowed"):
        _run(_site({}), policy=EgressPolicy(resolver=lambda h: ["10.0.0.5"]))


def test_allow_private_network_permits_local_development():
    t = _site({"/": "<title>t</title>"})
    result = _run(t, policy=EgressPolicy(allow_private=True,
                                          resolver=lambda h: ["127.0.0.1"]))
    assert build_report(result)["summary"]["pages_fetched"] == 1


def test_offsite_redirect_hop_is_recorded_not_followed():
    t = _site({"/": "<a href='/go'>go</a>",
               "/go": (302, {"location": "http://169.254.169.254/latest"}, "")})
    report = build_report(_run(t))
    redirect = next(p for p in report["pages"] if p["url"] == f"{HOST}/go")["redirect"]
    assert redirect["result"] == "offsite"
    assert redirect["final_url"] == "http://169.254.169.254/latest"
    assert not any("169.254" in r for r in t.requests)


def test_each_redirect_hop_is_revalidated_by_the_egress_policy():
    t = _site({"/": "<a href='/a'>a</a>", "/a": (301, {"location": "/b"}, ""),
               "/b": "<title>b</title>"})

    def resolver(host):
        # DNS answer changes once /a has been fetched (rebinding): the hop to /b must be
        # checked again, not trusted because /a was fine.
        return ["10.1.1.1"] if "site.test/a" in t.requests else [_PUBLIC]

    report = build_report(_run(t, policy=EgressPolicy(resolver=resolver)))
    a = next(p for p in report["pages"] if p["url"] == f"{HOST}/a")
    assert a["redirect"]["result"] == "blocked-by-policy"
    assert "site.test/b" not in t.requests


_PUBLIC = "93.184.216.34"


def test_redirect_hop_limit():
    pages = {"/": "<a href='/r0'>r</a>"}
    for i in range(10):
        pages[f"/r{i}"] = (301, {"location": f"/r{i + 1}"}, "")
    t = _site(pages)
    report = build_report(_run(t, max_redirects=3))
    r0 = next(p for p in report["pages"] if p["url"] == f"{HOST}/r0")
    assert r0["redirect"]["result"] == "too-many-hops"
    assert "site.test/r4" not in t.requests and "site.test/r3" in t.requests


def test_redirect_hop_disallowed_by_robots_is_not_fetched():
    t = SiteTransport({
        "/robots.txt": (200, {}, "User-agent: *\nDisallow: /secret\n"),
        "/": (200, HTML, "<a href='/r'>r</a>"),
        "/r": (301, {"location": "/secret"}, ""),
        "/secret": (200, HTML, "x")})
    report = build_report(_run(t))
    r = next(p for p in report["pages"] if p["url"] == f"{HOST}/r")
    assert r["redirect"]["result"] == "blocked-by-robots"
    assert "site.test/secret" not in t.requests


# --- robots.txt -------------------------------------------------------------------------

def test_robots_group_for_omnirank_is_obeyed():
    t = SiteTransport({
        "/robots.txt": (200, {}, ("User-agent: OmniRank\nDisallow: /no\n\n"
                                  "User-agent: *\nDisallow:\n")),
        "/": (200, HTML, "<a href='/no/x'>x</a><a href='/yes'>y</a>"),
        "/no/x": (200, HTML, "x"), "/yes": (200, HTML, "y")})
    report = build_report(_run(t))
    assert "site.test/no/x" not in t.requests and "site.test/yes" in t.requests
    assert report["summary"]["blocked_by_robots"] == 1


def test_robots_5xx_means_crawl_nothing():
    t = SiteTransport({"/robots.txt": (503, {}, "down"), "/": (200, HTML, "x")})
    report = build_report(_run(t))
    assert t.requests == ["site.test/robots.txt"]
    assert report["summary"]["pages_fetched"] == 0
    assert report["robots"]["status"] == 503 and report["robots"]["policy"] == "disallow-all"


def test_robots_404_means_crawl_everything():
    t = SiteTransport({"/": (200, HTML, "<a href='/a'>a</a>"), "/a": (200, HTML, "a")})
    report = build_report(_run(t))
    assert report["robots"]["policy"] == "allow-all"
    assert report["summary"]["pages_fetched"] == 2


def test_unevaluable_robots_rules_are_applied_conservatively(monkeypatch):
    from omnirank import robots
    monkeypatch.setattr(robots, "matcher_supports_longest_match", lambda: False)
    monkeypatch.setattr(robots, "matcher_supports_wildcards", lambda: False)
    t = SiteTransport({
        "/robots.txt": (200, {}, ("User-agent: *\nDisallow: /docs/\nAllow: /docs/pub/\n"
                                  "Disallow: /*.pdf$\n")),
        "/": (200, HTML, ("<a href='/docs/pub/a'>a</a><a href='/f.pdf'>f</a>"
                         "<a href='/f.pdfx'>g</a>")),
        "/docs/pub/a": (200, HTML, "a"), "/f.pdf": (200, HTML, "f"),
        "/f.pdfx": (200, HTML, "g")})
    report = build_report(_run(t))
    # Without a trustworthy longest-match matcher every Disallow wins (over-blocking is
    # the polite direction); '*' and '$' are still honoured.
    assert "site.test/docs/pub/a" not in t.requests
    assert "site.test/f.pdf" not in t.requests
    assert "site.test/f.pdfx" in t.requests
    assert report["robots"]["mode"] == "conservative"


def test_crawl_delay_from_robots_is_honoured():
    sleeps = []
    clock = [0.0]

    def sleep(s):
        sleeps.append(s)
        clock[0] += s

    t = SiteTransport({"/robots.txt": (200, {}, "User-agent: *\nCrawl-delay: 2\n"),
                       "/": (200, HTML, "<a href='/a'>a</a>"), "/a": (200, HTML, "a")})
    cfg = CrawlConfig(start_url=f"{HOST}/", delay=0.5)
    crawl(cfg, transport=t, policy=EgressPolicy(resolver=public_resolver), sleep=sleep,
          now=lambda: clock[0])
    # after robots.txt: sitemap.xml, /, /a and the soft-404 probe, each >= 2 s apart
    assert sum(sleeps) >= 3 * 2 - 1e-9


# --- budgets ----------------------------------------------------------------------------

def _wide_site(n: int) -> SiteTransport:
    links = "".join(f"<a href='/p{i}'>p</a>" for i in range(n))
    pages = {"/": links}
    pages.update({f"/p{i}": f"<title>{i}</title>" for i in range(n)})
    return _site(pages)


def test_max_urls_budget():
    report = build_report(_run(_wide_site(30), max_urls=10))
    assert report["summary"]["pages_fetched"] == 10
    assert report["budget"]["exhausted"] == "max-urls"


def test_max_depth_budget():
    pages = {"/": "<a href='/d1'>x</a>", "/d1": "<a href='/d2'>x</a>",
             "/d2": "<a href='/d3'>x</a>", "/d3": "x"}
    t = _site(pages)
    _run(t, max_depth=2)
    assert "site.test/d2" in t.requests and "site.test/d3" not in t.requests


def test_time_budget():
    clock = [0.0]

    def now():
        clock[0] += 1.0
        return clock[0]

    t = _wide_site(50)
    cfg = CrawlConfig(start_url=f"{HOST}/", delay=0.0, max_seconds=10)
    report = build_report(crawl(cfg, transport=t, policy=EgressPolicy(resolver=public_resolver),
                                sleep=lambda s: None, now=now))
    assert report["budget"]["exhausted"] == "time"
    assert report["summary"]["pages_fetched"] < 50


def test_per_page_byte_cap_marks_page_truncated_and_does_not_parse_it():
    big = "<a href='/hidden'>h</a>" + "x" * 5000
    t = _site({"/": big, "/hidden": "h"})
    report = build_report(_run(t, max_page_bytes=1000))
    home = report["pages"][0]
    assert home["truncated"] is True
    assert "site.test/hidden" not in t.requests


def test_total_byte_budget():
    report = build_report(_run(_wide_site(40), max_total_bytes=600))
    assert report["budget"]["exhausted"] == "bytes"


def test_concurrency_is_capped():
    with pytest.raises(ValueError):
        CrawlConfig(start_url=f"{HOST}/", concurrency=99)


def test_transport_errors_are_recorded_not_raised():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/":
            return httpx.Response(200, headers=HTML, text="<a href='/boom'>b</a>")
        raise httpx.ConnectError("refused", request=request)

    report = build_report(_run(httpx.MockTransport(handler)))
    boom = next(p for p in report["pages"] if p["url"] == f"{HOST}/boom")
    assert boom["status"] == 0 and "refused" in boom["error"]
    assert report["summary"]["broken_links"] == 1


def test_non_html_is_recorded_but_not_parsed():
    t = _site({"/": "<a href='/f.pdf'>pdf</a>",
               "/f.pdf": (200, {"content-type": "application/pdf"}, "%PDF <a href='/x'>")})
    report = build_report(_run(t))
    pdf = next(p for p in report["pages"] if p["url"] == f"{HOST}/f.pdf")
    assert pdf["content_type"] == "application/pdf" and pdf["title"] is None
    assert "site.test/x" not in t.requests


def test_hostile_sitemap_with_doctype_is_refused():
    t = SiteTransport({
        "/robots.txt": (200, {}, "User-agent: *\nAllow: /\n"),
        "/sitemap.xml": (200, {}, ("<?xml version='1.0'?><!DOCTYPE x [<!ENTITY a 'aaaa'>]>"
                                  "<urlset><url><loc>&a;</loc></url></urlset>")),
        "/": (200, HTML, "x")})
    report = build_report(_run(t))
    assert report["sitemap"]["problems"][0]["problem"] == "unsafe"
    assert report["summary"]["sitemap_urls"] == 0


def test_sitemap_index_is_followed_one_level():
    t = SiteTransport({
        "/robots.txt": (200, {}, "User-agent: *\nAllow: /\n"),
        "/sitemap.xml": (200, {}, ("<sitemapindex xmlns='http://www.sitemaps.org/schemas/"
                                  "sitemap/0.9'><sitemap><loc>https://site.test/s1.xml</loc>"
                                  "</sitemap></sitemapindex>")),
        "/s1.xml": (200, {}, ("<urlset xmlns='http://www.sitemaps.org/schemas/sitemap/0.9'>"
                             "<url><loc>https://site.test/only</loc></url></urlset>")),
        "/": (200, HTML, "x"), "/only": (200, HTML, "o")})
    report = build_report(_run(t))
    assert report["summary"]["sitemap_urls"] == 1
    assert report["summary"]["orphans"] == 1


def test_text_from_pages_is_stripped_of_terminal_controls():
    t = _site({"/": "<title>a\x1b[31mred\x07</title>"})
    report = build_report(_run(t))
    assert report["pages"][0]["title"] == "a[31mred"


def test_soft_404_probe_that_returns_200_is_reported():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, headers=HTML, text="<title>Welcome</title>")

    report = build_report(_run(httpx.MockTransport(handler)))
    assert report["soft404_probe"]["status"] == 200
    assert any(i["id"] == "crawl.soft404.site" for i in report["issues"])


# --- nofollow, external checks, the real transport ----------------------------------------

def test_nofollow_links_and_pages_are_recorded_but_not_followed():
    t = _site({"/": "<a href='/nf' rel='NoFollow'>a</a><a href='/meta'>b</a>",
               "/meta": "<meta name='robots' content='noindex, nofollow'><a href='/deep'>d</a>",
               "/nf": "x", "/deep": "x"})
    report = build_report(_run(t))
    assert "site.test/nf" not in t.requests and "site.test/deep" not in t.requests
    assert {(lk["source"], lk["target"]) for lk in report["links"]} == {
        (f"{HOST}/", f"{HOST}/nf"), (f"{HOST}/", f"{HOST}/meta"),
        (f"{HOST}/meta", f"{HOST}/deep")}


def test_x_robots_tag_noindex_makes_a_page_non_indexable():
    t = _site({"/": (200, {"content-type": "text/html", "x-robots-tag": "googlebot: noindex"},
                     "<title>t</title>")})
    report = build_report(_run(t))
    assert report["pages"][0]["indexable"] is False and report["summary"]["noindex"] == 1


def test_external_links_are_not_requested_by_default():
    t = _site({"/": "<a href='https://ext.test/a'>a</a>"})
    _run(t)
    assert not any(r.startswith("ext.test") for r in t.requests)


def _multi_host(handler_pages: dict):
    def handler(request):
        key = f"{request.url.host}{request.url.raw_path.decode()}"
        requests.append(key)
        status, body = handler_pages.get(key, (404, "nf"))
        return httpx.Response(status, headers=HTML, text=body)
    requests: list[str] = []
    return httpx.MockTransport(handler), requests


def test_check_external_caps_per_host_obeys_robots_and_policy():
    links = "".join(f"<a href='https://ext.test/p{i}'>e</a>" for i in range(5))
    links += "<a href='https://ext.test/private/x'>p</a><a href='https://evil.test/x'>i</a>"
    pages = {"site.test/": (200, links), "ext.test/robots.txt": (200, ("User-agent: *\n"
                                                                      "Disallow: /private\n")),
             "ext.test/p0": (200, "ok"), "ext.test/p1": (404, "gone")}
    transport, requests = _multi_host(pages)

    def resolver(host):
        return ["10.0.0.9"] if host == "evil.test" else [_PUBLIC]

    cfg = CrawlConfig(start_url=f"{HOST}/", delay=0.0, check_external=True,
                      external_per_host=2)
    report = build_report(crawl(cfg, transport=transport,
                                policy=EgressPolicy(resolver=resolver), sleep=lambda s: None))
    assert [e["url"] for e in report["external"]] == [
        "https://ext.test/p0", "https://ext.test/p1", "https://evil.test/x"]
    assert "ext.test/p2" not in requests                       # per-host cap of 2
    assert not any(r.startswith("evil.test") for r in requests)  # SSRF policy
    assert report["external"][2]["result"] == "blocked-by-policy"
    assert any(i["id"] == "crawl.link.broken-external" and "p1" in i["observed"]
               for i in report["issues"])


def test_cli_uses_the_guarded_transport_of_the_mcp_server():
    from omnirank.crawl import runner
    from omnirank.mcp_server import GuardedTransport
    transport = runner._make_transport(runner._make_policy(False))
    try:
        assert isinstance(transport, GuardedTransport)
    finally:
        transport.close()
    assert runner._make_policy(False).allow_private is False
