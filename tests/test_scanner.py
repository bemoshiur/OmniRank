"""`omnirank scanner`: the public, rate-limited web scanner and the README badge.

No network: target sites are respx routes at the httpcore layer, DNS is an injected
resolver, clocks are injected. Most tests drive the pure ``handle_request`` function; the
one real-socket test binds 127.0.0.1 and is skipped where the sandbox forbids binding.
"""
import gzip
import json
import socket
import threading
import urllib.request
import xml.etree.ElementTree as ET
from urllib.parse import quote

import httpx
import pytest
import respx
from omnirank import netguard
from omnirank.scanner import badge as B
from omnirank.scanner import cache as C
from omnirank.scanner import engine as E
from omnirank.scanner import limits as L
from omnirank.scanner import service as S

PUBLIC_IP = "93.184.215.14"
SITE = "https://example.com"

PAGE = """<!doctype html><html lang="en"><head><title>Widget guide</title>
<meta name="description" content="How widgets work in practice for everyone.">
<link rel="canonical" href="https://example.com/"></head>
<body><h1>Widget guide</h1><p>Widgets are small parts.</p></body></html>"""


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def resolver(table=None):
    table = {"example.com": [PUBLIC_IP], "www.example.com": [PUBLIC_IP],
             "other.example": [PUBLIC_IP], **(table or {})}

    def resolve(host):
        host = host.lower().rstrip(".")
        if host not in table:
            raise OSError("nx")
        return list(table[host])
    return resolve


def site(rx, *, robots="User-agent: *\nAllow: /\n", robots_status=200, sitemap=None,
         pages=None, host="example.com"):
    """A fake public site; anything not listed is 404."""
    routes = {}
    routes["robots"] = rx.get(f"https://{host}/robots.txt").mock(
        return_value=httpx.Response(robots_status, text=robots))
    if sitemap is not None:
        body = "<urlset>" + "".join(f"<url><loc>{u}</loc></url>" for u in sitemap) + \
            "</urlset>"
        routes["sitemap"] = rx.get(f"https://{host}/sitemap.xml").mock(
            return_value=httpx.Response(200, text=body))
    for path, text in (pages or {"/": PAGE}).items():
        routes[path] = rx.get(f"https://{host}{path}").mock(
            return_value=httpx.Response(200, text=text,
                                        headers={"content-type": "text/html"}))
    routes["rest"] = rx.route(host=host).mock(return_value=httpx.Response(404, text=""))
    return routes


def service(**kw):
    kw.setdefault("resolver", resolver())
    kw.setdefault("clock", Clock())
    return S.ScannerService(**kw)


def get(svc, path, query="", *, ip="203.0.113.5", method="GET", headers=None, body=b""):
    status, hdrs, out = svc.handle_request(method, path, query, headers or {}, body,
                                           client_ip=ip)
    return status, dict(hdrs), out


def scan(svc, url, **kw):
    status, hdrs, out = get(svc, "/scan", "url=" + quote(url, safe=""), **kw)
    return status, hdrs, json.loads(out) if out else None


# --- rate limiting ------------------------------------------------------------------------------

def test_token_bucket_refills_with_the_injected_clock():
    clock = Clock()
    b = L.TokenBucket(capacity=2, refill_per_second=0.5, clock=clock)
    assert b.take() and b.take() and not b.take()
    assert b.retry_after() == pytest.approx(2.0)
    clock.t += 2
    assert b.take() and not b.take()
    clock.t += 1000
    assert b.take() and b.take() and not b.take(), "never above capacity"


def test_rate_limiter_per_ip_then_global():
    clock = Clock()
    rl = L.RateLimiter(per_ip_capacity=2, per_ip_refill=0.0, global_capacity=3,
                       global_refill=0.0, clock=clock)
    assert rl.allow("a")[0] and rl.allow("a")[0]
    ok, retry = rl.allow("a")
    assert not ok and retry > 0
    assert rl.allow("b")[0]
    assert not rl.allow("c")[0], "global bucket empty"


def test_rate_limiter_refusal_by_ip_does_not_drain_global():
    rl = L.RateLimiter(per_ip_capacity=1, per_ip_refill=0.0, global_capacity=2,
                       global_refill=0.0, clock=Clock())
    assert rl.allow("a")[0]
    for _ in range(10):
        assert not rl.allow("a")[0]
    assert rl.allow("b")[0]


def test_rate_limiter_tracks_a_bounded_number_of_ips():
    rl = L.RateLimiter(per_ip_capacity=1, per_ip_refill=0.0, global_capacity=10**6,
                       global_refill=0.0, clock=Clock(), max_tracked=50)
    for i in range(500):
        rl.allow(f"10.0.{i // 256}.{i % 256}")
    assert len(rl._buckets) <= 50


# --- result cache -------------------------------------------------------------------------------

def test_cache_ids_are_content_hashes_and_lru_bounded():
    c = C.ResultCache(max_entries=2, max_bytes=10_000, clock=Clock())
    a = c.put(b'{"a":1}')
    assert len(a) == 32 and all(ch in "0123456789abcdef" for ch in a)
    import hashlib
    assert a == hashlib.sha256(b'{"a":1}').hexdigest()[:32]
    assert c.put(b'{"a":1}') == a
    b = c.put(b'{"b":1}')
    c.get(a)                                  # a is now most recent
    c.put(b'{"c":1}')
    assert c.get(b) is None and c.get(a) == b'{"a":1}'


def test_cache_byte_bound_and_oversized_entries():
    c = C.ResultCache(max_entries=100, max_bytes=20, clock=Clock())
    first = c.put(b"x" * 15)
    c.put(b"y" * 15)
    assert c.get(first) is None and c.total_bytes <= 20
    assert c.put(b"z" * 21) is None


def test_cache_latest_for_target_expires():
    clock = Clock()
    c = C.ResultCache(max_entries=10, max_bytes=1000, clock=clock)
    rid = c.put(b"{}")
    c.remember("https://example.com", rid)
    assert c.latest("https://example.com", max_age=60) == rid
    clock.t += 61
    assert c.latest("https://example.com", max_age=60) is None


# --- badge --------------------------------------------------------------------------------------

@pytest.mark.parametrize("score,band", [(100, "high"), (90, "high"), (89, "medium"),
                                        (70, "medium"), (69, "low"), (0, "low")])
def test_band_thresholds(score, band):
    assert B.band_for(score) == band


def test_badge_svg_is_well_formed_and_escaped():
    svg = B.badge_svg("OmniRank <readiness>", "high 95/100 & more", "#4c1")
    root = ET.fromstring(svg)
    assert root.tag.endswith("svg")
    assert "<readiness>" not in svg and "&lt;readiness&gt;" in svg
    assert "<script" not in svg.lower() and "href" not in svg.lower()


def test_badge_for_result_reports_incomplete_honestly():
    _label, message, _ = B.badge_parts({"score": {"overall": 95},
                                       "scanner": {"complete": False}})
    assert "incomplete" in message and "95" not in message
    _label, message, _ = B.badge_parts({"score": {"overall": 95},
                                       "scanner": {"complete": True}})
    assert message == "high 95/100"


def test_badge_snippet_generator():
    md = B.badge_snippet("https://scanner.example.org", "https://example.com/blog?x=1")
    enc = quote("https://example.com/blog?x=1", safe="")
    assert md == (f"[![OmniRank readiness](https://scanner.example.org/badge.svg?url={enc})]"
                  f"(https://scanner.example.org/?url={enc})")
    html_out = B.badge_snippet("https://scanner.example.org/", "https://example.com",
                               fmt="html")
    assert html_out.startswith('<a href="https://scanner.example.org/?url=')


@pytest.mark.parametrize("service_url", ["javascript:alert(1)", "https://s.example/a)b",
                                         'https://s.example/"x', "https://s.example/?q=1",
                                         "https://u@s.example/", "https://s.example/#f"])
def test_badge_snippet_refuses_odd_service_urls(service_url):
    with pytest.raises(ValueError):
        B.badge_snippet(service_url, "https://example.com")


def test_badge_snippet_refuses_bad_target():
    with pytest.raises(ValueError):
        B.badge_snippet("https://s.example", "ftp://example.com")


# --- request validation -------------------------------------------------------------------------

def _security_headers(h):
    assert h["X-Content-Type-Options"] == "nosniff"
    assert "default-src 'none'" in h["Content-Security-Policy"]
    assert h["Referrer-Policy"] == "no-referrer"


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "OPTIONS", "TRACE",
                                    "CONNECT"])
def test_method_allow_list(method):
    status, h, _ = get(service(), "/", method=method)
    assert status == 405 and h["Allow"] == "GET, HEAD"
    _security_headers(h)


@pytest.mark.parametrize("path", ["/etc/passwd", "/scan/", "//scan", "/SCAN", "/r/xyz",
                                  "/r/" + "a" * 31, "/badge.svg/x", "/index.html", ""])
def test_path_allow_list(path):
    status, h, _out = get(service(), path)
    assert status == 404
    _security_headers(h)


def test_request_body_refused():
    assert get(service(), "/", body=b"x")[0] == 413


def test_long_path_and_query_refused():
    assert get(service(), "/" + "a" * 3000)[0] == 414
    assert get(service(), "/scan", "url=" + "a" * 5000)[0] == 414


def test_oversized_headers_refused():
    assert get(service(), "/", headers={"X-Big": "a" * 20_000})[0] == 431
    many = {f"X-{i}": "1" for i in range(200)}
    assert get(service(), "/", headers=many)[0] == 431


@pytest.mark.parametrize("query", ["", "url=", "foo=1", "url=a&url=b", "url=x&id=y",
                                   "&".join(f"k{i}=1" for i in range(30))])
def test_bad_queries_refused(query):
    status, _h, out = get(service(), "/scan", query)
    assert status == 400
    assert json.loads(out)["error"]["code"] in {"bad-request", "invalid-url"}


def test_head_has_headers_but_no_body():
    status, h, out = get(service(), "/", method="HEAD")
    assert status == 200 and out == b"" and h["Content-Type"].startswith("text/html")


def test_index_page_is_static_escaped_and_locked_down():
    status, h, out = get(service(), "/", "url=" + quote('"><script>alert(1)</script>'))
    text = out.decode()
    assert status == 200
    assert "<script>alert" not in text and "&lt;script&gt;" in text
    assert "<script" not in text.lower()
    assert "frame-ancestors 'none'" in h["Content-Security-Policy"]
    assert "form-action 'self'" in h["Content-Security-Policy"]
    assert 'action="/scan"' in text and 'method="get"' in text


# --- SSRF: public sites only --------------------------------------------------------------------

@pytest.mark.parametrize("url", [
    "http://127.0.0.1/", "http://localhost/", "http://169.254.169.254/latest/meta-data/",
    "http://[::1]/", "http://10.0.0.1/", "http://192.168.1.1/", "http://2130706433/",
    "http://0x7f000001/", "http://127.1/", "https://user:pw@example.com/",
    "ftp://example.com/", "file:///etc/passwd", "gopher://example.com/",
    "https://example.com:8443/", "https://example.com:22/", "http://example.com:6379/",
    "https://printer.local/", "https://metadata.google.internal/",
    "https://rebind.example/", "https://mixed.example/", "https://nx.example/",
    "http://[::ffff:127.0.0.1]/", "http://[fd00::1]/", "http://93.184.215.14/",
    "https://example.com\\@evil.example/", "https://exa mple.com/", "javascript:alert(1)",
])
def test_ssrf_targets_refused_before_any_request(url):
    svc = service(resolver=resolver({"rebind.example": ["169.254.169.254"],
                                     "mixed.example": [PUBLIC_IP, "10.0.0.5"],
                                     "printer.local": [PUBLIC_IP],
                                     "metadata.google.internal": [PUBLIC_IP]}))
    with respx.mock(assert_all_called=False) as rx:
        anything = rx.route().mock(return_value=httpx.Response(200, text="secret"))
        status, _h, body = scan(svc, url)
    assert status == 400, (url, body)
    assert body["error"]["code"] in {"invalid-url", "blocked-target"}
    assert not anything.called
    assert "169.254.169.254" not in body["error"]["message"] or "169.254" in url
    assert "10.0.0.5" not in body["error"]["message"]


def test_one_message_for_private_and_unknown_names():
    svc = service(resolver=resolver({"rebind.example": ["10.0.0.1"]}))
    a = scan(svc, "https://rebind.example/")[2]["error"]["message"].replace("rebind", "H")
    b = scan(svc, "https://nx.example/", ip="198.51.100.9")[2]["error"]["message"]
    assert a == b.replace("nx", "H")


def test_scan_transport_has_connect_time_dns_pinning():
    t = E.ScanTransport(E.ScanPolicy(resolver=resolver()), budget=_budget(),
                        target=netguard.parse_url(SITE), robots=E.Robots.allow_all())
    assert isinstance(t._inner._pool._network_backend, netguard.GuardedBackend)
    t.close()


def _budget(**kw):
    args = {"max_requests": 50, "max_total_bytes": 10**7, "seconds": 60}
    args.update(kw)
    return netguard.Budget(**args)


def test_scan_transport_refuses_other_hosts_and_ports_and_strips_credentials():
    t = E.ScanTransport(E.ScanPolicy(resolver=resolver()), budget=_budget(),
                        target=netguard.parse_url(SITE), robots=E.Robots.allow_all())
    with respx.mock(assert_all_called=False) as rx:
        route = rx.get("https://example.com/x").mock(return_value=httpx.Response(200))
        other = rx.route(host="other.example").mock(return_value=httpx.Response(200))
        with httpx.Client(transport=t) as c:
            with pytest.raises(httpx.ConnectError, match="other host"):
                c.get("https://other.example/")
            with pytest.raises(httpx.ConnectError, match="port"):
                c.get("https://example.com:8443/x")
            c.get("https://example.com/x", headers={"Authorization": "Bearer t",
                                                    "Cookie": "s=1",
                                                    "Proxy-Authorization": "x"})
    sent = route.calls.last.request.headers
    assert "authorization" not in sent and "cookie" not in sent
    assert "proxy-authorization" not in sent
    assert not other.called
    assert t.not_fetched == [{"url": "https://other.example/", "reason": "other-host"},
                             {"url": "https://example.com:8443/x", "reason": "port"}]


# --- robots.txt ---------------------------------------------------------------------------------

@pytest.mark.parametrize("robots", ["User-agent: *\nDisallow: /\n",
                                    "User-agent: OmniRank\nDisallow: /\n",
                                    "User-agent: omnirank-scanner\nDisallow: /\n"])
def test_robots_disallow_refuses_the_scan(robots):
    svc = service()
    with respx.mock(assert_all_called=False) as rx:
        routes = site(rx, robots=robots)
        status, _h, body = scan(svc, SITE)
    assert status == 403 and body["error"]["code"] == "robots-disallowed"
    assert not routes["/"].called


def test_robots_for_another_agent_does_not_block():
    svc = service()
    with respx.mock(assert_all_called=False) as rx:
        routes = site(rx, robots="User-agent: Googlebot\nDisallow: /\n")
        status, _, body = scan(svc, SITE)
    assert status == 200, body
    assert routes["/"].called


@pytest.mark.parametrize("robots_status,expected", [(404, 200), (410, 200), (500, 403),
                                                    (503, 403), (301, 403)])
def test_robots_status_handling(robots_status, expected):
    svc = service()
    with respx.mock(assert_all_called=False) as rx:
        site(rx, robots="", robots_status=robots_status)
        status, _, body = scan(svc, SITE)
    assert status == expected, body
    if expected == 403:
        assert body["error"]["code"] == "robots-unavailable"


def test_robots_network_error_refuses():
    svc = service()
    with respx.mock(assert_all_called=False) as rx:
        rx.get(f"{SITE}/robots.txt").mock(side_effect=httpx.ConnectError("down"))
        page = rx.get(f"{SITE}/").mock(return_value=httpx.Response(200, text=PAGE))
        status, _, body = scan(svc, SITE)
    assert status == 403 and body["error"]["code"] == "robots-unavailable"
    assert not page.called


def test_robots_disallowed_paths_are_never_fetched():
    svc = service()
    urls = [f"{SITE}/", f"{SITE}/private/a", f"{SITE}/b"]
    with respx.mock(assert_all_called=False) as rx:
        routes = site(rx, robots="User-agent: *\nDisallow: /private/\n", sitemap=urls,
                      pages={"/": PAGE, "/private/a": PAGE, "/b": PAGE})
        status, _, body = scan(svc, SITE)
    assert status == 200, body
    assert not routes["/private/a"].called and routes["/b"].called
    assert {"url": f"{SITE}/private/a", "reason": "robots"} in body["scanner"]["notFetched"]
    assert all(f["url"] != f"{SITE}/private/a" for f in body["findings"])


def test_requests_identify_the_scanner():
    svc = service()
    with respx.mock(assert_all_called=False) as rx:
        routes = site(rx)
        scan(svc, SITE)
    ua = routes["/"].calls.last.request.headers["user-agent"]
    assert ua.startswith("OmniRank-Scanner/") and "public read-only scan" in ua
    assert routes["robots"].calls.last.request.headers["user-agent"] == ua


# --- budgets ------------------------------------------------------------------------------------

def test_page_budget_is_a_sitemap_sample():
    svc = service(limits=E.ScanLimits(max_pages=3))
    urls = [f"{SITE}/p{i}" for i in range(40)]
    with respx.mock(assert_all_called=False) as rx:
        routes = site(rx, sitemap=urls, pages={f"/p{i}": PAGE for i in range(40)})
        status, _, body = scan(svc, SITE)
    assert status == 200, body
    fetched = sum(routes[f"/p{i}"].call_count for i in range(40))
    assert fetched == 3
    assert body["stats"]["urlsChecked"] == 3


def test_request_budget_marks_the_result_incomplete():
    svc = service(limits=E.ScanLimits(max_requests=3))
    with respx.mock(assert_all_called=False) as rx:
        site(rx, sitemap=[f"{SITE}/"])
        status, _, body = scan(svc, SITE)
    assert status == 200
    assert body["scanner"]["complete"] is False
    assert body["scanner"]["readiness"]["band"] == "incomplete"
    assert body["scanner"]["budget"]["requests"] <= 3
    assert any(n["reason"] == "budget" for n in body["scanner"]["notFetched"])


def test_response_byte_budget_and_gzip_bomb():
    svc = service(limits=E.ScanLimits(max_response_bytes=50_000))
    bomb = gzip.compress(b" " * (20 << 20))
    with respx.mock(assert_all_called=False) as rx:
        site(rx, pages={"/big": "x" * 60_000})
        rx.get(f"{SITE}/").mock(return_value=httpx.Response(
            200, stream=httpx.ByteStream(bomb), headers={"Content-Encoding": "gzip"}))
        status, _, body = scan(svc, SITE)
    assert status == 200
    unreachable = [f for f in body["findings"] if f["id"] == "seo.page.unreachable"]
    assert unreachable, "the bomb page is reported as not readable, never decoded"


def test_compressed_site_is_not_reported_as_uncompressed():
    """The fetch layer must not make the perf gate lie: a gzip-serving site is seen as
    compressed (limits are enforced on decoded bytes instead of refusing compression)."""
    svc = service()
    with respx.mock(assert_all_called=False) as rx:
        routes = site(rx)
        rx.get(f"{SITE}/").mock(return_value=httpx.Response(
            200, stream=httpx.ByteStream(gzip.compress(PAGE.encode())),
            headers={"Content-Encoding": "gzip", "content-type": "text/html"}))
        status, _, body = scan(svc, SITE)
    assert status == 200
    ids = {f["id"] for f in body["findings"]}
    assert "perf.compression.missing" not in ids
    assert "seo.page.unreachable" not in ids
    assert routes["robots"].calls.last.request.headers["accept-encoding"] == "gzip, deflate"


def test_total_scan_time_budget_with_injected_clock():
    clock = Clock()
    svc = service(clock=clock, limits=E.ScanLimits(scan_seconds=5))

    def slow(request):
        clock.t += 10
        return httpx.Response(404, text="")
    with respx.mock(assert_all_called=False) as rx:
        rx.get(f"{SITE}/robots.txt").mock(return_value=httpx.Response(200, text=""))
        rx.get(f"{SITE}/sitemap.xml").mock(side_effect=slow)
        page = rx.get(f"{SITE}/").mock(return_value=httpx.Response(200, text=PAGE))
        rx.route(host="example.com").mock(return_value=httpx.Response(404))
        status, _, body = scan(svc, SITE)
    assert status == 200
    assert body["scanner"]["complete"] is False
    assert not page.called


def test_other_host_sitemap_entries_are_not_fetched_and_not_scored_as_errors():
    svc = service()
    with respx.mock(assert_all_called=False) as rx:
        routes = site(rx, sitemap=[f"{SITE}/", "https://other.example/x"])
        other = rx.route(host="other.example").mock(return_value=httpx.Response(200))
        status, _, body = scan(svc, SITE)
    assert status == 200 and not other.called
    assert all(f["url"] != "https://other.example/x" for f in body["findings"])
    assert {"url": "https://other.example/x", "reason": "other-host"} in \
        body["scanner"]["notFetched"]
    assert routes["/"].called


def test_result_size_cap_truncates_findings():
    svc = service(limits=E.ScanLimits(max_result_bytes=3000, max_pages=5))
    urls = [f"{SITE}/p{i}" for i in range(5)]
    with respx.mock(assert_all_called=False) as rx:
        site(rx, sitemap=urls, pages={f"/p{i}": "<html><body>x</body></html>"
                                      for i in range(5)})
        status, _, raw = get(svc, "/scan", "url=" + quote(SITE, safe=""))
    body = json.loads(raw)
    assert status == 200 and len(raw) <= 3000
    assert body["scanner"]["truncated"] is True
    # the crawler-policy per-crawler detail is dropped too (roll-up kept), and says so
    if body.get("crawlerPolicy", {}).get("categories") == []:
        assert body["scanner"]["crawlerPolicyDetailOmitted"] is True
        assert body["crawlerPolicy"]["disclaimer"]


# --- results, sharing, badge --------------------------------------------------------------------

def test_scan_result_shape_and_shareable_id():
    svc = service()
    with respx.mock(assert_all_called=False) as rx:
        site(rx, sitemap=[f"{SITE}/"])
        status, h, raw = get(svc, "/scan", "url=" + quote(SITE + "/any/path", safe=""))
    assert status == 200 and h["Content-Type"] == "application/json; charset=utf-8"
    body = json.loads(raw)
    assert body["site"] == SITE
    assert body["scanner"]["publicReadOnlyScan"] is True
    assert body["scanner"]["readiness"]["band"] in {"high", "medium", "low"}
    assert body["scanner"]["readiness"]["score"] == body["score"]["overall"]
    rid = body["scanner"]["id"]
    s2, _h2, raw2 = get(svc, f"/r/{rid}")
    assert s2 == 200 and json.loads(raw2) == body
    assert h["Access-Control-Allow-Origin"] == "*"
    assert "Access-Control-Allow-Credentials" not in h


def test_same_target_within_ttl_is_served_from_cache():
    svc = service(scan_rate=L.RateLimiter(per_ip_capacity=1, per_ip_refill=0.0,
                                          global_capacity=10, global_refill=0.0,
                                          clock=Clock()))
    with respx.mock(assert_all_called=False) as rx:
        routes = site(rx)
        a = scan(svc, SITE)
        b = scan(svc, SITE + "/")
    assert a[0] == b[0] == 200 and a[2] == b[2]
    assert routes["/"].call_count == 1


def test_scan_rate_limit_per_ip():
    svc = service(scan_rate=L.RateLimiter(per_ip_capacity=1, per_ip_refill=0.0,
                                          global_capacity=10, global_refill=0.0,
                                          clock=Clock()))
    with respx.mock(assert_all_called=False) as rx:
        site(rx)
        site(rx, host="www.example.com")
        assert scan(svc, SITE)[0] == 200
        status, h, body = scan(svc, "https://www.example.com/")
        assert status == 429 and int(h["Retry-After"]) >= 1
        assert body["error"]["code"] == "rate-limited"
        assert scan(svc, "https://www.example.com/", ip="198.51.100.7")[0] == 200


def test_request_rate_limit_covers_every_endpoint():
    svc = service(request_rate=L.RateLimiter(per_ip_capacity=2, per_ip_refill=0.0,
                                             global_capacity=100, global_refill=0.0,
                                             clock=Clock()))
    assert get(svc, "/")[0] == 200 and get(svc, "/")[0] == 200
    assert get(svc, "/")[0] == 429
    assert get(svc, "/", ip="198.51.100.7")[0] == 200


def test_concurrency_cap():
    svc = service(max_concurrent=1)
    assert svc._slots.acquire(blocking=False)
    try:
        status, h, _out = get(svc, "/scan", "url=" + quote(SITE, safe=""))
        assert status == 503 and "Retry-After" in h
    finally:
        svc._slots.release()


def test_internal_errors_do_not_leak(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("secret /private/path token=abc")
    monkeypatch.setattr(E, "audit_site", boom)
    logs = []
    svc = service(log=logs.append)
    with respx.mock(assert_all_called=False) as rx:
        site(rx)
        status, _h, raw = get(svc, "/scan", "url=" + quote(SITE, safe=""))
    assert status == 500
    assert json.loads(raw) == {"error": {"code": "internal", "message": "internal error"}}
    assert "secret" not in " ".join(logs)


def test_badge_by_id_and_url_and_unknown():
    svc = service()
    with respx.mock(assert_all_called=False) as rx:
        site(rx)
        body = scan(svc, SITE)[2]
        s, h, svg = get(svc, "/badge.svg", "id=" + body["scanner"]["id"])
        assert s == 200 and h["Content-Type"] == "image/svg+xml; charset=utf-8"
        assert "max-age=" in h["Cache-Control"] and h["ETag"]
        assert body["scanner"]["readiness"]["band"].encode() in svg
        s2, _, svg2 = get(svc, "/badge.svg", "url=" + quote(SITE, safe=""))
        assert s2 == 200 and svg2 == svg
    s3, _h3, svg3 = get(svc, "/badge.svg", "id=" + "0" * 32)
    assert s3 == 404 and b"unknown" in svg3


def test_badge_when_rate_limited_is_a_neutral_image_not_cached():
    svc = service(scan_rate=L.RateLimiter(per_ip_capacity=0, per_ip_refill=0.0,
                                          global_capacity=0, global_refill=0.0,
                                          clock=Clock()))
    with respx.mock(assert_all_called=False) as rx:
        routes = site(rx)
        s, h, svg = get(svc, "/badge.svg", "url=" + quote(SITE, safe=""))
    assert s == 200 and b"try later" in svg and h["Cache-Control"] == "no-store"
    assert not routes["/"].called


def test_result_page_escapes_untrusted_text():
    svc = service()
    evil = {"site": SITE, "score": {"overall": 50},
            "findings": [{"id": "x<script>alert(1)</script>", "severity": "error",
                          "url": "https://example.com/\"><img src=x onerror=1>",
                          "observed": "\x1b[31m<b>bold</b>"}],
            "scanner": {"complete": True, "readiness": {"band": "low", "score": 50}}}
    rid = svc._cache.put(json.dumps(evil).encode())
    status, _h, out = get(svc, "/", "id=" + rid)
    text = out.decode()
    assert status == 200
    assert "<script>" not in text and "<img" not in text and "<b>" not in text
    assert "\x1b" not in text and "&lt;script&gt;" in text


# --- real socket (skipped when the sandbox forbids binding) -------------------------------------

def test_real_server_on_loopback():
    from omnirank.scanner import server as srv
    try:
        httpd = srv.make_server(service(), "127.0.0.1", 0)
    except OSError as exc:                       # pragma: no cover - sandbox dependent
        pytest.skip(f"cannot bind 127.0.0.1 here: {exc}")
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        port = httpd.server_address[1]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as r:
            assert r.status == 200 and "nosniff" in r.headers["X-Content-Type-Options"]
            assert "Python" not in r.headers.get("Server", "")
        req = urllib.request.Request(f"http://127.0.0.1:{port}/", data=b"x", method="POST")
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req, timeout=5)
        assert exc.value.code in (405, 413)
        s = socket.create_connection(("127.0.0.1", port), timeout=5)
        s.sendall(b"GET /scan?url=x HTTP/1.1\r\nHost: a\r\nContent-Length: 99999999\r\n\r\n")
        assert b" 413 " in s.recv(200)
        s.close()
    finally:
        httpd.shutdown()
        httpd.server_close()


# --- CLI ----------------------------------------------------------------------------------------

def test_cli_badge_url(capsys):
    from omnirank.cli import main
    assert main(["scanner", "badge-url", "--service", "https://s.example",
                 "--url", "https://example.com"]) == 0
    out = capsys.readouterr().out.strip()
    assert out.startswith("[![OmniRank readiness](https://s.example/badge.svg?url=")


def test_cli_badge_url_refuses_bad_input(capsys):
    from omnirank.cli import main
    assert main(["scanner", "badge-url", "--service", "javascript:x",
                 "--url", "https://example.com"]) == 2


def test_cli_serve_refuses_public_bind_without_flag(capsys):
    from omnirank.cli import main
    assert main(["scanner", "serve", "--host", "0.0.0.0", "--port", "0"]) == 2
    assert "--public" in capsys.readouterr().err


# --- tightening after mutation testing ----------------------------------------------------------

@pytest.mark.parametrize("path,query", [("/", "url=a&url=b"), ("/", "id=1&id=2"),
                                        ("/", "foo=1"), ("/r/" + "a" * 32, "x=1"),
                                        ("/badge.svg", "id=1&id=1")])
def test_duplicate_and_unknown_params_are_refused_everywhere(path, query):
    status, _, out = get(service(), path, query)
    assert status == 400 and json.loads(out)["error"]["code"] == "bad-request"


def test_robots_rules_this_python_cannot_evaluate_refuse_the_scan(monkeypatch):
    from omnirank import robots as robots_mod
    monkeypatch.setattr(robots_mod, "matcher_supports_wildcards", lambda: False)
    svc = service()
    with respx.mock(assert_all_called=False) as rx:
        routes = site(rx, robots="User-agent: *\nDisallow: /*.pdf$\n")
        status, _, body = scan(svc, SITE)
    assert status == 403 and body["error"]["code"] == "robots-unsupported"
    assert not routes["/"].called
