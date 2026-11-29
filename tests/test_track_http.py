"""ApiClient additions for slice 4 task 4: an API key sent in a request HEADER (Anthropic
`x-api-key`, Gemini `x-goog-api-key`) and fixed extra headers (`anthropic-version`), so no
LLM key ever travels in a URL."""
import httpx
import pytest
import respx
from omnirank.connect import secrets
from omnirank.connect.http import ApiClient, ApiError

KEY = "sk-ant-api03-EXAMPLEexampleEXAMPLEexample0123456789abcdef"
HOST = "api.example.test"


@pytest.fixture(autouse=True)
def rx():
    secrets.forget_secrets()
    with respx.mock(assert_all_called=False) as router:
        yield router
    secrets.forget_secrets()


def client(**kw):
    kw.setdefault("allowed_hosts", [HOST])
    return ApiClient(None, sleep=lambda s: None, rng=lambda: 1.0,
                     header_credential=("x-api-key", lambda: KEY), **kw)


def test_header_credential_is_sent_in_the_named_header_not_the_url(rx):
    route = rx.post(f"https://{HOST}/v1/m").mock(return_value=httpx.Response(200, json={}))
    client().request("POST", f"https://{HOST}/v1/m", json_body={"a": 1})
    req = route.calls[0].request
    assert req.headers["x-api-key"] == KEY
    assert "Authorization" not in req.headers
    assert KEY not in str(req.url)


def test_extra_headers_are_sent(rx):
    route = rx.post(f"https://{HOST}/v1/m").mock(return_value=httpx.Response(200, json={}))
    client(extra_headers={"anthropic-version": "2023-06-01"}).request(
        "POST", f"https://{HOST}/v1/m", json_body={})
    assert route.calls[0].request.headers["anthropic-version"] == "2023-06-01"


def test_header_credential_needs_an_allow_list():
    with pytest.raises(ValueError):
        ApiClient(None, header_credential=("x-api-key", lambda: KEY))


def test_header_credential_cannot_be_combined_with_a_bearer_token():
    with pytest.raises(ValueError):
        ApiClient(lambda: "t", allowed_hosts=[HOST], header_credential=("x-api-key", lambda: KEY))


@pytest.mark.parametrize("name", ["", "x api key", "x-api-key\r\nEvil: 1", "a" * 80, "x:y"])
def test_bad_header_names_are_rejected(name):
    with pytest.raises(ValueError):
        ApiClient(None, allowed_hosts=[HOST], header_credential=(name, lambda: KEY))


@pytest.mark.parametrize("headers", [{"x-a": "v\r\nEvil: 1"}, {"bad name": "v"},
                                     {"Authorization": "Bearer x"}, {"x-api-key": "k"}])
def test_bad_extra_headers_are_rejected(headers):
    with pytest.raises(ValueError):
        client(extra_headers=headers)


def test_key_is_not_read_for_a_refused_host(rx):
    read = []

    def provider():
        read.append(1)
        return KEY
    c = ApiClient(None, allowed_hosts=[HOST], header_credential=("x-api-key", provider))
    with pytest.raises(ApiError):
        c.request("POST", "https://evil.test/v1/m", json_body={})
    assert read == []


def test_error_echoing_the_key_is_redacted(rx):
    secrets.register_secret(KEY)
    rx.post(f"https://{HOST}/v1/m").mock(return_value=httpx.Response(
        401, json={"type": "error", "error": {"type": "authentication_error",
                                              "message": f"invalid x-api-key {KEY}"}}))
    with pytest.raises(ApiError) as exc:
        client().request("POST", f"https://{HOST}/v1/m", json_body={}, max_retries=0)
    assert KEY not in str(exc.value)
    assert exc.value.status == 401
