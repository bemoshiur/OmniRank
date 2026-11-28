"""Bing Webmaster Tools client: API key from env only, key only to ssl.bing.com, documented JSON
methods, quota-aware URL submission, gated writes. No network: every request is mocked."""
import json

import httpx
import pytest
import respx
from omnirank.connect import bing, secrets
from omnirank.connect.constants import BING_BASE
from omnirank.connect.http import ApiError

KEY = "0123456789abcdef0123456789abcdef"
SITE = "https://example.com/"


@pytest.fixture(autouse=True)
def rx():
    secrets.forget_secrets()
    with respx.mock(assert_all_called=False) as router:
        yield router
    secrets.forget_secrets()


def client():
    return bing.make_client(KEY, sleep=lambda s: None, rng=lambda: 1.0)


def d(value):
    return httpx.Response(200, json={"d": value})


# --- key handling -------------------------------------------------------------------------------

def test_key_comes_from_the_environment_and_is_registered(monkeypatch):
    monkeypatch.setenv(bing.ENV_BING_KEY, f"  {KEY} ")
    assert bing.api_key_from_env() == KEY
    assert KEY not in secrets.redact(f"the key is {KEY}")


def test_missing_key_names_the_variable_only(monkeypatch):
    monkeypatch.delenv(bing.ENV_BING_KEY, raising=False)
    with pytest.raises(bing.BingError, match=bing.ENV_BING_KEY):
        bing.api_key_from_env()


def test_the_key_goes_only_in_the_apikey_parameter_to_ssl_bing_com(rx):
    route = rx.get(f"{BING_BASE}/GetUserSites").mock(return_value=d([
        {"__type": "Site", "Url": "https://example.com/", "IsVerified": True,
         "AuthenticationCode": "ABCDEF0123456789"}]))
    sites = client().sites()
    req = route.calls[0].request
    assert req.url.host == "ssl.bing.com" and req.url.params["apikey"] == KEY
    assert "Authorization" not in req.headers
    assert sites == [{"url": "https://example.com/", "verified": True}]


def test_the_key_never_reaches_another_host(rx):
    route = rx.route().mock(return_value=d(None))
    with pytest.raises(ApiError, match="not an allowed host"):
        client().api.request("GET", "https://example.com/steal")
    assert not route.called


def test_an_error_echoing_the_key_and_url_is_redacted(rx):
    rx.get(f"{BING_BASE}/GetCrawlStats").mock(return_value=httpx.Response(
        400, json={"ErrorCode": 3, "Message": f"InvalidApiKey {KEY} for "
                   f"{BING_BASE}/GetCrawlStats?apikey={KEY}"}))
    with pytest.raises(ApiError) as info:
        client().crawl_stats(SITE)
    assert KEY not in str(info.value) and "InvalidApiKey" in str(info.value)


# --- reads --------------------------------------------------------------------------------------

def test_crawl_stats_parse_numbers_and_bing_dates(rx):
    route = rx.get(f"{BING_BASE}/GetCrawlStats").mock(return_value=d([
        {"__type": "CrawlStats", "AllOtherCodes": 0, "BlockedByRobotsTxt": 2, "Code2xx": 9998,
         "Code301": 0, "Code302": 0, "Code4xx": 1, "Code5xx": 1, "ContainsMalware": 0,
         "CrawlErrors": 0, "CrawledPages": 12, "Date": "/Date(1316156400000-0700)/",
         "InIndex": 1000, "InLinks": 2048},
        {"Date": "garbage", "Code2xx": "x"}, "junk"]))
    rows = client().crawl_stats(SITE)
    assert route.calls[0].request.url.params["siteUrl"] == SITE
    assert rows[0]["date"] == "2011-09-16" and rows[0]["InIndex"] == 1000
    assert rows[1]["date"] is None and rows[1]["Code2xx"] is None
    assert len(rows) == 2


def test_query_and_page_stats(rx):
    rx.get(f"{BING_BASE}/GetQueryStats").mock(return_value=d([
        {"AvgClickPosition": 18, "AvgImpressionPosition": 17, "Clicks": 15,
         "Date": "/Date(1316156400000)/", "Impressions": 100, "Query": "বাংলা seo"}]))
    rx.get(f"{BING_BASE}/GetPageStats").mock(return_value=d([
        {"AvgClickPosition": 3, "AvgImpressionPosition": 4, "Clicks": 1, "Date":
         "/Date(1316156400000)/", "Impressions": 10, "Query": "https://example.com/a"}]))
    q = client().query_stats(SITE)
    p = client().page_stats(SITE)
    assert q[0]["key"] == "বাংলা seo" and q[0]["clicks"] == 15
    assert p[0]["key"] == "https://example.com/a" and p[0]["impressions"] == 10


def test_crawl_issues(rx):
    rx.get(f"{BING_BASE}/GetCrawlIssues").mock(return_value=d([
        {"HttpCode": 200, "Issues": 32, "Url": "https://example.com/u", "InLinks": 10}]))
    assert client().crawl_issues(SITE) == [
        {"url": "https://example.com/u", "http_code": 200, "issues": 32, "in_links": 10}]


def test_backlinks_overview_pages_and_stops_at_the_cap(rx):
    route = rx.get(f"{BING_BASE}/GetLinkCounts").mock(side_effect=[
        d({"Links": [{"Count": 14, "Url": "https://example.com/p1"}], "TotalPages": 9}),
        d({"Links": [{"Count": 2, "Url": "https://example.com/p2"}], "TotalPages": 9}),
    ])
    res = client().link_counts(SITE, max_pages=2)
    assert [link["url"] for link in res["links"]] == ["https://example.com/p1",
                                                       "https://example.com/p2"]
    assert res["truncated"] is True and res["total_pages"] == 9
    assert [c.request.url.params["page"] for c in route.calls] == ["0", "1"]


@pytest.mark.parametrize("payload", [{"x": 1}, {"d": "string"}, {"d": {"Links": "x"}}])
def test_unusable_envelopes_are_errors(rx, payload):
    rx.get(f"{BING_BASE}/GetLinkCounts").mock(return_value=httpx.Response(200, json=payload))
    with pytest.raises(bing.BingError):
        client().link_counts(SITE, max_pages=1)


def test_html_answer_is_an_error_without_the_body(rx):
    rx.get(f"{BING_BASE}/GetQueryStats").mock(return_value=httpx.Response(
        200, content=b"<html>login page secret</html>", headers={"Content-Type": "text/html"}))
    with pytest.raises(ApiError) as info:
        client().query_stats(SITE)
    assert "secret" not in str(info.value)


# --- site and URL validation ---------------------------------------------------------------------

@pytest.mark.parametrize("bad", ["example.com", "ftp://example.com/", "https://", "",
                                 "https://u:p@example.com/", "https://example.com/?a=1",
                                 "https://exa mple.com/"])
def test_bad_site_is_refused(bad):
    with pytest.raises(bing.BingError):
        bing.validate_site(bad)


@pytest.mark.parametrize("url,ok", [
    ("https://example.com/a", True), ("https://example.com/", True),
    ("https://EXAMPLE.com/b", True),
    ("http://example.com/a", False), ("https://example.com.evil.test/a", False),
    ("https://sub.example.com/a", False), ("https://example.com:8443/a", False),
    ("https://evil.test/https://example.com/", False),
])
def test_urls_must_be_under_the_site(url, ok):
    assert bing.in_site(SITE, url) is ok


def test_submit_urls_action_is_exact_and_key_free():
    action = bing.submit_urls_action(SITE, ["https://example.com/a", "https://example.com/a",
                                            "https://example.com/b"])
    assert action.method == "POST" and action.url == f"{BING_BASE}/SubmitUrlbatch"
    assert action.body == {"siteUrl": SITE, "urlList": ["https://example.com/a",
                                                        "https://example.com/b"]}
    assert KEY not in action.render() and "apikey" in action.render()


def test_submit_urls_refuses_urls_outside_the_site():
    with pytest.raises(bing.BingError, match="not under"):
        bing.submit_urls_action(SITE, ["https://example.com/a", "https://evil.test/"])


def test_submit_urls_refuses_more_than_one_batch():
    urls = [f"https://example.com/p{i}" for i in range(501)]
    with pytest.raises(bing.BingError, match="500"):
        bing.submit_urls_action(SITE, urls)


def test_submit_feed_action():
    action = bing.submit_feed_action(SITE, "https://example.com/sitemap.xml")
    assert action.url == f"{BING_BASE}/SubmitFeed"
    assert action.body == {"siteUrl": SITE, "feedUrl": "https://example.com/sitemap.xml"}
    with pytest.raises(bing.BingError):
        bing.submit_feed_action(SITE, "https://other.test/sitemap.xml")


# --- quota --------------------------------------------------------------------------------------

def test_quota_is_read_and_enforced(rx):
    rx.get(f"{BING_BASE}/GetUrlSubmissionQuota").mock(return_value=d(
        {"__type": "UrlSubmissionQuota", "DailyQuota": 5, "MonthlyQuota": 24}))
    c = client()
    assert c.url_quota(SITE) == {"daily": 5, "monthly": 24}
    c.check_quota(SITE, 5)
    with pytest.raises(bing.BingError, match="quota"):
        c.check_quota(SITE, 6)


@pytest.mark.parametrize("value", [{"DailyQuota": "5", "MonthlyQuota": 1},
                                   {"DailyQuota": -1, "MonthlyQuota": 1}, {}, None])
def test_an_unreadable_quota_fails_closed(rx, value):
    rx.get(f"{BING_BASE}/GetUrlSubmissionQuota").mock(return_value=d(value))
    with pytest.raises(bing.BingError):
        client().check_quota(SITE, 1)


def test_monthly_quota_is_also_enforced(rx):
    rx.get(f"{BING_BASE}/GetUrlSubmissionQuota").mock(return_value=d(
        {"DailyQuota": 50, "MonthlyQuota": 2}))
    with pytest.raises(bing.BingError, match="monthly"):
        client().check_quota(SITE, 3)


def test_execute_posts_exactly_the_printed_body(rx):
    route = rx.post(f"{BING_BASE}/SubmitUrlbatch").mock(return_value=d(None))
    action = bing.submit_urls_action(SITE, ["https://example.com/a"])
    client().execute(action)
    assert json.loads(route.calls[0].request.content) == action.body
    assert route.calls[0].request.url.params["apikey"] == KEY


def test_gsc_import_is_guidance_only(rx):
    route = rx.route().mock(return_value=d(None))
    text = bing.gsc_import_guidance()
    assert "Search Console" in text and "Import" in text
    assert not route.called
