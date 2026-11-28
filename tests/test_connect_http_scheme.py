"""ApiClient additions for slice 4 task 3: a non-Bearer authorization scheme (Yandex uses
`OAuth <token>`), a connector-specific 401/403 hint and the Yandex error body shape."""
import httpx
import pytest
import respx
from omnirank.connect import secrets
from omnirank.connect.http import ApiClient, ApiError

TOKEN = "y0_AgAAAAAexampleTokenValue1234567890abcdef"


@pytest.fixture(autouse=True)
def rx():
    secrets.forget_secrets()
    with respx.mock(assert_all_called=False) as router:
        yield router
    secrets.forget_secrets()


def client(**kw):
    return ApiClient(lambda: TOKEN, sleep=lambda s: None, rng=lambda: 1.0, **kw)


def test_default_scheme_is_bearer(rx):
    route = rx.get("https://x.example/a").mock(return_value=httpx.Response(200, json={}))
    client().request("GET", "https://x.example/a")
    assert route.calls[0].request.headers["Authorization"] == f"Bearer {TOKEN}"


def test_custom_scheme_is_used_exactly(rx):
    route = rx.get("https://x.example/a").mock(return_value=httpx.Response(200, json={}))
    client(auth_scheme="OAuth").request("GET", "https://x.example/a")
    assert route.calls[0].request.headers["Authorization"] == f"OAuth {TOKEN}"


@pytest.mark.parametrize("scheme", ["", "Bad Scheme", "OAuth\r\nX: y", "a" * 40, "Bearer:"])
def test_invalid_scheme_is_rejected(scheme):
    with pytest.raises(ValueError):
        client(auth_scheme=scheme)


def test_scheme_not_sent_to_a_refused_host(rx):
    called = []
    c = ApiClient(lambda: called.append(1) or TOKEN, auth_scheme="OAuth",
                  allowed_hosts={"api.webmaster.yandex.net"})
    with pytest.raises(ApiError, match="not an allowed host"):
        c.request("GET", "https://evil.example/a")
    assert not called


def test_google_hint_is_the_default_and_can_be_replaced(rx):
    rx.get("https://x.example/a").mock(return_value=httpx.Response(
        403, json={"error": {"message": "nope"}}))
    with pytest.raises(ApiError, match="Google Cloud"):
        client().request("GET", "https://x.example/a")
    with pytest.raises(ApiError) as exc:
        client(auth_hint="check the Yandex token").request("GET", "https://x.example/a")
    assert "Google Cloud" not in str(exc.value) and "check the Yandex token" in str(exc.value)


def test_yandex_error_body_is_shown_truncated_and_redacted(rx):
    long = "x" * 1000
    rx.get("https://x.example/a").mock(return_value=httpx.Response(
        404, json={"error_code": "HOST_NOT_VERIFIED", "error_message": long,
                   "host_id": "https:example.com:443"}))
    with pytest.raises(ApiError) as exc:
        client().request("GET", "https://x.example/a")
    text = str(exc.value)
    assert "HOST_NOT_VERIFIED" in text and "x" * 300 in text and "x" * 301 not in text


def test_yandex_error_echoing_the_token_is_redacted(rx):
    secrets.register_secret(TOKEN)
    rx.get("https://x.example/a").mock(return_value=httpx.Response(
        403, json={"error_code": "INVALID_USER_ID", "error_message": f"bad {TOKEN}"}))
    with pytest.raises(ApiError) as exc:
        client().request("GET", "https://x.example/a")
    assert TOKEN not in str(exc.value)


def test_non_string_error_code_is_ignored(rx):
    rx.get("https://x.example/a").mock(return_value=httpx.Response(
        400, json={"error_code": {"a": 1}, "error_message": 5}))
    with pytest.raises(ApiError, match="HTTP 400"):
        client().request("GET", "https://x.example/a")
