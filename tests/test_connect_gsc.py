"""Search Console REST client: contract tests against respx mocks (no network, no account)."""
import json
from pathlib import Path

import httpx
import pytest
import respx
from omnirank.connect import gsc
from omnirank.connect.constants import (
    SITE_VERIFICATION_TOKEN_ENDPOINT,
    URL_INSPECTION_DAILY_LIMIT_PER_SITE,
    URL_INSPECTION_ENDPOINT,
    WEBMASTERS_BASE,
)
from omnirank.connect.http import ApiClient, ApiError


@pytest.fixture(autouse=True)
def _no_network():
    """Every request must be mocked: an unmocked one raises instead of leaving the machine."""
    with respx.mock(assert_all_called=False):
        yield

SITE = "https://example.com/"
ENC = "https%3A%2F%2Fexample.com%2F"
TOKEN = "ya29.a0AfB_byC3kLmN0pQrStUvWxYz-1234567890_abcdefghijKLMNOPQRS"


def client(**kw):
    api = ApiClient(lambda: TOKEN, sleep=lambda s: None, rng=lambda: 1.0, now=lambda: 0.0,
                    max_retries=kw.pop("max_retries", 2))
    return gsc.GscClient(api, **kw)


# --- property and indexing-api rules ----------------------------------------------------------

@pytest.mark.parametrize("site", ["https://example.com/", "http://example.com/blog/",
                                  "sc-domain:example.com", "sc-domain:বাংলা.example"])
def test_valid_properties(site):
    assert gsc.validate_property(site) == site


@pytest.mark.parametrize("site, match", [
    ("https://example.com", "trailing slash"),
    ("example.com", "sc-domain:"),
    ("ftp://example.com/", "sc-domain:"),
    ("sc-domain:", "domain"),
    ("sc-domain:https://example.com", "domain"),
    ("https://exa mple.com/", "property"),
    ("https://example.com/" + "a" * 3000 + "/", "long"),
])
def test_invalid_properties_are_refused_never_guessed(site, match):
    with pytest.raises(gsc.GscError, match=match):
        gsc.validate_property(site)


@pytest.mark.parametrize("ctype", ["JobPosting", "BroadcastEvent", " jobposting "])
def test_indexing_api_allows_only_jobposting_and_broadcastevent(ctype):
    gsc.assert_indexing_api_allowed(ctype)


@pytest.mark.parametrize("ctype", ["Article", "Product", "VideoObject", "WebPage", "", None,
                                   "JobPostingX", "Job Posting", "BlogPosting"])
def test_indexing_api_refuses_everything_else(ctype):
    with pytest.raises(gsc.IndexingApiRefused) as exc:
        gsc.assert_indexing_api_allowed(ctype)
    assert "JobPosting" in str(exc.value) and "sitemap" in str(exc.value)


# --- sites and sitemaps -----------------------------------------------------------------------

@respx.mock
def test_list_sites_validates_entries():
    respx.get(f"{WEBMASTERS_BASE}/sites").mock(return_value=httpx.Response(200, json={
        "siteEntry": [{"siteUrl": SITE, "permissionLevel": "siteOwner"},
                      {"siteUrl": 5, "permissionLevel": "x"}, "junk",
                      {"siteUrl": "sc-domain:example.org"}]}))
    sites = client().list_sites()
    assert sites == [{"siteUrl": SITE, "permissionLevel": "siteOwner"},
                     {"siteUrl": "sc-domain:example.org", "permissionLevel": None}]


@respx.mock
def test_list_sites_with_no_entries_is_empty_not_an_error():
    respx.get(f"{WEBMASTERS_BASE}/sites").mock(return_value=httpx.Response(200, json={}))
    assert client().list_sites() == []


@respx.mock
def test_list_sites_with_wrong_type_is_an_error():
    respx.get(f"{WEBMASTERS_BASE}/sites").mock(return_value=httpx.Response(
        200, json={"siteEntry": "nope"}))
    with pytest.raises(gsc.GscError, match="siteEntry"):
        client().list_sites()


@respx.mock
def test_get_site_and_sitemaps_encode_the_property():
    respx.get(f"{WEBMASTERS_BASE}/sites/{ENC}").mock(return_value=httpx.Response(
        200, json={"siteUrl": SITE, "permissionLevel": "siteFullUser"}))
    sm = respx.get(f"{WEBMASTERS_BASE}/sites/{ENC}/sitemaps").mock(
        return_value=httpx.Response(200, json={"sitemap": [
            {"path": "https://example.com/sitemap.xml", "lastSubmitted": "2026-11-01T00:00:00Z",
             "isPending": False, "errors": "0", "warnings": "1",
             "contents": [{"type": "web", "submitted": "120", "indexed": "100"}]},
            {"path": None}]}))
    c = client()
    assert c.get_site(SITE)["permissionLevel"] == "siteFullUser"
    maps = c.list_sitemaps(SITE)
    assert sm.called
    assert maps == [{"path": "https://example.com/sitemap.xml",
                     "lastSubmitted": "2026-11-01T00:00:00Z", "lastDownloaded": None,
                     "isPending": False, "errors": "0", "warnings": "1",
                     "contents": [{"type": "web", "submitted": "120", "indexed": "100"}]}]


def test_sitemap_write_action_describes_the_exact_request():
    a = client().sitemap_action(SITE, "https://example.com/sitemap.xml", "submit")
    assert a.method == "PUT"
    assert a.url == (f"{WEBMASTERS_BASE}/sites/{ENC}/sitemaps/"
                     "https%3A%2F%2Fexample.com%2Fsitemap.xml")
    assert a.body is None
    assert a.scopes == ("https://www.googleapis.com/auth/webmasters",)
    d = client().sitemap_action(SITE, "https://example.com/sitemap.xml", "delete")
    assert d.method == "DELETE"


@pytest.mark.parametrize("site, feed", [
    ("https://example.com/", "https://evil.example/sitemap.xml"),
    ("https://example.com/blog/", "https://example.com/sitemap.xml"),
    ("sc-domain:example.com", "https://notexample.com/sitemap.xml"),
    ("https://example.com/", "/sitemap.xml"),
    ("https://example.com/", "javascript:alert(1)"),
])
def test_sitemaps_outside_the_property_are_refused(site, feed):
    with pytest.raises(gsc.GscError, match="not under"):
        client().sitemap_action(site, feed, "submit")


def test_subdomain_sitemap_is_inside_a_domain_property():
    a = client().sitemap_action("sc-domain:example.com", "https://blog.example.com/s.xml",
                                "submit")
    assert a.method == "PUT"


@respx.mock
def test_submit_executes_put_with_no_body():
    route = respx.put(f"{WEBMASTERS_BASE}/sites/{ENC}/sitemaps/"
                      "https%3A%2F%2Fexample.com%2Fsitemap.xml").mock(
        return_value=httpx.Response(204))
    a = client().sitemap_action(SITE, "https://example.com/sitemap.xml", "submit")
    assert client().execute(a) == {}
    assert route.calls[0].request.content == b""


# --- search analytics ---------------------------------------------------------------------------

def row(keys, clicks=1, imp=10, ctr=0.1, pos=5.0):
    return {"keys": keys, "clicks": clicks, "impressions": imp, "ctr": ctr, "position": pos}


@respx.mock
def test_query_paginates_with_startrow_until_a_short_page():
    url = f"{WEBMASTERS_BASE}/sites/{ENC}/searchAnalytics/query"
    pages = [
        {"rows": [row(["a", "https://example.com/a"]), row(["b", "https://example.com/b"])]},
        {"rows": [row(["c", "https://example.com/c"]), row(["d", "https://example.com/d"])]},
        {"rows": [row(["e", "https://example.com/e"])]},
    ]
    route = respx.post(url).mock(side_effect=[httpx.Response(200, json=p) for p in pages])
    res = client().query(SITE, "2026-10-01", "2026-10-31", ["query", "page"], row_limit=2,
                         max_rows=100)
    bodies = [json.loads(c.request.content) for c in route.calls]
    assert [b["startRow"] for b in bodies] == [0, 2, 4]
    assert all(b["rowLimit"] == 2 and b["dimensions"] == ["query", "page"] for b in bodies)
    assert bodies[0]["startDate"] == "2026-10-01" and bodies[0]["type"] == "web"
    assert [r.dims["query"] for r in res.rows] == ["a", "b", "c", "d", "e"]
    assert res.truncated is False and res.skipped == 0


@respx.mock
def test_query_stops_at_max_rows_and_says_truncated():
    url = f"{WEBMASTERS_BASE}/sites/{ENC}/searchAnalytics/query"
    route = respx.post(url).mock(return_value=httpx.Response(200, json={
        "rows": [row([str(i)]) for i in range(3)]}))
    res = client().query(SITE, "2026-10-01", "2026-10-31", ["query"], row_limit=3, max_rows=7)
    assert len(res.rows) == 7
    assert res.truncated is True
    assert route.call_count == 3
    assert json.loads(route.calls[2].request.content)["rowLimit"] == 1


@respx.mock
def test_query_with_no_rows_key_is_empty():
    respx.post(f"{WEBMASTERS_BASE}/sites/{ENC}/searchAnalytics/query").mock(
        return_value=httpx.Response(200, json={"responseAggregationType": "byProperty"}))
    res = client().query(SITE, "2026-10-01", "2026-10-31", ["query"])
    assert res.rows == [] and res.truncated is False


@respx.mock
def test_query_skips_malformed_rows_and_counts_them():
    rows = [
            row(["ok"]),
            row(["too", "many"]),
            row([5]),
            {"keys": ["x"], "clicks": "1", "impressions": 1, "ctr": 0.1, "position": 1},
            row(["neg"], clicks=-1),
            row(["nan"], pos=float("nan")),
            row(["ctr"], ctr=1.5),
            row(["bool"], imp=True),
            "junk", None,
            row(["বাংলা কীওয়ার্ড"], clicks=3.0),
        ]
    # json.dumps writes NaN (not strict JSON); Python's parser, like many, accepts it
    respx.post(f"{WEBMASTERS_BASE}/sites/{ENC}/searchAnalytics/query").mock(
        return_value=httpx.Response(200, text=json.dumps({"rows": rows}),
                                    headers={"Content-Type": "application/json"}))
    res = client().query(SITE, "2026-10-01", "2026-10-31", ["query"])
    assert [r.dims["query"] for r in res.rows] == ["ok", "বাংলা কীওয়ার্ড"]
    assert res.skipped == 9


@respx.mock
def test_query_rows_not_a_list_is_an_error():
    respx.post(f"{WEBMASTERS_BASE}/sites/{ENC}/searchAnalytics/query").mock(
        return_value=httpx.Response(200, json={"rows": {"a": 1}}))
    with pytest.raises(gsc.GscError, match="rows"):
        client().query(SITE, "2026-10-01", "2026-10-31", ["query"])


@respx.mock
def test_query_more_rows_than_asked_is_capped():
    respx.post(f"{WEBMASTERS_BASE}/sites/{ENC}/searchAnalytics/query").mock(
        return_value=httpx.Response(200, json={"rows": [row([str(i)]) for i in range(50)]}))
    res = client().query(SITE, "2026-10-01", "2026-10-31", ["query"], row_limit=10,
                         max_rows=10)
    assert len(res.rows) == 10


@pytest.mark.parametrize("kwargs, match", [
    ({"dimensions": ["query", "query"]}, "twice"),
    ({"dimensions": ["hour"]}, "dimension"),
    ({"dimensions": ["keyword"]}, "dimension"),
    ({"start": "2026-11-01", "end": "2026-10-01"}, "after"),
    ({"start": "2026-13-01"}, "YYYY-MM-DD"),
    ({"end": "2026-12-31"}, "future"),
    ({"search_type": "shopping"}, "type"),
    ({"row_limit": 0}, "row"),
    ({"row_limit": 25_001}, "row"),
    ({"max_rows": 0}, "max"),
])
def test_query_arguments_are_validated_before_any_request(kwargs, match):
    args = {"start": "2026-10-01", "end": "2026-10-31", "dimensions": ["query"]}
    args.update(kwargs)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(url__regex=r".*").mock(return_value=httpx.Response(200, json={}))
        with pytest.raises(gsc.GscError, match=match):
            client().query(SITE, args["start"], args["end"], args["dimensions"],
                           search_type=args.get("search_type", "web"),
                           row_limit=args.get("row_limit", 25_000),
                           max_rows=args.get("max_rows", 100_000))
        assert not route.called


# --- URL inspection with quota -------------------------------------------------------------------

def inspection(verdict="PASS", coverage="Submitted and indexed"):
    return {"inspectionResult": {
        "inspectionResultLink": "https://search.google.com/search-console/inspect?x",
        "indexStatusResult": {"verdict": verdict, "coverageState": coverage,
                              "robotsTxtState": "ALLOWED", "indexingState": "INDEXING_ALLOWED",
                              "lastCrawlTime": "2026-11-20T10:00:00Z",
                              "pageFetchState": "SUCCESSFUL",
                              "googleCanonical": "https://example.com/a",
                              "userCanonical": "https://example.com/a"},
        "richResultsResult": {"verdict": "PASS", "detectedItems": [
            {"richResultType": "Breadcrumbs"}, {"richResultType": 5}]},
        "mobileUsabilityResult": {"verdict": "PASS"}}}


@respx.mock
def test_inspect_summarises_known_fields_only():
    route = respx.post(URL_INSPECTION_ENDPOINT).mock(
        return_value=httpx.Response(200, json=inspection()))
    s = client().inspect(SITE, "https://example.com/a")
    body = json.loads(route.calls[0].request.content)
    assert body == {"inspectionUrl": "https://example.com/a", "siteUrl": SITE}
    assert s["verdict"] == "PASS" and s["coverageState"] == "Submitted and indexed"
    assert s["googleCanonical"] == "https://example.com/a"
    assert s["richResultTypes"] == ["Breadcrumbs"]
    assert s["mobileUsabilityVerdict"] == "PASS"


@respx.mock
def test_inspect_with_missing_sections_returns_nones():
    respx.post(URL_INSPECTION_ENDPOINT).mock(return_value=httpx.Response(200, json={
        "inspectionResult": {"indexStatusResult": {"verdict": 7}}}))
    s = client().inspect(SITE, "https://example.com/a")
    assert s["verdict"] is None and s["coverageState"] is None
    assert s["richResultTypes"] == []


@respx.mock
def test_inspect_without_inspection_result_is_an_error():
    respx.post(URL_INSPECTION_ENDPOINT).mock(return_value=httpx.Response(200, json={"x": 1}))
    with pytest.raises(gsc.GscError, match="inspectionResult"):
        client().inspect(SITE, "https://example.com/a")


class FakeQuota(gsc.InspectionQuota):
    def __init__(self, used=0, limit=URL_INSPECTION_DAILY_LIMIT_PER_SITE):
        self.used, self.limit = used, limit
        self.root = Path(".")

    def remaining(self, site):
        return self.limit - self.used

    def consume(self, site):
        self.used += 1


@respx.mock
def test_batch_dedupes_skips_out_of_property_and_respects_max():
    route = respx.post(URL_INSPECTION_ENDPOINT).mock(
        return_value=httpx.Response(200, json=inspection()))
    urls = ["https://example.com/a", "https://example.com/a", "https://other.com/x",
            "https://example.com/b", "https://example.com/c"]
    res = gsc.inspect_batch(client(), SITE, urls, quota=FakeQuota(), max_urls=2)
    assert [r["url"] for r in res.results] == ["https://example.com/a", "https://example.com/b"]
    assert res.outside_property == ["https://other.com/x"]
    assert res.not_inspected == ["https://example.com/c"]
    assert route.call_count == 2
    assert "max" in res.stopped_reason


@respx.mock
def test_batch_stops_at_the_daily_quota_and_never_hammers():
    route = respx.post(URL_INSPECTION_ENDPOINT).mock(
        return_value=httpx.Response(200, json=inspection()))
    quota = FakeQuota(used=URL_INSPECTION_DAILY_LIMIT_PER_SITE - 2)
    urls = [f"https://example.com/{i}" for i in range(5)]
    res = gsc.inspect_batch(client(), SITE, urls, quota=quota, max_urls=100)
    assert route.call_count == 2
    assert len(res.results) == 2 and len(res.not_inspected) == 3
    assert "2000" in res.stopped_reason and "quota" in res.stopped_reason
    assert quota.used == URL_INSPECTION_DAILY_LIMIT_PER_SITE


@respx.mock
def test_batch_stops_on_429_and_records_the_rest():
    respx.post(URL_INSPECTION_ENDPOINT).mock(side_effect=[
        httpx.Response(200, json=inspection()),
        httpx.Response(429, json={"error": {"message": "Quota exceeded"}})])
    urls = [f"https://example.com/{i}" for i in range(4)]
    res = gsc.inspect_batch(client(max_retries=0), SITE, urls, quota=FakeQuota(),
                            max_urls=100)
    assert len(res.results) == 1
    assert res.not_inspected == urls[1:]
    assert "429" in res.stopped_reason


@respx.mock
def test_batch_continues_past_a_single_bad_url_but_stops_on_403():
    respx.post(URL_INSPECTION_ENDPOINT).mock(side_effect=[
        httpx.Response(400, json={"error": {"message": "bad url"}}),
        httpx.Response(200, json=inspection()),
        httpx.Response(403, json={"error": {"message": "no access"}})])
    urls = [f"https://example.com/{i}" for i in range(4)]
    res = gsc.inspect_batch(client(max_retries=0), SITE, urls, quota=FakeQuota(),
                            max_urls=100)
    assert [r["url"] for r in res.results] == [urls[1]]
    assert res.errors[0]["url"] == urls[0]
    assert res.not_inspected == urls[2:]          # the refused URL is not inspected either
    assert "403" in res.stopped_reason


def test_per_minute_limiter_sleeps_instead_of_exceeding():
    clock, sleeps = [0.0], []

    def sleep(s):
        sleeps.append(s)
        clock[0] += s

    lim = gsc.MinuteLimiter(3, now=lambda: clock[0], sleep=sleep)
    for _ in range(3):
        lim.wait()
    assert sleeps == []
    lim.wait()
    assert sleeps == [60.0]


def test_quota_file_counts_per_site_per_day(tmp_path, monkeypatch):
    q = gsc.InspectionQuota(tmp_path)
    assert q.remaining(SITE) == URL_INSPECTION_DAILY_LIMIT_PER_SITE
    q.consume(SITE)
    q.consume(SITE)
    q2 = gsc.InspectionQuota(tmp_path)              # persisted
    assert q2.remaining(SITE) == URL_INSPECTION_DAILY_LIMIT_PER_SITE - 2
    assert q2.remaining("sc-domain:example.org") == URL_INSPECTION_DAILY_LIMIT_PER_SITE
    monkeypatch.setenv("OMNIRANK_AS_OF", "2026-11-30")
    assert gsc.InspectionQuota(tmp_path).remaining(SITE) == URL_INSPECTION_DAILY_LIMIT_PER_SITE


def test_corrupt_quota_file_fails_closed(tmp_path):
    (tmp_path / ".omnirank").mkdir()
    (tmp_path / ".omnirank" / "connect-quota.json").write_text("{garbage")
    with pytest.raises(gsc.GscError, match="quota"):
        gsc.InspectionQuota(tmp_path).remaining(SITE)


def test_quota_file_with_bad_counts_fails_closed(tmp_path):
    (tmp_path / ".omnirank").mkdir()
    (tmp_path / ".omnirank" / "connect-quota.json").write_text(json.dumps(
        {"url-inspection": {SITE: {"date": "2026-11-29", "count": "lots"}}}))
    with pytest.raises(gsc.GscError, match="quota"):
        gsc.InspectionQuota(tmp_path).remaining(SITE)


# --- verification helper ---------------------------------------------------------------------

@respx.mock
@pytest.mark.parametrize("site, method, kind", [
    ("https://example.com/", "FILE", "SITE"), ("https://example.com/", "META", "SITE"),
    ("sc-domain:example.com", "DNS_TXT", "INET_DOMAIN")])
def test_verification_token_request(site, method, kind):
    route = respx.post(SITE_VERIFICATION_TOKEN_ENDPOINT).mock(return_value=httpx.Response(
        200, json={"method": method, "token": "google12cfc68677988bb4.html"
                   if method == "FILE" else "abcDEF123_-"}))
    token = client().verification_token(site, method)
    body = json.loads(route.calls[0].request.content)
    ident = "example.com" if kind == "INET_DOMAIN" else site
    assert body == {"site": {"type": kind, "identifier": ident}, "verificationMethod": method}
    assert token


@pytest.mark.parametrize("site, method", [("sc-domain:example.com", "FILE"),
                                          ("https://example.com/", "DNS_TXT"),
                                          ("https://example.com/", "ANALYTICS")])
def test_verification_method_must_fit_the_property(site, method):
    with pytest.raises(gsc.GscError, match="method"):
        client().verification_token(site, method)


@pytest.mark.parametrize("method, token, expect", [
    ("FILE", "google12cfc68677988bb4.html", "google12cfc68677988bb4.html"),
    ("META", "abcDEF123_-", '<meta name="google-site-verification" content="abcDEF123_-" />'),
    ("META", '<meta name="google-site-verification" content="abcDEF123_-" />',
     '<meta name="google-site-verification" content="abcDEF123_-" />'),
    ("DNS_TXT", "google-site-verification=abcDEF123_-", "google-site-verification=abcDEF123_-"),
    ("DNS_TXT", "abcDEF123_-", "google-site-verification=abcDEF123_-"),
])
def test_verification_instructions_are_exact_and_never_claim_success(method, token, expect):
    site = "sc-domain:example.com" if method == "DNS_TXT" else "https://example.com/"
    text = gsc.verification_instructions(site, method, token)
    assert expect in text
    assert "not verified yet" in text.lower()
    assert "verified successfully" not in text.lower()


@pytest.mark.parametrize("method, token", [
    ("FILE", "../../etc/passwd"), ("FILE", "a/b.html"), ("META", '"><script>x</script>'),
    ("META", '<meta name="other" content="x" />'), ("DNS_TXT", "x y; rm -rf"), ("FILE", ""),
    ("FILE", "a" * 500)])
def test_unexpected_token_shapes_are_refused(method, token):
    site = "sc-domain:example.com" if method == "DNS_TXT" else "https://example.com/"
    with pytest.raises(gsc.GscError, match="token"):
        gsc.verification_instructions(site, method, token)


@respx.mock
def test_verification_token_api_error_is_redacted():
    respx.post(SITE_VERIFICATION_TOKEN_ENDPOINT).mock(return_value=httpx.Response(
        403, json={"error": {"message": f"denied for Bearer {TOKEN}"}}))
    with pytest.raises(ApiError) as exc:
        client().verification_token(SITE, "META")
    assert TOKEN not in str(exc.value)


@pytest.mark.parametrize("site", ["https://example.com:99999/", "https://[::1/"])
def test_unparseable_properties_are_refused(site):
    with pytest.raises(gsc.GscError):
        gsc.validate_property(site)


@pytest.mark.parametrize("url", ["https://example.com:99999/a", "https://[::1/a", "",
                                 "https://example.com.evil.test/a", "http://example.com/a",
                                 "https://example.com:8443/a"])
def test_in_property_rejects_lookalikes_and_bad_urls(url):
    assert gsc.in_property(SITE, url) is False
