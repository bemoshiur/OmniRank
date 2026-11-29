"""omnirank.brief.fetchpages: competitor pages through the SSRF-safe fetch layer (the MCP
server's EgressPolicy + GuardedTransport), robots.txt, redirects re-validated, byte/time caps.
respx answers at the httpcore level, so the real GuardedTransport URL check runs."""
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
