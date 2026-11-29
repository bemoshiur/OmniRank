"""Review fixes (C1, I1-I6, M1-M10): hostile redirects, robots redirects, decode bombs,
near-duplicate speed, render guard, robots speed, hreflang targets, URL normalisation,
killable XPath/CSS, size caps, link memory, canonical/hreflang/orphan analysis, CSV."""
from __future__ import annotations

import gzip
import time
import tracemalloc
import zlib

import httpx
import pytest
from omnirank.crawl import CrawlConfig, analyze, build_report, crawl, crawler
from omnirank.crawl.custom import ExtractError, ExtractRunner, parse_extractor
from omnirank.crawl.export import safe_cell
from omnirank.crawl.fetcher import ACCEPT_ENCODING, Fetcher, RateLimiter
from omnirank.crawl.robotsgate import RobotsGate
from omnirank.crawl.urls import normalize
from omnirank.mcp_server import EgressPolicy

from ._crawl_site import HOST, SiteTransport, public_resolver

HTML = {"content-type": "text/html"}
PUBLIC = "93.184.216.34"


def _site(pages: dict) -> SiteTransport:
    full = {"/robots.txt": (200, {"content-type": "text/plain"}, "User-agent: *\nAllow: /\n")}
    full.update({p: (v if isinstance(v, tuple) else (200, HTML, v)) for p, v in pages.items()})
    return SiteTransport(full)


def _run(transport, policy=None, **kw):
    renderer = kw.pop("renderer", None)
    cfg = CrawlConfig(start_url=kw.pop("start", f"{HOST}/"), delay=0.0, **kw)
    return crawl(cfg, transport=transport,
                 policy=policy or EgressPolicy(resolver=public_resolver),
                 sleep=lambda s: None, renderer=renderer)


def _page(report, url):
    return next(p for p in report["pages"] if p["url"] == url)


class UrlTransport(httpx.MockTransport):
    """Keyed by the FULL url (scheme matters); records every requested URL."""

    def __init__(self, pages: dict):
        self.pages, self.requests = pages, []
        super().__init__(self._handle)

    def _handle(self, request):
        url = str(request.url)
        self.requests.append(url)
        if url not in self.pages:
            return httpx.Response(404, headers=HTML, text="nf")
        status, headers, body = self.pages[url]
        if isinstance(body, bytes):
            return httpx.Response(status, headers=headers, content=body)
        return httpx.Response(status, headers=headers, text=body)


class _Chunked(httpx.SyncByteStream):
    def __init__(self, data: bytes, size: int = 65536):
        self.data, self.size = data, size

    def __iter__(self):
        for i in range(0, len(self.data), self.size):
            yield self.data[i:i + self.size]


def _fetcher(transport, max_bytes=1000):
    return Fetcher(transport, EgressPolicy(resolver=public_resolver),
                   limiter=RateLimiter(0, sleep=lambda s: None, now=lambda: 0.0),
                   max_bytes=max_bytes, timeout=5)


# --- C1: hostile Location headers never kill the crawl -------------------------------------------

@pytest.mark.parametrize("location", [
    "mailto:x@y", "javascript:alert(1)", "data:text/html,hi", "/a\x00b",
    "https://site.test/" + "a" * 100_000, "https://site.test/caf\xe9",
])
def test_hostile_redirect_location_is_recorded_not_raised(location):
    raw = location.encode("latin-1")

    def handler(request):
        path = request.url.path
        if path == "/robots.txt":
            return httpx.Response(404)
        if path == "/":
            return httpx.Response(200, headers=HTML, text="<a href='/r'>r</a><a href='/ok'>o</a>")
        if path == "/r":
            return httpx.Response(302, headers=[(b"location", raw)])
        return httpx.Response(200, headers=HTML, text="fine")

    report = build_report(_run(httpx.MockTransport(handler)))
    r = _page(report, f"{HOST}/r")
    assert r["status"] == 302
    assert r["redirect"]["result"] in ("invalid-location", "offsite", "ok")
    assert _page(report, f"{HOST}/ok")["status"] == 200


def test_unexpected_error_still_writes_a_report_and_exits_one(tmp_path, monkeypatch, capsys):
    from omnirank import cli
    from omnirank.crawl import runner

    def handler(request):
        if request.url.path == "/boom":
            raise RuntimeError("unexpected transport failure")
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, headers=HTML, text="<a href='/boom'>b</a>")

    monkeypatch.setattr(runner, "_make_transport", lambda policy: httpx.MockTransport(handler))
    monkeypatch.setattr(runner, "_make_policy",
                        lambda allow_private, **kw: EgressPolicy(resolver=public_resolver))
    monkeypatch.setattr(runner, "_sleep", lambda s: None)
    monkeypatch.chdir(tmp_path)
    assert cli.main(["crawl", f"{HOST}/", "--out", "o", "--delay", "0"]) == 1
    captured = capsys.readouterr()
    assert "Traceback" not in captured.err and "stopped by an unexpected error" in captured.err
    import json
    data = json.loads((tmp_path / "o" / "crawl.json").read_text())
    assert data["aborted"] and data["summary"]["pages_fetched"] >= 1


# --- I1: robots.txt redirects (RFC 9309 2.3.1.2) ------------------------------------------------

def test_robots_redirect_http_to_https_is_followed_and_obeyed():
    t = UrlTransport({
        "http://site.test/robots.txt": (301, {"location": "https://site.test/robots.txt"}, ""),
        "https://site.test/robots.txt": (200, {}, "User-agent: *\nDisallow: /x\n"),
        "http://site.test/": (200, HTML, "<a href='/x'>x</a><a href='/y'>y</a>"),
        "http://site.test/y": (200, HTML, "y")})
    report = build_report(_run(t, start="http://site.test/"))
    assert report["robots"]["policy"] == "rules"
    assert report["robots"]["redirects"] == ["https://site.test/robots.txt"]
    assert "http://site.test/x" not in t.requests and "http://site.test/y" in t.requests


def test_robots_redirect_loop_means_unavailable_so_allow_all():
    t = UrlTransport({
        f"{HOST}/robots.txt": (301, {"location": "/r2"}, ""),
        f"{HOST}/r2": (301, {"location": "/robots.txt"}, ""),
        f"{HOST}/": (200, HTML, "x")})
    report = build_report(_run(t))
    assert (report["robots"]["policy"], report["robots"]["reason"]) == \
        ("allow-all", "redirect-loop")
    assert f"{HOST}/" in t.requests


def test_robots_more_than_five_redirects_means_unavailable():
    pages = {f"{HOST}/robots.txt": (301, {"location": "/r1"}, "")}
    for i in range(1, 8):
        pages[f"{HOST}/r{i}"] = (301, {"location": f"/r{i + 1}"}, "")
    t = UrlTransport(pages)
    report = build_report(_run(t))
    assert (report["robots"]["policy"], report["robots"]["reason"]) == \
        ("allow-all", "too-many-redirects")
    assert f"{HOST}/r5" in t.requests and f"{HOST}/r6" not in t.requests


def test_robots_redirect_hop_refused_by_egress_policy_means_disallow_all():
    t = UrlTransport({f"{HOST}/robots.txt": (301, {"location": "https://internal.test/r"}, ""),
                      f"{HOST}/": (200, HTML, "x")})
    policy = EgressPolicy(resolver=lambda h: ["10.0.0.1"] if h == "internal.test" else [PUBLIC])
    report = build_report(_run(t, policy=policy))
    assert report["robots"]["policy"] == "disallow-all"
    assert not any("internal.test" in r for r in t.requests)


# --- I2 / M5: decode bombs, raw cap, Content-Length ----------------------------------------------

def test_requests_ask_for_identity_encoding():
    seen = []

    def handler(request):
        seen.append(request.headers.get("accept-encoding"))
        return httpx.Response(200, text="ok")

    _fetcher(httpx.MockTransport(handler)).get(f"{HOST}/")
    assert seen == [ACCEPT_ENCODING] == ["identity"]


@pytest.mark.parametrize("encoding,make", [
    ("gzip", lambda b: gzip.compress(b, 9)),
    ("deflate", lambda b: zlib.compress(b, 9)),
])
def test_compression_bomb_is_decoded_incrementally_up_to_the_cap(encoding, make):
    bomb = make(b"\0" * 60_000_000)
    t = httpx.MockTransport(lambda r: httpx.Response(
        200, headers={"content-encoding": encoding, "content-type": "text/html"},
        stream=_Chunked(bomb)))
    tracemalloc.start()
    resp = _fetcher(t, max_bytes=100_000).get(f"{HOST}/")
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert resp.truncated is True and len(resp.body) <= 100_000
    assert peak < 8_000_000


def test_stacked_encodings_are_refused_without_decoding():
    inner = gzip.compress(b"\0" * 200_000_000, 9)
    body = gzip.compress(inner, 9)
    t = httpx.MockTransport(lambda r: httpx.Response(
        200, headers={"content-encoding": "gzip, gzip", "content-type": "text/html"},
        stream=_Chunked(body)))
    tracemalloc.start()
    resp = _fetcher(t).get(f"{HOST}/")
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert resp.skipped == "unsupported-encoding" and resp.body == b""
    assert peak < 8_000_000


@pytest.mark.parametrize("encoding", ["br", "zstd", "compress"])
def test_unknown_encodings_are_refused(encoding):
    t = httpx.MockTransport(lambda r: httpx.Response(
        200, headers={"content-encoding": encoding}, content=b"xx"))
    assert _fetcher(t).get(f"{HOST}/").skipped == "unsupported-encoding"


def test_lying_content_length_is_still_capped():
    t = httpx.MockTransport(lambda r: httpx.Response(
        200, headers={"content-length": "10", "content-type": "text/html"},
        stream=_Chunked(b"x" * 50_000, 4096)))
    resp = _fetcher(t, max_bytes=1000).get(f"{HOST}/")
    assert resp.truncated is True and len(resp.body) <= 1000


def test_server_ignoring_accept_encoding_still_works():
    body = gzip.compress(b"<html><title>Hi</title><body><a href='/a'>a</a></body></html>")
    t = UrlTransport({f"{HOST}/robots.txt": (404, {}, ""),
                      f"{HOST}/": (200, {"content-type": "text/html",
                                         "content-encoding": "gzip"}, body),
                      f"{HOST}/a": (200, HTML, "a")})
    report = build_report(_run(t))
    assert _page(report, f"{HOST}/")["title"] == "Hi"
    assert f"{HOST}/a" in t.requests


def test_page_over_the_cap_is_too_large_not_broken():
    t = _site({"/": "<a href='/big'>big</a>", "/big": "x" * 10_000})
    report = build_report(_run(t, max_page_bytes=2000))
    big = _page(report, f"{HOST}/big")
    assert big["skipped"] == "too-large" and big["status"] == 200
    assert report["summary"]["broken_links"] == 0


def test_transport_size_refusal_maps_to_too_large_and_generic_wording():
    def handler(request):
        raise httpx.ReadError("response body larger than 5 bytes; refused by omnirank mcp",
                              request=request)

    resp = _fetcher(httpx.MockTransport(handler)).get(f"{HOST}/")
    assert resp.skipped == "too-large" and "mcp" not in (resp.error or "")

    def blocked(request):
        raise httpx.ConnectError("blocked by omnirank mcp egress policy: nope",
                                 request=request)

    resp = _fetcher(httpx.MockTransport(blocked)).get(f"{HOST}/")
    assert "mcp" not in resp.error and "egress policy" in resp.error


def test_cli_policy_follows_timeout_and_per_request_cap():
    from omnirank.crawl import runner
    p = runner._make_policy(False, max_bytes=7000, timeout=9)
    assert p.fetch_deadline == 9
    assert p.max_response_bytes == 5_000_000      # the larger of page cap and sitemap cap
    p = runner._make_policy(False, max_bytes=20_000_000, timeout=9)
    assert p.max_response_bytes == 20_000_000


# --- I3: near-duplicate speed ------------------------------------------------------------------

def _templated(n: int, unique: int = 60):
    template = [f"tpl{i}" for i in range(150)]
    pages = [(f"{HOST}/p{k}", template + [f"u{k}x{i}" for i in range(unique)])
             for k in range(n)]
    pages.append((f"{HOST}/twin", list(pages[3][1][:-2]) + ["zz1", "zz2"]))
    return pages


def test_near_duplicates_on_1000_templated_pages_are_fast_and_found():
    started = time.monotonic()
    pairs, truncated = analyze.near_duplicates(_templated(1000))
    assert time.monotonic() - started < 20
    assert truncated is False
    assert [sorted(p["urls"]) for p in pairs] == [[f"{HOST}/p3", f"{HOST}/twin"]]


def test_near_duplicate_cost_is_not_quadratic_in_page_size():
    big = [(f"{HOST}/b{k}", [f"b{k}w{i}" for i in range(5000)]) for k in range(200)]
    started = time.monotonic()
    pairs, _ = analyze.near_duplicates(big)
    assert pairs == [] and time.monotonic() - started < 20


def test_near_duplicate_pair_budget_is_reported(monkeypatch):
    monkeypatch.setattr(analyze, "NEAR_PAIR_BUDGET", 3)
    same = [(f"{HOST}/s{k}", [f"t{i}" for i in range(40)] + [f"x{k}"]) for k in range(10)]
    pairs, truncated = analyze.near_duplicates(same)
    assert truncated is True and len(pairs) <= 3


# --- I4: render guard via the crawler's own fetch path ------------------------------------------

class _Req:
    def __init__(self, url, method="GET", resource_type="script", redirected_from=None):
        self.url, self.method, self.resource_type = url, method, resource_type
        self.redirected_from = redirected_from


class _Route:
    def __init__(self, request):
        self.request, self.calls = request, []

    def abort(self, *a):
        self.calls.append(("abort",))

    def fulfill(self, **kw):
        self.calls.append(("fulfill", kw))

    def continue_(self, *a, **k):              # must never be used
        self.calls.append(("continue",))

    def fetch(self, *a, **k):                  # must never be used
        self.calls.append(("route.fetch",))


class FakeBrowser:
    """Emulates a browser: every sub-resource named in the page becomes a routed request
    handled by the REAL SubrequestGuard the crawler binds."""

    def __init__(self, subrequests):
        self.subrequests, self.routes = subrequests, []

    def bind(self, guard):
        self.guard = guard

    def render(self, url, html):
        for req in self.subrequests:
            route = _Route(req)
            self.guard.handle(route)
            self.routes.append(route)
        return html

    def close(self):
        pass


def test_every_browser_subrequest_goes_through_the_guarded_crawl_fetch():
    t = UrlTransport({f"{HOST}/robots.txt": (200, {}, "User-agent: *\nDisallow: /secret\n"),
                      f"{HOST}/": (200, HTML, "<p>page</p>"),
                      f"{HOST}/app.js": (200, {"content-type": "text/javascript"}, "js()"),
                      f"{HOST}/hop": (302, {"location": f"{HOST}/target.js"}, "")})
    reqs = [_Req(f"{HOST}/app.js"), _Req(f"{HOST}/hop"), _Req(f"{HOST}/secret"),
            _Req("https://cdn.test/lib.js"), _Req("ws://site.test/socket"),
            _Req(f"{HOST}/s", resource_type="websocket"),
            _Req(f"{HOST}/e", resource_type="eventsource"),
            _Req(f"{HOST}/p", method="POST"), _Req(f"{HOST}/r", redirected_from=object()),
            _Req("blob:https://site.test/1"), _Req("data:text/js,1"),
            _Req("ftp://site.test/f")]
    browser = FakeBrowser(reqs)
    _run(t, renderer=browser)
    kinds = [r.calls[0][0] for r in browser.routes]
    assert kinds == ["fulfill", "fulfill"] + ["abort"] * 10
    assert browser.routes[0].calls[0][1]["body"] == b"js()"
    assert browser.routes[1].calls[0][1]["status"] == 302          # returned, not followed
    assert f"{HOST}/target.js" not in t.requests
    assert f"{HOST}/secret" not in t.requests                      # robots.txt
    assert not any("cdn.test" in u for u in t.requests)             # crawled origin only
    assert all(len(r.calls) == 1 for r in browser.routes)


def test_render_requires_explicit_trusted_site_flag(tmp_path, monkeypatch, capsys):
    from omnirank import cli
    monkeypatch.chdir(tmp_path)
    assert cli.main(["crawl", f"{HOST}/", "--render"]) == 2
    assert "--render-trusted-site" in capsys.readouterr().err


# --- I5: robots parsed once, fast on huge files ------------------------------------------------

def test_huge_robots_file_evaluates_quickly_and_correctly():
    lines = ["User-agent: *"]
    lines += [f"Disallow: /d{i}/" for i in range(19_000)]
    lines += [f"Disallow: /w{i}/*.pdf$" for i in range(1000)]
    lines += ["Allow: /d5/open/"]
    text = "\n".join(lines) + "\n"
    assert len(text) > 300_000
    gate = RobotsGate.from_response(200, text)
    urls = [f"https://site.test/d{i}/page" for i in range(100)] + \
           [f"https://site.test/w{i}/a.pdf" for i in range(50)] + \
           [f"https://site.test/ok{i}" for i in range(49)] + ["https://site.test/d5/open/x"]
    started = time.monotonic()
    verdicts = [gate.allowed(u) for u in urls]
    assert time.monotonic() - started < 1.0
    assert verdicts == [False] * 150 + [True] * 50


@pytest.mark.parametrize("rules,path,allowed", [
    (["Disallow: /docs/", "Allow: /docs/pub/"], "/docs/pub/a", True),     # longest wins
    (["Allow: /docs/pub/", "Disallow: /docs/"], "/docs/x", False),
    (["Disallow: /*.pdf$"], "/a/b.pdf", False),
    (["Disallow: /*.pdf$"], "/a/b.pdfx", True),
    (["Disallow: /a", "Allow: /a"], "/a/x", True),                         # tie: allow
    (["Disallow: /p*q"], "/pxxq/1", False),
    (["Disallow:"], "/anything", True),
])
def test_rfc9309_matching(rules, path, allowed):
    gate = RobotsGate.from_response(200, "User-agent: *\n" + "\n".join(rules) + "\n")
    assert gate.allowed(f"https://site.test{path}") is allowed


# --- I6: hreflang alternates are crawled or marked not checked ---------------------------------

def test_hreflang_alternates_are_queued_and_uncrawlable_ones_not_called_bad():
    def alt(lang, href):
        return f"<link rel='alternate' hreflang='{lang}' href='{href}'>"
    t = _site({"/": alt("en", f"{HOST}/") + alt("fr", f"{HOST}/fr/")
               + alt("de", "https://other.test/de/") + "home",
               "/fr/": alt("fr", f"{HOST}/fr/") + alt("en", f"{HOST}/") + "fr"})
    report = build_report(_run(t))
    assert "site.test/fr/" in t.requests
    s = report["summary"]
    assert s["hreflang_bad_target"] == 0 and s["hreflang_not_checked"] == 1
    assert s["hreflang_non_reciprocal"] == 0


# --- M1: URL normalisation ---------------------------------------------------------------------

def test_dot_segments_percent_case_idn_port_and_whitespace():
    assert normalize("https://site.test/a/../b/./c") == "https://site.test/b/c"
    assert normalize("https://site.test/../../x") == "https://site.test/x"
    assert normalize("https://site.test/%7euser/%41%2f") == "https://site.test/~user/A%2F"
    assert normalize("https://site.test/a?q=%7e") == "https://site.test/a?q=~"
    assert normalize("https://bücher.test/") == "https://xn--bcher-kva.test/"
    assert normalize("/a\tb\nc\r", base="https://site.test/") == "https://site.test/abc"
    assert normalize("java\tscript:alert(1)") is None
    assert normalize("https://site.test:0/") is None


# --- M2/M3/M4: XPath/CSS in the killable worker -----------------------------------------------

def test_expensive_xpath_is_stopped_by_the_time_budget():
    html = "<html><body>" + "<div>x</div>" * 20000 + "</body></html>"
    runner = ExtractRunner(budget_seconds=0.5)
    try:
        started = time.monotonic()
        assert runner.run("xpath", "//div[count(following::div) > count(preceding::div)]",
                          html) is None
        assert time.monotonic() - started < 15
        assert runner.run("css", "div", "<div>a</div><div>b</div>") == ["a", "b"]
        assert runner.run("regex", "b(\\d)", "b1 b2") == ["1", "2"]
    finally:
        runner.close()


@pytest.mark.parametrize("expr", ["document('http://x')//a", "doc('file:///etc/passwd')",
                                  "php:function('system','id')", "//a[exsl:node-set(.)]",
                                  "unparsed-text('x')"])
def test_xpath_external_and_extension_functions_are_refused(expr):
    with pytest.raises(ExtractError):
        parse_extractor(f"x=xpath:{expr}")


def test_xpath_axes_are_still_allowed():
    assert parse_extractor("x=xpath://div/following::span[1]/text()").kind == "xpath"


def test_worker_start_failure_is_a_runtime_error(monkeypatch):
    runner = ExtractRunner(budget_seconds=1)

    class DeadConn:
        def poll(self, t):
            return True

        def recv(self):
            raise EOFError

        def close(self):
            pass

    class Ctx:
        def Pipe(self):
            return DeadConn(), DeadConn()

        def Process(self, **kw):
            class P:
                def start(self):
                    pass

                def is_alive(self):
                    return False

                def join(self, t=None):
                    pass
            return P()

    runner._ctx = Ctx()
    with pytest.raises(RuntimeError):
        runner.run("regex", "a", "a")


# --- M6/M7: memory bound, canonical, hreflang, orphan via redirect, template links -------------

def test_total_link_memory_is_bounded(monkeypatch):
    monkeypatch.setattr(crawler, "MAX_LINKS_TOTAL", 5)
    t = _site({"/": "".join(f"<a href='/p{i}'>p</a>" for i in range(10))}
              | {f"/p{i}": "x" for i in range(10)})
    report = build_report(_run(t))
    assert len(report["links"]) == 5 and report["links_truncated"] is True
    assert report["summary"]["pages_fetched"] == 11      # discovery is not cut


def test_canonical_findings():
    t = _site({"/": "".join(f"<a href='/{p}'>{p}</a>" for p in "abcdef"),
               "/a": "<link rel='canonical' href='/b'>a", "/b": (404, HTML, "nf"),
               "/c": "<link rel='canonical' href='https://other.test/c'>c",
               "/d": "<link rel='canonical' href='/e'>d",
               "/e": "<link rel='canonical' href='/f'>e", "/f": "f"})
    s = build_report(_run(t))["summary"]
    assert (s["canonical_target_not_ok"], s["canonical_cross_domain"],
            s["canonical_chain"]) == (1, 1, 1)


def test_hreflang_missing_self_and_duplicate_language():
    def alt(lang, href):
        return f"<link rel='alternate' hreflang='{lang}' href='{href}'>"
    t = _site({"/": "<a href='/x'>x</a><a href='/y'>y</a><a href='/z'>z</a><a href='/w'>w</a>",
               "/x": alt("en", f"{HOST}/y") + "x", "/y": alt("en", f"{HOST}/y") + "y",
               "/z": alt("en", f"{HOST}/z") + alt("en", f"{HOST}/w") + "z", "/w": "w"})
    s = build_report(_run(t))["summary"]
    assert s["hreflang_missing_self"] == 1          # /x
    assert s["hreflang_duplicate_lang"] == 1        # /z lists en twice


def test_inbound_link_through_a_redirect_is_not_an_orphan():
    sitemap = ("<urlset xmlns='http://www.sitemaps.org/schemas/sitemap/0.9'>"
               "<url><loc>https://site.test/target</loc></url>"
               "<url><loc>https://site.test/lone</loc></url></urlset>")
    t = _site({"/sitemap.xml": (200, {}, sitemap), "/": "<a href='/moved'>m</a>",
               "/moved": (301, {"location": "/target"}, ""), "/target": "t", "/lone": "l"})
    report = build_report(_run(t))
    orphans = [i["url"] for i in report["issues"] if i["id"] == "crawl.orphan"]
    assert orphans == [f"{HOST}/lone"]


def test_links_inside_template_and_noscript_are_not_in_the_graph():
    t = _site({"/": "<template><a href='/t'>t</a></template><noscript><a href='/n'>n</a>"
                    "</noscript><a href='/real'>r</a>", "/t": "t", "/n": "n", "/real": "r"})
    report = build_report(_run(t))
    assert {lk["target"] for lk in report["links"]} == {f"{HOST}/real"}


def test_exact_duplicate_hash_covers_the_whole_text():
    base = " ".join(f"w{i}" for i in range(20000))
    t = _site({"/": "<a href='/p1'>1</a><a href='/p2'>2</a>",
               "/p1": f"<main>{base} tailone</main>", "/p2": f"<main>{base} tailtwo</main>"})
    assert build_report(_run(t))["summary"]["exact_duplicate_groups"] == 0


# --- M8 / M9 -----------------------------------------------------------------------------------

def test_soft_404_is_tagged_experimental():
    t = _site({"/": "<title>Page not found</title>"})
    issue = next(i for i in build_report(_run(t))["issues"] if i["id"] == "crawl.soft404")
    assert issue["evidence"] == "[experimental]"


@pytest.mark.parametrize("value", [" =1+1", "\n=cmd", "\t@x", "＝HYPERLINK()", "＋1",
                                   "－1", "＠x", "  ＋1"])
def test_csv_cell_hardening(value):
    assert safe_cell(value).startswith("'")


# --- strengthened after the mutation run ------------------------------------------------------

class _CountingStream(httpx.SyncByteStream):
    def __init__(self, total: int, size: int = 4096):
        self.total, self.size, self.chunks = total, size, 0

    def __iter__(self):
        sent = 0
        while sent < self.total:
            self.chunks += 1
            sent += self.size
            yield b"x" * self.size


def test_content_length_over_the_cap_is_not_read_at_all():
    stream = _CountingStream(10_000)
    t = httpx.MockTransport(lambda r: httpx.Response(
        200, headers={"content-length": "10000", "content-type": "text/html"}, stream=stream))
    resp = _fetcher(t, max_bytes=1000).get(f"{HOST}/")
    assert resp.skipped == "too-large" and stream.chunks == 0


def test_raw_bytes_stop_at_the_cap_even_when_content_length_lies():
    stream = _CountingStream(50_000_000)
    t = httpx.MockTransport(lambda r: httpx.Response(
        200, headers={"content-length": "10", "content-type": "text/html"}, stream=stream))
    resp = _fetcher(t, max_bytes=8192).get(f"{HOST}/")
    assert resp.truncated is True and stream.chunks <= 3


def test_robots_redirect_loop_stops_at_the_first_repeat():
    t = UrlTransport({
        f"{HOST}/robots.txt": (301, {"location": "/r2"}, ""),
        f"{HOST}/r2": (301, {"location": "/robots.txt"}, ""),
        f"{HOST}/": (200, HTML, "x")})
    _run(t)
    assert t.requests.count(f"{HOST}/robots.txt") == 1
    assert t.requests.count(f"{HOST}/r2") == 1


@pytest.mark.parametrize("rules,path,allowed", [
    (["Disallow: /*.php", "Allow: /pub/*.php"], "/pub/x.php", True),
    (["Allow: /pub/*.php", "Disallow: /*.php"], "/pub/x.php", True),
    (["Allow: /*.php", "Disallow: /private/*.php"], "/private/a.php", False),
    (["Allow: /a/", "Disallow: /a/*$"], "/a/b", False),
])
def test_rfc9309_wildcard_specificity(rules, path, allowed):
    gate = RobotsGate.from_response(200, "User-agent: *\n" + "\n".join(rules) + "\n")
    assert gate.allowed(f"https://site.test{path}") is allowed


def test_guard_refuses_other_hosts_even_with_a_permissive_fetch():
    from omnirank.crawl.render import SubrequestGuard
    fetched = []
    guard = SubrequestGuard(lambda url: fetched.append(url) or crawler.Response(
        url, 200, {}, b"x", False, 1), "site.test")
    route = _Route(_Req("https://cdn.test/lib.js"))
    guard.handle(route)
    assert route.calls == [("abort",)] and fetched == []
    route = _Route(_Req("https://site.test/ok.js"))
    guard.handle(route)
    assert route.calls[0][0] == "fulfill" and fetched == ["https://site.test/ok.js"]


def test_render_without_the_trusted_flag_never_starts_a_browser(tmp_path, monkeypatch, capsys):
    from omnirank import cli
    from omnirank.crawl import runner
    started = []
    monkeypatch.setattr(runner, "playwright_renderer",
                        lambda **kw: started.append(1) or FakeBrowser([]))
    monkeypatch.chdir(tmp_path)
    assert cli.main(["crawl", f"{HOST}/", "--render"]) == 2
    assert "confirm you trust" in capsys.readouterr().err and started == []


def test_unlinked_canonical_target_is_crawled_and_checked():
    t = _site({"/": "<a href='/a'>a</a>", "/a": "<link rel='canonical' href='/hidden'>a",
               "/hidden": (404, HTML, "nf")})
    report = build_report(_run(t))
    assert "site.test/hidden" in t.requests
    assert report["summary"]["canonical_target_not_ok"] == 1
