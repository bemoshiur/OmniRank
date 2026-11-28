"""ApiClient additions for slice 4 task 2: host allow-list, credentials in a query parameter
(Bing), raw 2xx responses (IndexNow) and the Bing error shape. Every request is mocked."""
import httpx
import pytest
import respx
from omnirank.connect import secrets
from omnirank.connect.http import ApiClient, ApiError


@pytest.fixture(autouse=True)
def rx():
    """Every request must be mocked: an unmocked one raises instead of leaving the machine."""
    secrets.forget_secrets()
    with respx.mock(assert_all_called=False) as router:
        yield router
    secrets.forget_secrets()


KEY = "0123456789abcdef0123456789abcdef"     # Bing-style 32-hex API key
TOKEN = "ya29.a0AfB_byC3kLmN0pQrStUvWxYz-1234567890_abcdefghijKLMNOPQRS"


def client(**kw):
    return ApiClient(kw.pop("token", None), sleep=lambda s: None, rng=lambda: 1.0,
                     now=lambda: 1_700_000_000.0, **kw)


# --- host allow-list ---------------------------------------------------------------------------

def test_allowed_host_is_sent(rx):
    route = rx.get("https://ssl.bing.com/x").mock(return_value=httpx.Response(200, json={}))
    client(allowed_hosts={"ssl.bing.com"}).request("GET", "https://ssl.bing.com/x")
    assert route.called


@pytest.mark.parametrize("url", [
    "https://evil.example/x",
    "https://ssl.bing.com.evil.example/x",
    "https://evilssl.bing.com/x",
    "http://ssl.bing.com/x",                      # not https
    "https://user:pw@ssl.bing.com/x",            # userinfo
    "https://ssl.bing.com:8443/x",               # non-default port
    "ftp://ssl.bing.com/x",
    "ssl.bing.com/x",
])
def test_other_hosts_are_refused_before_any_request_or_token(rx, url):
    calls = []

    def provider():
        calls.append(1)
        return TOKEN

    route = rx.route().mock(return_value=httpx.Response(200, json={}))
    c = client(token=provider, allowed_hosts={"ssl.bing.com"})
    with pytest.raises(ApiError, match="not an allowed host|refusing"):
        c.request("GET", url)
    assert not route.called
    assert calls == []                               # the credential was never even read


def test_host_check_is_case_insensitive_but_exact(rx):
    route = rx.get("https://ssl.bing.com/x").mock(return_value=httpx.Response(200, json={}))
    client(allowed_hosts={"ssl.bing.com"}).request("GET", "https://SSL.Bing.COM/x")
    assert route.called


def test_redirect_to_an_allowed_host_is_still_not_followed(rx):
    rx.get("https://ssl.bing.com/x").mock(return_value=httpx.Response(
        302, headers={"Location": "https://ssl.bing.com/y"}))
    other = rx.get("https://ssl.bing.com/y").mock(return_value=httpx.Response(200, json={}))
    with pytest.raises(ApiError, match="HTTP 302"):
        client(allowed_hosts={"ssl.bing.com"}).request("GET", "https://ssl.bing.com/x")
    assert not other.called


# --- query-parameter credential ----------------------------------------------------------------

def test_query_credential_is_added_at_send_time_and_never_in_messages(rx):
    secrets.register_secret(KEY)
    route = rx.get("https://ssl.bing.com/x").mock(return_value=httpx.Response(
        400, json={"ErrorCode": 3, "Message": "InvalidApiKey"}))
    c = client(allowed_hosts={"ssl.bing.com"}, query_credential=("apikey", lambda: KEY))
    with pytest.raises(ApiError) as info:
        c.request("GET", "https://ssl.bing.com/x", params={"siteUrl": "https://a.test/"})
    sent = route.calls[0].request
    assert sent.url.params["apikey"] == KEY
    assert sent.url.params["siteUrl"] == "https://a.test/"
    assert "Authorization" not in sent.headers
    assert KEY not in str(info.value)
    assert "InvalidApiKey" in str(info.value)        # the Bing error shape is shown


def test_query_credential_is_redacted_from_a_transport_error_echoing_the_url(rx):
    secrets.register_secret(KEY)
    rx.get("https://ssl.bing.com/x").mock(side_effect=httpx.ConnectError(
        f"failed for https://ssl.bing.com/x?apikey={KEY}"))
    c = client(allowed_hosts={"ssl.bing.com"}, query_credential=("apikey", lambda: KEY),
               max_retries=0)
    with pytest.raises(ApiError) as info:
        c.request("GET", "https://ssl.bing.com/x")
    assert KEY not in str(info.value)


def test_query_credential_and_bearer_are_exclusive(rx):
    with pytest.raises(ValueError):
        ApiClient(lambda: TOKEN, query_credential=("apikey", lambda: KEY))


def test_a_credential_requires_an_allow_list(rx):
    with pytest.raises(ValueError, match="allowed_hosts"):
        ApiClient(None, query_credential=("apikey", lambda: KEY))


# --- raw 2xx (IndexNow answers 200/202 with an empty or non-JSON body) --------------------------

@pytest.mark.parametrize("status,body", [(200, b""), (202, b"Accepted"), (200, b"<html>ok")])
def test_raw_mode_returns_the_status_without_parsing(rx, status, body):
    rx.post("https://api.indexnow.org/indexnow").mock(
        return_value=httpx.Response(status, content=body, headers={"Content-Type": "text/html"}))
    got = client(allowed_hosts={"api.indexnow.org"}).request(
        "POST", "https://api.indexnow.org/indexnow", json_body={"a": 1}, auth=False, raw=True)
    assert got == {"httpStatus": status}


def test_raw_mode_still_raises_on_4xx_without_echoing_the_body(rx):
    rx.post("https://api.indexnow.org/indexnow").mock(
        return_value=httpx.Response(422, content=b"<html>secret page</html>",
                                    headers={"Content-Type": "text/html"}))
    with pytest.raises(ApiError) as info:
        client(allowed_hosts={"api.indexnow.org"}).request(
            "POST", "https://api.indexnow.org/indexnow", json_body={}, auth=False, raw=True)
    assert info.value.status == 422
    assert "secret page" not in str(info.value)


def test_raw_mode_still_caps_the_body_size(rx):
    rx.post("https://api.indexnow.org/indexnow").mock(
        return_value=httpx.Response(200, content=b"x" * 5000))
    with pytest.raises(ApiError, match="larger than"):
        client(allowed_hosts={"api.indexnow.org"}, max_bytes=1000).request(
            "POST", "https://api.indexnow.org/indexnow", json_body={}, auth=False, raw=True)


def test_bing_error_message_is_truncated_and_redacted(rx):
    secrets.register_secret(KEY)
    rx.get("https://ssl.bing.com/x").mock(return_value=httpx.Response(
        400, json={"ErrorCode": 3, "Message": f"bad key {KEY} " + "z" * 5000}))
    with pytest.raises(ApiError) as info:
        client(allowed_hosts={"ssl.bing.com"}).request("GET", "https://ssl.bing.com/x")
    assert KEY not in str(info.value)
    assert len(str(info.value)) < 1000
