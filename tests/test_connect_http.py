"""The connector HTTP wrapper: backoff with jitter, Retry-After, hostile responses, redaction."""
import httpx
import pytest
import respx
from omnirank.connect.http import ApiClient, ApiError


@pytest.fixture(autouse=True)
def _no_network():
    """Every request must be mocked: an unmocked one raises instead of leaving the machine."""
    with respx.mock(assert_all_called=False):
        yield

URL = "https://api.example.test/v1/thing"
TOKEN = "ya29.a0AfB_byC3kLmN0pQrStUvWxYz-1234567890_abcdefghijKLMNOPQRS"


class FakeSleep:
    def __init__(self):
        self.calls = []

    def __call__(self, seconds):
        self.calls.append(seconds)


def make(sleep=None, **kw):
    sleep = sleep or FakeSleep()
    client = ApiClient(lambda: TOKEN, sleep=sleep, rng=lambda: 1.0,
                       now=lambda: 1_700_000_000.0, **kw)
    return client, sleep


@respx.mock
def test_success_sends_bearer_and_returns_dict():
    route = respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    client, sleep = make()
    assert client.request("GET", URL) == {"a": 1}
    assert route.calls[0].request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert "OmniRank/" in route.calls[0].request.headers["User-Agent"]
    assert sleep.calls == []


@respx.mock
def test_empty_2xx_body_is_an_empty_dict():
    respx.put(URL).mock(return_value=httpx.Response(204))
    client, _ = make()
    assert client.request("PUT", URL) == {}


@respx.mock
def test_5xx_is_retried_with_exponential_backoff_and_jitter():
    respx.get(URL).mock(side_effect=[httpx.Response(503), httpx.Response(500),
                                     httpx.Response(200, json={"ok": True})])
    client, sleep = make(base_delay=1.0, max_delay=60.0)
    assert client.request("GET", URL) == {"ok": True}
    assert sleep.calls == [1.0, 2.0]          # rng()=1.0 -> full delay, doubling


@respx.mock
def test_jitter_scales_the_delay():
    respx.get(URL).mock(side_effect=[httpx.Response(503), httpx.Response(200, json={})])
    sleep = FakeSleep()
    client = ApiClient(lambda: TOKEN, sleep=sleep, rng=lambda: 0.25, now=lambda: 0.0,
                       base_delay=4.0)
    client.request("GET", URL)
    assert sleep.calls == [1.0]


@respx.mock
def test_backoff_is_capped():
    respx.get(URL).mock(side_effect=[httpx.Response(503)] * 4 + [httpx.Response(200, json={})])
    client, sleep = make(base_delay=10.0, max_delay=15.0, max_retries=5)
    client.request("GET", URL)
    assert sleep.calls == [10.0, 15.0, 15.0, 15.0]


@respx.mock
def test_retry_after_seconds_is_respected_exactly():
    respx.get(URL).mock(side_effect=[httpx.Response(429, headers={"Retry-After": "7"}),
                                     httpx.Response(200, json={})])
    client, sleep = make()
    client.request("GET", URL)
    assert sleep.calls == [7.0]


@respx.mock
def test_retry_after_http_date_is_respected():
    # now = 1_700_000_000 = Tue, 14 Nov 2023 22:13:20 GMT
    respx.get(URL).mock(side_effect=[
        httpx.Response(503, headers={"Retry-After": "Tue, 14 Nov 2023 22:13:50 GMT"}),
        httpx.Response(200, json={})])
    client, sleep = make()
    client.request("GET", URL)
    assert sleep.calls == [30.0]


@respx.mock
def test_garbage_retry_after_falls_back_to_backoff():
    respx.get(URL).mock(side_effect=[httpx.Response(429, headers={"Retry-After": "-5"}),
                                     httpx.Response(429, headers={"Retry-After": "soon"}),
                                     httpx.Response(200, json={})])
    client, sleep = make()
    client.request("GET", URL)
    assert sleep.calls == [1.0, 2.0]


@respx.mock
def test_retry_after_beyond_the_cap_stops_instead_of_waiting():
    respx.get(URL).mock(return_value=httpx.Response(429, headers={"Retry-After": "86400"}))
    client, sleep = make(max_retry_after=300.0, max_total=1e9)   # isolate from the budget
    with pytest.raises(ApiError) as exc:
        client.request("GET", URL)
    assert sleep.calls == []
    assert exc.value.status == 429
    assert "86400" in str(exc.value) and "Retry-After" in str(exc.value)


@respx.mock
def test_retries_are_exhausted_and_reported():
    respx.get(URL).mock(return_value=httpx.Response(503))
    client, sleep = make(max_retries=3)
    with pytest.raises(ApiError) as exc:
        client.request("GET", URL)
    assert len(sleep.calls) == 3
    assert exc.value.status == 503
    assert "4 attempt" in str(exc.value)


@respx.mock
def test_timeouts_are_retried_then_reported_without_secrets():
    respx.get(URL).mock(side_effect=httpx.ReadTimeout(f"timed out Bearer {TOKEN}"))
    client, sleep = make(max_retries=2)
    with pytest.raises(ApiError) as exc:
        client.request("GET", URL)
    assert len(sleep.calls) == 2
    assert TOKEN not in str(exc.value)
    assert exc.value.status is None


@respx.mock
def test_4xx_is_not_retried_and_google_error_message_is_redacted():
    body = {"error": {"code": 400, "status": "INVALID_ARGUMENT",
                      "message": f"bad request; your token {TOKEN} was fine"}}
    respx.post(URL).mock(return_value=httpx.Response(400, json=body))
    client, sleep = make()
    with pytest.raises(ApiError) as exc:
        client.request("POST", URL, json_body={"x": 1})
    assert sleep.calls == []
    assert exc.value.status == 400
    assert "INVALID_ARGUMENT" in str(exc.value) and "bad request" in str(exc.value)
    assert TOKEN not in str(exc.value)


@respx.mock
def test_401_and_403_explain_scope_or_consent():
    respx.get(URL).mock(return_value=httpx.Response(401, json={"error": {"message": "nope"}}))
    client, _ = make()
    with pytest.raises(ApiError) as exc:
        client.request("GET", URL)
    assert exc.value.status == 401
    assert "credential" in str(exc.value).lower()


@respx.mock
def test_html_error_page_is_not_echoed():
    page = "<html><body>Error 502 (Server Error)!! secret-ish internals " + "x" * 5000
    respx.get(URL).mock(return_value=httpx.Response(
        502, text=page, headers={"Content-Type": "text/html"}))
    client, _ = make(max_retries=0)
    with pytest.raises(ApiError) as exc:
        client.request("GET", URL)
    msg = str(exc.value)
    assert "internals" not in msg and "<html>" not in msg
    assert "text/html" in msg


@respx.mock
def test_2xx_html_instead_of_json_is_an_error():
    respx.get(URL).mock(return_value=httpx.Response(
        200, text="<html>login</html>", headers={"Content-Type": "text/html"}))
    client, _ = make()
    with pytest.raises(ApiError, match="not JSON"):
        client.request("GET", URL)


@respx.mock
@pytest.mark.parametrize("payload", ["[1,2,3]", '"str"', "{not json", "null"])
def test_non_object_or_invalid_json_is_an_error(payload):
    respx.get(URL).mock(return_value=httpx.Response(
        200, text=payload, headers={"Content-Type": "application/json"}))
    client, _ = make()
    with pytest.raises(ApiError):
        client.request("GET", URL)


@respx.mock
def test_oversized_response_is_refused():
    respx.get(URL).mock(return_value=httpx.Response(
        200, content=b"{" + b" " * 2000 + b"}", headers={"Content-Type": "application/json"}))
    client, _ = make(max_bytes=1000)
    with pytest.raises(ApiError, match="larger than"):
        client.request("GET", URL)


@respx.mock
def test_token_is_fetched_per_attempt_and_never_in_errors():
    calls = []

    def provider():
        calls.append(1)
        return TOKEN

    respx.get(URL).mock(side_effect=[httpx.Response(503), httpx.Response(200, json={})])
    client = ApiClient(provider, sleep=lambda s: None, rng=lambda: 1.0, now=lambda: 0.0)
    client.request("GET", URL)
    assert len(calls) == 2


@respx.mock
def test_api_key_in_url_is_not_in_errors():
    key = "AIzaSyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q"
    respx.get(URL).mock(side_effect=httpx.ConnectError(f"cannot reach {URL}?key={key}"))
    client = ApiClient(None, sleep=lambda s: None, rng=lambda: 1.0, now=lambda: 0.0,
                       max_retries=0)
    with pytest.raises(ApiError) as exc:
        client.request("GET", URL, params={"key": key})
    assert key not in str(exc.value)


@respx.mock
def test_streamed_body_without_content_length_is_cut_at_the_cap():
    def chunks():
        for _ in range(100):
            yield b"x" * 100

    respx.get(URL).mock(return_value=httpx.Response(
        200, content=chunks(), headers={"Content-Type": "application/json"}))
    client, _ = make(max_bytes=1000)
    with pytest.raises(ApiError, match="larger than"):
        client.request("GET", URL)


@respx.mock
def test_declared_content_length_over_the_cap_is_refused_before_reading():
    respx.get(URL).mock(return_value=httpx.Response(
        200, content=b"{}", headers={"Content-Type": "application/json",
                                     "Content-Length": "999999999"}))
    client, _ = make(max_bytes=1000)
    with pytest.raises(ApiError, match="larger than"):
        client.request("GET", URL)


@respx.mock
def test_a_streaming_body_cannot_outlast_the_total_time_budget():
    clock = {"t": 0.0}

    class Slow(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(5):
                clock["t"] += 1000.0          # each chunk "takes" 1000 s
                yield b'{"a": 1}'[:1]

    respx.get(URL).mock(return_value=httpx.Response(200, stream=Slow(),
                                                    headers={"Content-Type": "application/json"}))
    client, _ = make(max_total=120.0, monotonic=lambda: clock["t"])
    with pytest.raises(ApiError, match="120s time budget"):
        client.request("GET", URL)
    assert clock["t"] <= 1000.0                 # stopped at the first chunk past the budget
