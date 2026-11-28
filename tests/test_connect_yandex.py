"""Yandex Webmaster API v4 client: OAuth token from env only, only api.webmaster.yandex.net,
documented methods, gated writes, verification instructions that never claim success.
No network: every request is mocked (respx)."""
import json

import httpx
import pytest
import respx
from omnirank.connect import secrets, yandex
from omnirank.connect.constants import YANDEX_BASE
from omnirank.connect.http import ApiError

TOKEN = "y0_AgAAAAAexampleTokenValue1234567890abcdef"
UID = 123456789
HID = "https:example.com:443"
CODE = "b01288afe67b1595"


@pytest.fixture(autouse=True)
def rx():
    secrets.forget_secrets()
    with respx.mock(assert_all_called=False) as router:
        yield router
    secrets.forget_secrets()


def client():
    return yandex.make_client(TOKEN, sleep=lambda s: None, rng=lambda: 1.0)


# --- token --------------------------------------------------------------------------------------

def test_token_from_env_is_registered(monkeypatch):
    monkeypatch.setenv(yandex.ENV_YANDEX_TOKEN, f" {TOKEN} ")
    assert yandex.token_from_env() == TOKEN
    assert TOKEN not in secrets.redact(f"x {TOKEN}")


def test_missing_token_names_variable_only(monkeypatch):
    monkeypatch.delenv(yandex.ENV_YANDEX_TOKEN, raising=False)
    with pytest.raises(yandex.YandexError, match=yandex.ENV_YANDEX_TOKEN):
        yandex.token_from_env()


def test_token_sent_as_oauth_header_not_in_url(rx):
    route = rx.get(f"{YANDEX_BASE}/user").mock(return_value=httpx.Response(
        200, json={"user_id": UID}))
    assert client().user_id() == UID
    req = route.calls[0].request
    assert req.headers["Authorization"] == f"OAuth {TOKEN}"
    assert TOKEN not in str(req.url)


def test_token_never_reaches_another_host(rx):
    rx.route().mock(return_value=httpx.Response(200, json={}))
    with pytest.raises(ApiError, match="not an allowed host"):
        client().api.request("GET", "https://example.com/steal")
    with pytest.raises(ApiError, match="not an allowed host"):
        client().api.request("GET", "https://api.webmaster.yandex.net.evil.example/v4/user")


# --- validators ---------------------------------------------------------------------------------

@pytest.mark.parametrize("value,ok", [
    (123, True), ("123456789", True), ("0", True), ("", False), ("12a", False),
    ("1\n", False), (True, False), (-1, False), ("1" * 25, False), (None, False),
    ("١٢٣", False), (1.5, False),
])
def test_validate_user_id(value, ok):
    if ok:
        assert yandex.validate_user_id(value) == int(value)
    else:
        with pytest.raises(yandex.YandexError):
            yandex.validate_user_id(value)


@pytest.mark.parametrize("hid,ok", [
    ("https:example.com:443", True), ("http:example.com:80", True),
    ("https:sub.example.co.uk:8443", True), ("https:xn--54b7fta0cc.com:443", True),
    ("https:example.com:443\n", False), ("ftp:example.com:21", False),
    ("https:example.com", False), ("https:example.com:0", False),
    ("https:example.com:70000", False), ("https:exa mple.com:443", False),
    ("https:বাংলা.com:443", False), ("https:example.com:443/../x", False),
    ("https:-bad.com:443", False), ("https:example.com:4a", False), ("", False),
    ("https:ex%2fample.com:443", False), ("https:a:b:443", False),
])
def test_validate_host_id(hid, ok):
    if ok:
        assert yandex.validate_host_id(hid) == hid
    else:
        with pytest.raises(yandex.YandexError):
            yandex.validate_host_id(hid)


def test_host_url_is_normalised_and_idna_encoded():
    assert yandex.validate_host_url("https://Example.com") == "https://example.com"
    assert yandex.validate_host_url("https://example.com/") == "https://example.com"
    assert yandex.validate_host_url("http://example.com:8080/") == "http://example.com:8080"
    assert yandex.validate_host_url("https://বাংলা.com") == "https://" + "বাংলা.com".encode(
        "idna").decode()


@pytest.mark.parametrize("url", [
    "ftp://example.com", "example.com", "https://example.com/path", "https://example.com/?q=1",
    "https://example.com/#f", "https://user@example.com", "https://@example.com",
    "https://example.com\n", "https://exa mple.com", "https://example.com:99999",
    "https://", "https://example.com:0", "javascript:alert(1)", "https://" + "a" * 300 + ".com",
])
def test_host_url_rejects(url):
    with pytest.raises(yandex.YandexError):
        yandex.validate_host_url(url)


def test_sitemap_must_be_on_the_host():
    ok = "https://example.com/sitemap.xml"
    assert yandex.validate_sitemap_url(HID, ok) == ok
    for bad in ("https://evil.example/sitemap.xml", "http://example.com/sitemap.xml",
                "https://example.com.evil.example/s.xml", "https://example.com:8443/s.xml",
                "https://u@example.com/s.xml", "https://example.com/s.xml\n",
                "https://example.com/a b.xml", "ftp://example.com/s.xml", ""):
        with pytest.raises(yandex.YandexError):
            yandex.validate_sitemap_url(HID, bad)


def test_sitemap_scheme_must_match_even_when_the_port_matches():
    with pytest.raises(yandex.YandexError):
        yandex.validate_sitemap_url("https:example.com:80", "http://example.com/s.xml")
    with pytest.raises(yandex.YandexError):
        yandex.validate_sitemap_url("http:example.com:443", "https://example.com/s.xml")


def test_sitemap_default_port_is_equal():
    assert yandex.validate_sitemap_url(HID, "https://example.com:443/s.xml")
    assert yandex.validate_sitemap_url("http:example.com:80", "http://example.com/s.xml")


# --- reads --------------------------------------------------------------------------------------

def test_user_id_rejects_bad_shapes(rx):
    for body in ({}, {"user_id": "x"}, {"user_id": True}, {"user_id": -3}, {"user_id": 1.5}):
        rx.get(f"{YANDEX_BASE}/user").mock(return_value=httpx.Response(200, json=body))
        with pytest.raises(yandex.YandexError):
            client().user_id()


def test_hosts_list_parses_documented_fields(rx):
    rx.get(f"{YANDEX_BASE}/user/{UID}/hosts").mock(return_value=httpx.Response(200, json={
        "hosts": [
            {"host_id": HID, "ascii_host_url": "https://example.com/", "verified": True,
             "unicode_host_url": "https://example.com/",
             "main_mirror": {"host_id": "https:www.example.com:443", "verified": False}},
            {"host_id": "bad host", "ascii_host_url": "x", "verified": True},
            {"host_id": "https:বাংলা.com:443", "verified": 1},
            "junk",
        ]}))
    hosts = client().hosts(UID)
    assert hosts == [{"host_id": HID, "url": "https://example.com/", "verified": True,
                      "main_mirror": "https:www.example.com:443"}]


def test_hosts_entry_with_non_bool_verified_is_skipped_and_text_is_cleaned(rx):
    rx.get(f"{YANDEX_BASE}/user/{UID}/hosts").mock(return_value=httpx.Response(200, json={
        "hosts": [{"host_id": HID, "ascii_host_url": "x", "verified": "yes"},
                  {"host_id": HID, "ascii_host_url": "u\x1b[31m" + "a" * 5000,
                   "verified": False}]}))
    hosts = client().hosts(UID)
    assert len(hosts) == 1 and hosts[0]["verified"] is False
    assert "\x1b" not in hosts[0]["url"] and hosts[0]["url"].startswith("u?[31m")
    assert len(hosts[0]["url"]) == yandex.MAX_FIELD


def test_client_methods_validate_ids_before_building_a_url(rx):
    route = rx.route().mock(return_value=httpx.Response(200, json={}))
    c = client()
    for call in (lambda: c.hosts("1/../2"), lambda: c.hosts("-5"),
                 lambda: c.summary(UID, "https:example.com:443/../x"),
                 lambda: c.verification(UID, "x?y=1"), lambda: c.sitemaps(UID, "a b")):
        with pytest.raises(yandex.YandexError):
            call()
    assert not route.called


def test_hosts_missing_envelope_is_an_error(rx):
    rx.get(f"{YANDEX_BASE}/user/{UID}/hosts").mock(return_value=httpx.Response(200, json={}))
    with pytest.raises(yandex.YandexError, match="hosts"):
        client().hosts(UID)


def test_summary_reads_documented_fields(rx):
    route = rx.get(f"{YANDEX_BASE}/user/{UID}/hosts/{HID}/summary").mock(
        return_value=httpx.Response(200, json={
            "sqi": 120, "excluded_pages_count": 3, "searchable_pages_count": 77,
            "site_problems": {"FATAL": 1, "CRITICAL": 0, "POSSIBLE_PROBLEM": 2,
                              "RECOMMENDATION": 4, "OTHER": 9, "FATAL2": "x"}}))
    s = client().summary(UID, HID)
    assert route.called
    assert s == {"sqi": 120, "excluded_pages": 3, "searchable_pages": 77,
                 "problems": {"FATAL": 1, "CRITICAL": 0, "POSSIBLE_PROBLEM": 2,
                              "RECOMMENDATION": 4}}


def test_summary_ignores_negative_and_bool(rx):
    rx.get(f"{YANDEX_BASE}/user/{UID}/hosts/{HID}/summary").mock(
        return_value=httpx.Response(200, json={"sqi": -1, "excluded_pages_count": True,
                                               "searchable_pages_count": "9"}))
    assert client().summary(UID, HID) == {"sqi": None, "excluded_pages": None,
                                          "searchable_pages": None, "problems": {}}


def test_verification_state_is_reported_as_given_by_yandex(rx):
    rx.get(f"{YANDEX_BASE}/user/{UID}/hosts/{HID}/verification").mock(
        return_value=httpx.Response(200, json={
            "verification_uin": CODE, "verification_state": "VERIFICATION_FAILED",
            "verification_type": "META_TAG", "latest_verification_time": "2026-01-01T00:00:00,000Z",
            "fail_info": {"reason": "META_TAG_NOT_FOUND", "message": "no tag \x1b[31mred"},
            "applicable_verifiers": ["DNS", "HTML_FILE", "META_TAG", "EVIL"]}))
    v = client().verification(UID, HID)
    assert v["code"] == CODE and v["state"] == "VERIFICATION_FAILED"
    assert v["applicable"] == ["DNS", "HTML_FILE", "META_TAG"]
    assert v["fail_reason"] == "META_TAG_NOT_FOUND"
    assert v["fail_message"] == "no tag ?[31mred"


def test_verification_unknown_state_is_not_trusted(rx):
    rx.get(f"{YANDEX_BASE}/user/{UID}/hosts/{HID}/verification").mock(
        return_value=httpx.Response(200, json={"verification_uin": CODE,
                                               "verification_state": "VERIFIED!!"}))
    assert client().verification(UID, HID)["state"] is None


def test_verification_bad_code_shape_is_dropped(rx):
    rx.get(f"{YANDEX_BASE}/user/{UID}/hosts/{HID}/verification").mock(
        return_value=httpx.Response(200, json={"verification_uin": "<script>x</script>",
                                               "verification_state": "NONE"}))
    assert client().verification(UID, HID)["code"] is None


def test_sitemaps_paged_by_last_id(rx):
    def page(request):
        off = request.url.params.get("offset")
        assert request.url.params["limit"] == "100"
        if off in (None, "0"):
            maps = [{"sitemap_id": f"id{i}", "sitemap_url": f"https://example.com/s{i}.xml",
                     "added_date": "2026-01-01T00:00:00,000Z"} for i in range(100)]
        else:
            assert off == "id99"
            maps = [{"sitemap_id": "id100", "sitemap_url": "https://example.com/s100.xml",
                     "added_date": "2026-01-02T00:00:00,000Z"}]
        return httpx.Response(200, json={"sitemaps": maps, "count": 101})
    rx.get(f"{YANDEX_BASE}/user/{UID}/hosts/{HID}/user-added-sitemaps").mock(side_effect=page)
    res = client().sitemaps(UID, HID)
    assert len(res["sitemaps"]) == 101 and res["count"] == 101 and not res["truncated"]
    assert res["sitemaps"][0]["url"] == "https://example.com/s0.xml"


def test_sitemaps_paging_is_bounded(rx):
    n = {"calls": 0}

    def forever(request):
        n["calls"] += 1
        return httpx.Response(200, json={"sitemaps": [
            {"sitemap_id": f"p{n['calls']}-{i}", "sitemap_url": "https://example.com/s.xml",
             "added_date": "d"} for i in range(100)], "count": 10**9})
    rx.get(f"{YANDEX_BASE}/user/{UID}/hosts/{HID}/user-added-sitemaps").mock(side_effect=forever)
    res = client().sitemaps(UID, HID)
    assert n["calls"] == yandex.MAX_SITEMAP_PAGES and res["truncated"]


def test_sitemaps_stops_when_a_page_repeats_the_last_id(rx):
    rx.get(f"{YANDEX_BASE}/user/{UID}/hosts/{HID}/user-added-sitemaps").mock(
        return_value=httpx.Response(200, json={"sitemaps": [
            {"sitemap_id": "same", "sitemap_url": "https://example.com/s.xml",
             "added_date": "d"}] * 100, "count": 500}))
    res = client().sitemaps(UID, HID)
    assert res["truncated"] and len(res["sitemaps"]) <= 200


def test_error_from_yandex_is_shown_and_token_scrubbed(rx):
    rx.get(f"{YANDEX_BASE}/user/{UID}/hosts").mock(return_value=httpx.Response(
        403, json={"error_code": "INVALID_USER_ID", "error_message": f"use 42 {TOKEN}"}))
    with pytest.raises(ApiError) as exc:
        client().hosts(UID)
    text = str(exc.value)
    assert "INVALID_USER_ID" in text and TOKEN not in text and "Google" not in text
    assert "OMNIRANK_YANDEX_TOKEN" in text


def test_reads_are_retried_on_503(rx):
    route = rx.get(f"{YANDEX_BASE}/user").mock(side_effect=[
        httpx.Response(503), httpx.Response(200, json={"user_id": 5})])
    assert client().user_id() == 5 and route.call_count == 2


# --- writes -------------------------------------------------------------------------------------

def test_add_host_action_prints_exact_request():
    a = yandex.add_host_action(UID, "https://example.com/")
    assert (a.method, a.url) == ("POST", f"{YANDEX_BASE}/user/{UID}/hosts")
    assert a.body == {"host_url": "https://example.com"}
    assert a.connector == "yandex" and "example.com" in a.summary
    assert TOKEN not in a.render()


def test_dry_run_without_user_id_uses_a_placeholder():
    a = yandex.add_host_action(None, "https://example.com")
    assert "<user-id>" in a.url


def test_verify_action_url_and_method_validation():
    a = yandex.verify_action(UID, HID, "META_TAG")
    assert a.method == "POST"
    assert a.url == f"{YANDEX_BASE}/user/{UID}/hosts/{HID}/verification?verification_type=META_TAG"
    assert a.body is None
    for bad in ("meta_tag", "WHOIS", "", "META_TAG&x=1", "TXT_FILE"):
        with pytest.raises(yandex.YandexError):
            yandex.verify_action(UID, HID, bad)


def test_add_sitemap_action():
    a = yandex.add_sitemap_action(UID, HID, "https://example.com/sitemap.xml")
    assert a.url == f"{YANDEX_BASE}/user/{UID}/hosts/{HID}/user-added-sitemaps"
    assert a.body == {"url": "https://example.com/sitemap.xml"}
    with pytest.raises(yandex.YandexError):
        yandex.add_sitemap_action(UID, HID, "https://evil.example/s.xml")


def test_write_requests_are_never_retried(rx):
    route = rx.post(f"{YANDEX_BASE}/user/{UID}/hosts").mock(
        return_value=httpx.Response(503, json={"error_code": "X", "error_message": "down"}))
    a = yandex.add_host_action(UID, "https://example.com")
    with pytest.raises(ApiError):
        yandex.execute(client(), a)
    assert route.call_count == 1


def test_execute_sends_documented_body_and_returns_ids(rx):
    route = rx.post(f"{YANDEX_BASE}/user/{UID}/hosts").mock(
        return_value=httpx.Response(201, json={"host_id": HID}))
    out = yandex.execute(client(), yandex.add_host_action(UID, "https://example.com"))
    assert json.loads(route.calls[0].request.content) == {"host_url": "https://example.com"}
    assert route.calls[0].request.headers["Authorization"] == f"OAuth {TOKEN}"
    assert out == {"host_id": HID}


def test_execute_verify_posts_the_query_parameter(rx):
    route = rx.post(f"{YANDEX_BASE}/user/{UID}/hosts/{HID}/verification").mock(
        return_value=httpx.Response(200, json={"verification_state": "IN_PROGRESS"}))
    out = yandex.execute(client(), yandex.verify_action(UID, HID, "DNS"))
    assert route.calls[0].request.url.params["verification_type"] == "DNS"
    assert out == {"state": "IN_PROGRESS"}


def test_execute_verify_drops_an_unknown_state(rx):
    rx.post(f"{YANDEX_BASE}/user/{UID}/hosts/{HID}/verification").mock(
        return_value=httpx.Response(200, json={"verification_state": "EVIL\x1b"}))
    assert yandex.execute(client(), yandex.verify_action(UID, HID, "DNS")) == {}


def test_execute_sitemap_returns_id(rx):
    rx.post(f"{YANDEX_BASE}/user/{UID}/hosts/{HID}/user-added-sitemaps").mock(
        return_value=httpx.Response(201, json={"sitemap_id": "c7-fe:80-c0"}))
    out = yandex.execute(client(), yandex.add_sitemap_action(
        UID, HID, "https://example.com/sitemap.xml"))
    assert out == {"sitemap_id": "c7-fe:80-c0"}


def test_execute_refuses_a_placeholder_user_id(rx):
    a = yandex.add_host_action(None, "https://example.com")
    with pytest.raises(yandex.YandexError, match="user"):
        yandex.execute(client(), a)


# --- instructions -------------------------------------------------------------------------------

def test_instructions_print_exact_placements_and_do_not_claim_success():
    text = yandex.verification_instructions(CODE, "https://example.com/")
    assert f'<meta name="yandex-verification" content="{CODE}" />' in text
    assert f"yandex_{CODE}.html" in text
    assert f"<body>Verification: {CODE}</body>" in text
    assert f"yandex-verification: {CODE}" in text
    low = text.lower()
    assert "does not verify" in low or "not verified" in low
    assert "is verified" not in low and "verification succeeded" not in low


def test_instructions_refuse_a_code_that_could_inject_markup():
    for bad in ('x"><script>', "short", "a" * 100, "abc def12345", CODE + "\n"):
        with pytest.raises(yandex.YandexError):
            yandex.verification_instructions(bad, "https://example.com")


def test_state_line_quotes_yandex_not_omnirank():
    line = yandex.state_line({"state": "VERIFIED", "type": "META_TAG"})
    assert "Yandex reports" in line and "VERIFIED" in line
    assert "Yandex reports no" in yandex.state_line({"state": None, "type": None})
