"""omnirank.brief.fetchpages: competitor pages through the SSRF-safe fetch layer (the MCP
server's EgressPolicy + GuardedTransport), robots.txt, redirects re-validated, byte/time caps.
respx answers at the httpcore level, so the real GuardedTransport URL check runs."""
import gzip
import tracemalloc
import zlib
from pathlib import Path

import httpx
import pytest
import respx
from omnirank.brief import fetchpages as F

PUBLIC = "93.184.216.34"


def resolver(host):
    if host.startswith(("evil", "rebind")):
        return ["10.0.0.5"]
    if host.startswith("meta"):
        return ["169.254.169.254"]
    return [PUBLIC]


ROBOTS: dict[str, httpx.Response] = {}


def robots(request):
    return ROBOTS.get(request.url.host, httpx.Response(404))


@pytest.fixture
def fetcher():
    ROBOTS.clear()
    with respx.mock(assert_all_called=False) as router:
        router.get(url__regex=r"https://[^/]+/robots\.txt").mock(side_effect=robots)
        f = F.PageFetcher(resolver=resolver, max_bytes=50_000, deadline_s=30.0)
        yield f, router
        f.close()


def html(body):
    return httpx.Response(200, headers={"Content-Type": "text/html; charset=utf-8"},
                          text=f"<html><body>{body}</body></html>")


def test_public_page_is_fetched(fetcher):
    f, rx = fetcher
    rx.get("https://ok.example/a").mock(return_value=html("<p>hello world</p>"))
    got = f.get_page("https://ok.example/a")
    assert got.ok and "hello world" in got.html and got.final_url == "https://ok.example/a"


@pytest.mark.parametrize("url", ["https://evil.example/", "https://meta.example/latest",
                                 "http://127.0.0.1/", "http://localhost/", "http://[::1]/",
                                 "http://2130706433/", "https://user:pw@ok.example/",
                                 "file:///etc/passwd", "https://x.internal/"])
def test_private_and_malformed_targets_are_refused_before_any_request(fetcher, url):
    f, rx = fetcher
    got = f.get_page(url)
    assert not got.ok and got.reason.startswith("blocked")
    assert not [c for c in rx.calls if "robots" not in str(c.request.url)]


def test_redirect_to_a_private_address_is_refused(fetcher):
    f, rx = fetcher
    rx.get("https://ok.example/r").mock(return_value=httpx.Response(
        301, headers={"Location": "https://rebind.example/secret"}))
    route = rx.get("https://rebind.example/secret").mock(return_value=html("secret"))
    got = f.get_page("https://ok.example/r")
    assert not got.ok and "blocked" in got.reason and route.call_count == 0


def test_redirects_are_followed_a_few_hops_then_refused(fetcher):
    f, rx = fetcher
    rx.get("https://ok.example/1").mock(return_value=httpx.Response(
        302, headers={"Location": "/2"}))
    rx.get("https://ok.example/2").mock(return_value=html("<p>two</p>"))
    assert f.get_page("https://ok.example/1").final_url == "https://ok.example/2"
    for i in range(F.MAX_REDIRECTS + 2):
        rx.get(f"https://loop.example/{i}").mock(return_value=httpx.Response(
            301, headers={"Location": f"/{i + 1}"}))
    got = f.get_page("https://loop.example/0")
    assert not got.ok and "redirect" in got.reason


def test_robots_disallow_is_respected(fetcher):
    f, rx = fetcher
    ROBOTS["shy.example"] = httpx.Response(
        200, text="User-agent: OmniRank\nDisallow: /private/\n")
    page = rx.get("https://shy.example/private/x").mock(return_value=html("no"))
    got = f.get_page("https://shy.example/private/x")
    assert not got.ok and "robots" in got.reason and page.call_count == 0


def test_robots_unreachable_means_do_not_fetch(fetcher):
    f, rx = fetcher
    ROBOTS["down.example"] = httpx.Response(503)
    page = rx.get("https://down.example/x").mock(return_value=html("no"))
    got = f.get_page("https://down.example/x")
    assert not got.ok and "robots" in got.reason and page.call_count == 0


def test_oversize_and_non_html_bodies_are_refused(fetcher):
    f, rx = fetcher
    rx.get("https://big.example/x").mock(return_value=html("a" * 200_000))
    assert not f.get_page("https://big.example/x").ok
    rx.get("https://pdf.example/x").mock(return_value=httpx.Response(
        200, headers={"Content-Type": "application/pdf"}, content=b"%PDF"))
    got = f.get_page("https://pdf.example/x")
    assert not got.ok and "HTML" in got.reason


def test_http_errors_are_reported(fetcher):
    f, rx = fetcher
    rx.get("https://gone.example/x").mock(return_value=httpx.Response(404))
    got = f.get_page("https://gone.example/x")
    assert not got.ok and "404" in got.reason


def test_total_time_budget_stops_further_fetches():
    now = [0.0]
    with respx.mock(assert_all_called=False) as rx:
        f = F.PageFetcher(resolver=resolver, deadline_s=10.0, monotonic=lambda: now[0])
        now[0] = 100.0
        page = rx.get("https://ok.example/a").mock(return_value=html("x"))
        got = f.get_page("https://ok.example/a")
        f.close()
    assert not got.ok and "time budget" in got.reason and page.call_count == 0


def test_identifies_itself():
    with respx.mock(assert_all_called=False) as rx:
        rx.get("https://ok.example/robots.txt").mock(return_value=httpx.Response(404))
        route = rx.get("https://ok.example/a").mock(return_value=html("x"))
        f = F.PageFetcher(resolver=resolver)
        f.get_page("https://ok.example/a")
        f.close()
    assert route.calls.last.request.headers["User-Agent"].startswith("OmniRank/")


# --- review fixes: compressed bodies, decoded-byte cap, adapter, hints -------------------------



def mock_inner(f, handler):
    """Answer below the GuardedTransport (its URL check and byte budget still run)."""
    f._client._transport._inner = httpx.MockTransport(handler)


def robots_404(handler):
    def wrapped(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return handler(req)
    return wrapped


def test_asks_only_for_encodings_the_shared_layer_can_bound():
    seen = []

    def h(req):
        seen.append(req.headers.get("Accept-Encoding"))
        return html("<p>x</p>")
    f = F.PageFetcher(resolver=resolver)
    mock_inner(f, robots_404(h))
    assert f.get_page("https://ok.example/a").ok
    f.close()
    assert seen and all(v == "gzip, deflate" for v in seen)


BOMB = gzip.compress(b"<p>" + b"a " * 25_000_000 + b"</p>", 9)


@pytest.mark.parametrize("encoding,body,reason", [
    ("gzip", BOMB, "larger"), ("deflate", zlib.compress(b"a " * 25_000_000, 9), "larger"),
    ("x-gzip", BOMB, "larger"),
    ("br", b"\x1b\xff\xff\xff" * 100, "encoding"), ("gzip, identity", BOMB, "encoding")])
def test_compressed_responses_are_bounded_or_refused(encoding, body, reason):
    """gzip/deflate bombs are cut at the DECODED cap by the shared layer; stacked or
    un-offered encodings are refused outright. Memory stays small either way."""
    def h(req):
        # an iterator, so the mock itself does not pre-read (and pre-decode) the body:
        # httpx.Response(content=bytes) calls read() at construction
        return httpx.Response(200, headers={"Content-Type": "text/html",
                                            "Content-Encoding": encoding},
                              content=iter([body]))
    f = F.PageFetcher(resolver=resolver, max_bytes=200_000)
    mock_inner(f, robots_404(h))
    tracemalloc.start()
    got = f.get_page("https://bomb.example/")
    _cur, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    f.close()
    assert not got.ok and reason in got.reason and got.html == ""
    assert peak < 20_000_000


def test_identity_encoding_is_fine():
    def h(req):
        return httpx.Response(200, headers={"Content-Type": "text/html",
                                            "Content-Encoding": "identity"},
                              content=b"<p>plain</p>")
    f = F.PageFetcher(resolver=resolver)
    mock_inner(f, robots_404(h))
    assert f.get_page("https://ok.example/").ok
    f.close()


def test_decoded_byte_cap_stops_reading_early():
    pulled = []

    def body():
        for _ in range(1000):
            pulled.append(1)
            yield b"a" * 10_000

    def h(req):
        return httpx.Response(200, headers={"Content-Type": "text/html"}, content=body())
    f = F.PageFetcher(resolver=resolver, max_bytes=50_000)
    mock_inner(f, robots_404(h))
    got = f.get_page("https://big.example/")
    f.close()
    assert not got.ok and "larger than 50000" in got.reason
    assert len(pulled) < 20


def test_blocked_reason_has_no_mcp_only_hint(fetcher):
    f, _rx = fetcher
    got = f.get_page("https://evil.example/")
    assert got.reason.startswith("blocked") and "allow-private-network" not in got.reason


def test_mcp_server_coupling_lives_in_one_adapter():
    src = Path(F.__file__).read_text()
    assert "mcp_server" not in src
    egress = Path(F.__file__).with_name("egress.py").read_text()
    assert "from ..mcp_server import" in egress
    others = [p for p in Path(F.__file__).parent.glob("*.py") if p.name != "egress.py"]
    assert not [p.name for p in others if "mcp_server" in p.read_text()]
