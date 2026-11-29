"""omnirank.brief.serp: offline SERP files (three shapes) and the BYOK provider clients
(respx only; fake keys; no network, no real accounts)."""
import base64
import json
from pathlib import Path

import httpx
import pytest
import respx
from omnirank.brief import serp
from omnirank.connect import secrets
from omnirank.connect.http import ApiError

FIX = Path(__file__).parent / "fixtures" / "brief"
SERPER_KEY = "serperFAKEfakeFAKE0123456789abcdef"
DFS_LOGIN, DFS_PASSWORD = "owner@example.com", "dfsFAKEpassword0123"


@pytest.fixture(autouse=True)
def _forget():
    secrets.forget_secrets()
    yield
    secrets.forget_secrets()


def test_serper_file_is_normalised():
    s = serp.load_serp_file(FIX / "serp-serper.json")
    assert s.query == "cold brew coffee" and s.provider == "serper"
    assert [r.url for r in s.results] == ["https://a.example/cold-brew",
                                          "https://b.example/guide", "https://c.example/how"]
    assert s.questions == ["Is cold brew stronger than iced coffee?",
                           "How long should cold brew steep?"]


def test_dataforseo_file_keeps_only_organic_items_and_paa_questions():
    s = serp.load_serp_file(FIX / "serp-dataforseo.json")
    assert s.provider == "dataforseo" and s.query == "চা বানানোর নিয়ম"
    assert [r.url for r in s.results] == ["https://b1.example/cha", "https://b2.example/dudh-cha"]
    assert s.questions == ["চা কিভাবে বানাতে হয়?"]


def test_generic_file():
    s = serp.load_serp_file(FIX / "serp-generic.json")
    assert s.provider == "file" and s.query == "running shoes" and len(s.results) == 2
    assert s.questions == ["How should running shoes fit?"]


@pytest.mark.parametrize("payload", [
    [], "x", {"organic": "nope"}, {"query": 5, "results": []},
    {"tasks": [{"result": [{"items": "x"}]}]},
])
def test_unusable_shapes_are_refused(payload, tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps(payload))
    with pytest.raises(serp.SerpError):
        serp.load_serp_file(p)


def test_hostile_entries_are_dropped_not_trusted(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"query": "q", "results": [
        {"url": "javascript:alert(1)"}, {"url": "ftp://x.example/"},
        {"url": "https://user:pw@x.example/"}, {"url": 7}, {"url": "https://ok.example/a"},
        {"url": "https://ok.example/a"}, {"url": "https://ok.example/" + "a" * 5000}],
        "questions": ["ok?", 5, "x" * 2000, "bad\x1b[2Jline?"]}))
    s = serp.load_serp_file(p)
    assert [r.url for r in s.results] == ["https://ok.example/a"]
    assert s.questions[0] == "ok?" and all("\x1b" not in q for q in s.questions)
    assert all(len(q) <= serp.MAX_QUESTION_CHARS for q in s.questions)


def test_too_large_or_invalid_json_file_is_refused(tmp_path):
    p = tmp_path / "s.json"
    p.write_bytes(b"{" * 10)
    with pytest.raises(serp.SerpError):
        serp.load_serp_file(p)
    big = tmp_path / "big.json"
    big.write_bytes(b" " * (serp.MAX_SERP_FILE_BYTES + 1))
    with pytest.raises(serp.SerpError, match="larger"):
        serp.load_serp_file(big)


def test_results_are_capped(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"query": "q", "results": [
        {"url": f"https://x{i}.example/"} for i in range(500)]}))
    assert len(serp.load_serp_file(p).results) == serp.MAX_RESULTS


@respx.mock
def test_serper_client_sends_key_in_header_only_and_to_the_exact_host():
    route = respx.post("https://google.serper.dev/search").mock(return_value=httpx.Response(
        200, json=json.loads((FIX / "serp-serper.json").read_text())))
    s = serp.fetch_serper("cold brew coffee", key=SERPER_KEY, num=10, gl="us", hl="en")
    req = route.calls.last.request
    assert req.headers["X-API-KEY"] == SERPER_KEY
    assert SERPER_KEY not in str(req.url)
    assert json.loads(req.content) == {"q": "cold brew coffee", "num": 10, "gl": "us",
                                       "hl": "en"}
    assert s.provider == "serper" and len(s.results) == 3
    assert secrets.is_registered(SERPER_KEY)


@respx.mock
def test_serper_client_is_not_retried_and_errors_are_redacted():
    route = respx.post("https://google.serper.dev/search").mock(
        return_value=httpx.Response(503, json={"message": f"bad key {SERPER_KEY}"}))
    with pytest.raises(ApiError) as exc:
        serp.fetch_serper("q", key=SERPER_KEY, num=10)
    assert route.call_count == 1                       # a paid call is sent once
    assert SERPER_KEY not in str(exc.value)


@respx.mock
def test_dataforseo_client_uses_basic_auth_and_checks_task_status():
    route = respx.post("https://api.dataforseo.com/v3/serp/google/organic/live/advanced").mock(
        return_value=httpx.Response(
            200, json=json.loads((FIX / "serp-dataforseo.json").read_text())))
    s = serp.fetch_dataforseo("চা বানানোর নিয়ম", login=DFS_LOGIN, password=DFS_PASSWORD,
                              depth=10, location_code=2840, language_code="bn")
    req = route.calls.last.request
    token = base64.b64encode(f"{DFS_LOGIN}:{DFS_PASSWORD}".encode()).decode()
    assert req.headers["Authorization"] == f"Basic {token}"
    assert DFS_PASSWORD not in str(req.url) and token not in str(req.url)
    assert json.loads(req.content) == [{"keyword": "চা বানানোর নিয়ম", "location_code": 2840,
                                        "language_code": "bn", "depth": 10}]
    assert len(s.results) == 2
    assert secrets.is_registered(token) and secrets.is_registered(DFS_PASSWORD)


@respx.mock
def test_dataforseo_task_error_is_an_error():
    respx.post("https://api.dataforseo.com/v3/serp/google/organic/live/advanced").mock(
        return_value=httpx.Response(200, json={"status_code": 20000, "tasks": [
            {"status_code": 40501, "status_message": "Invalid Field", "result": None}]}))
    with pytest.raises(serp.SerpError, match="40501"):
        serp.fetch_dataforseo("q", login=DFS_LOGIN, password=DFS_PASSWORD, depth=10)


def test_split_dataforseo_credentials():
    assert serp.split_credentials("a@b.c:pw:with:colons") == ("a@b.c", "pw:with:colons")
    for bad in ("nocolon", ":pw", "login:"):
        with pytest.raises(serp.SerpError):
            serp.split_credentials(bad)


def test_serper_response_without_search_parameters_uses_the_query():
    s = serp.parse_serper({"organic": [{"link": "https://a.example/"}]}, fallback_query="q1")
    assert s.query == "q1" and len(s.results) == 1


@pytest.mark.parametrize("url", ["https://a.example/\u202egnp.exe", "https://a.example/\u200bx",
                                 "https://a.example/\u2066x"])
def test_format_and_bidi_characters_in_urls_are_refused(url):
    assert serp._url_ok(url) is None


@respx.mock
def test_request_functions_return_the_raw_payload_before_parsing():
    respx.post("https://google.serper.dev/search").mock(
        return_value=httpx.Response(200, json={"organic": "not a list"}))
    raw = serp.request_serper("q", key=SERPER_KEY, num=10)
    assert raw == {"organic": "not a list"}
    with pytest.raises(serp.SerpError):
        serp.parse_serper(raw, fallback_query="q")
