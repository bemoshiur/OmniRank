"""The four BYOK engine clients (respx, fake keys, no network) and the local storage used by
`omnirank track` (atomic JSON, refuses symlinks / outside-root, redacted raw responses)."""
import json
import os

import httpx
import pytest
import respx
from omnirank.connect import secrets
from omnirank.connect.http import ApiError
from omnirank.track import constants as C
from omnirank.track import engines, storage

KEYS = {"gemini": "AIzaSyFAKEfakeFAKEfakeFAKEfake0123456789",
        "anthropic": "sk-ant-api03-FAKEfakeFAKEfakeFAKEfake0123456789",
        "openai": "sk-proj-FAKEfakeFAKEfakeFAKEfake0123456789",
        "perplexity": "pplx-FAKEfakeFAKEfakeFAKEfake0123456789"}

GEMINI_OK = {
    "candidates": [{"content": {"parts": [{"text": "Acme is a good tool. "},
                                          {"text": "অ্যাকমি ভালো।"}]},
                    "groundingMetadata": {
                        "webSearchQueries": ["best invoicing tool"],
                        "groundingChunks": [
                            {"web": {"uri": "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AbC",
                                     "title": "acme.example"}},
                            {"web": {"uri": "https://www.other.org/page", "title": "Other"}},
                            {"web": {"uri": "javascript:alert(1)", "title": "x"}}]}}],
    "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 30,
                      "thoughtsTokenCount": 5}}
ANTHROPIC_OK = {
    "content": [
        {"type": "server_tool_use", "id": "s1", "name": "web_search", "input": {"query": "q"}},
        {"type": "web_search_tool_result", "tool_use_id": "s1",
         "content": [{"type": "web_search_result", "url": "https://acme.example/x",
                      "title": "t", "encrypted_content": "Eq..."}]},
        {"type": "text", "text": "Acme is reliable.",
         "citations": [{"type": "web_search_result_location", "url": "https://acme.example/x",
                        "title": "t", "cited_text": "..."}]}],
    "usage": {"input_tokens": 6039, "output_tokens": 93,
              "server_tool_use": {"web_search_requests": 1}},
    "stop_reason": "end_turn"}
OPENAI_OK = {
    "output": [
        {"type": "web_search_call", "id": "ws_1", "status": "completed",
         "action": {"type": "search", "query": "q"}},
        {"type": "message", "role": "assistant", "content": [
            {"type": "output_text", "text": "Globex and Acme.",
             "annotations": [{"type": "url_citation", "url": "https://globex.example/",
                              "start_index": 0, "end_index": 3, "title": "G"}]}]}],
    "usage": {"input_tokens": 8100, "output_tokens": 40}}
PERPLEXITY_OK = {
    "id": "r1", "model": "sonar",
    "choices": [{"message": {"role": "assistant", "content": "Try Acme."},
                 "finish_reason": "stop"}],
    "citations": ["https://acme.example/", "https://news.example/a"],
    "search_results": [{"title": "a", "url": "https://acme.example/"}],
    "usage": {"prompt_tokens": 9, "completion_tokens": 4}}
OK = {"gemini": GEMINI_OK, "anthropic": ANTHROPIC_OK, "openai": OPENAI_OK,
      "perplexity": PERPLEXITY_OK}


@pytest.fixture(autouse=True)
def rx():
    secrets.forget_secrets()
    with respx.mock(assert_all_called=False) as router:
        yield router
    secrets.forget_secrets()


def url_for(engine, model=None):
    model = model or C.DEFAULT_MODELS[engine]
    return engines.endpoint(engine, model)


# --- requests ---------------------------------------------------------------------------------

def test_each_engine_sends_its_key_in_a_header_never_in_the_url(rx):
    for engine, key in KEYS.items():
        route = rx.post(url_for(engine)).mock(return_value=httpx.Response(200, json=OK[engine]))
        client = engines.make_client(engine, key)
        engines.ask(engine, client, C.DEFAULT_MODELS[engine], "What is Acme?", 800)
        req = route.calls[-1].request
        assert key not in str(req.url), engine
        if engine == "gemini":
            assert req.headers["x-goog-api-key"] == key
            assert "key=" not in str(req.url)
        elif engine == "anthropic":
            assert req.headers["x-api-key"] == key
            assert req.headers["anthropic-version"] == C.ANTHROPIC_VERSION
        else:
            assert req.headers["Authorization"] == f"Bearer {key}"


def test_request_bodies_cap_output_and_carry_the_prompt(rx):
    bodies = {}
    for engine, key in KEYS.items():
        route = rx.post(url_for(engine)).mock(return_value=httpx.Response(200, json=OK[engine]))
        engines.ask(engine, engines.make_client(engine, key),
                    C.DEFAULT_MODELS[engine], "ঢাকায় সেরা?", 321)
        bodies[engine] = json.loads(route.calls[-1].request.content)
    assert bodies["gemini"]["generationConfig"]["maxOutputTokens"] == 321
    assert bodies["gemini"]["contents"][0]["parts"][0]["text"] == "ঢাকায় সেরা?"
    assert bodies["gemini"]["tools"] == [{"google_search": {}}]
    assert bodies["anthropic"]["max_tokens"] == 321
    assert bodies["anthropic"]["tools"][0]["max_uses"] == C.ANTHROPIC_MAX_SEARCHES
    assert bodies["anthropic"]["tools"][0]["type"] == C.ANTHROPIC_WEB_SEARCH_TOOL
    assert bodies["openai"]["max_output_tokens"] == 321
    assert bodies["openai"]["tools"] == [{"type": "web_search"}]
    assert bodies["perplexity"]["max_tokens"] == 321
    for engine in ("anthropic", "openai", "perplexity"):
        assert bodies[engine]["model"] == C.DEFAULT_MODELS[engine]


def test_clients_are_locked_to_their_host(rx):
    client = engines.make_client("openai", KEYS["openai"])
    with pytest.raises(ApiError, match="not an allowed host"):
        client.request("POST", "https://evil.example/v1/responses", json_body={})


def test_generation_calls_are_never_retried(rx):
    route = rx.post(url_for("openai")).mock(return_value=httpx.Response(503, json={}))
    with pytest.raises(ApiError):
        engines.ask("openai", engines.make_client("openai", KEYS["openai"]),
                    "gpt-4.1-mini", "x", 10)
    assert route.call_count == 1
    route = rx.post(url_for("anthropic")).mock(return_value=httpx.Response(429, json={}))
    with pytest.raises(ApiError):
        engines.ask("anthropic", engines.make_client("anthropic", KEYS["anthropic"]),
                    "claude-haiku-5-5", "x", 10)
    assert route.call_count == 1


def test_auth_error_is_flagged_and_key_redacted(rx):
    secrets.register_secret(KEYS["openai"])
    rx.post(url_for("openai")).mock(return_value=httpx.Response(
        401, json={"error": {"message": f"Incorrect API key provided: {KEYS['openai']}"}}))
    with pytest.raises(ApiError) as exc:
        engines.ask("openai", engines.make_client("openai", KEYS["openai"]), "gpt-4.1-mini",
                    "x", 10)
    assert engines.is_auth_error(exc.value)
    assert KEYS["openai"] not in str(exc.value)


def test_key_from_env_registers_and_never_returns_blank(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", KEYS["openai"])
    assert engines.key_from_env("openai") == KEYS["openai"]
    assert secrets.is_registered(KEYS["openai"])
    monkeypatch.setenv("GEMINI_API_KEY", "   ")
    assert engines.key_from_env("gemini") is None


# --- parsing ----------------------------------------------------------------------------------

def test_parse_gemini_text_usage_and_sources():
    a = engines.parse("gemini", GEMINI_OK)
    assert a.text == "Acme is a good tool. অ্যাকমি ভালো।"
    assert a.usage == {"input_tokens": 12, "output_tokens": 35, "searches": 1}
    assert a.cited_domains == ["acme.example", "other.org"]


def test_parse_anthropic():
    a = engines.parse("anthropic", ANTHROPIC_OK)
    assert a.text == "Acme is reliable."
    assert a.usage == {"input_tokens": 6039, "output_tokens": 93, "searches": 1}
    assert a.cited_domains == ["acme.example"]


def test_parse_openai():
    a = engines.parse("openai", OPENAI_OK)
    assert a.text == "Globex and Acme."
    assert a.usage == {"input_tokens": 8100, "output_tokens": 40, "searches": 1}
    assert a.cited_domains == ["globex.example"]


def test_parse_perplexity():
    a = engines.parse("perplexity", PERPLEXITY_OK)
    assert a.text == "Try Acme."
    assert a.usage == {"input_tokens": 9, "output_tokens": 4, "searches": 0}
    assert a.cited_domains == ["acme.example", "news.example"]


def test_no_citation_structure_means_none_not_empty():
    a = engines.parse("openai", {"output": [{"type": "message", "content": [
        {"type": "output_text", "text": "Hi"}]}], "usage": {"input_tokens": 1,
                                                          "output_tokens": 1}})
    assert a.cited_domains is None
    g = engines.parse("gemini", {"candidates": [{"content": {"parts": [{"text": "x"}]}}]})
    assert g.cited_domains is None and g.usage is None


def test_hostile_or_malformed_responses_do_not_crash():
    for engine in KEYS:
        for data in ({}, {"candidates": "x"}, {"content": [None, 5, {"type": "text"}]},
                     {"output": [{"type": "message", "content": "x"}]},
                     {"choices": [{"message": {"content": 7}}]}, {"usage": {"input_tokens": -1}},
                     {"usage": {"input_tokens": -1, "output_tokens": 5},
                      "usageMetadata": {"promptTokenCount": -1, "candidatesTokenCount": 5}},
                     {"usage": {"input_tokens": True, "output_tokens": 5,
                                "prompt_tokens": -3, "completion_tokens": 5}}):
            a = engines.parse(engine, data)
            assert isinstance(a.text, str)
            assert a.usage is None, (engine, data)


def test_answer_text_is_capped():
    huge = {"choices": [{"message": {"content": "a" * (engines.MAX_TEXT_CHARS + 50)}}]}
    assert len(engines.parse("perplexity", huge).text) == engines.MAX_TEXT_CHARS


# --- storage ----------------------------------------------------------------------------------

def test_atomic_json_write_and_read(tmp_path):
    d = storage.state_subdir(tmp_path, "history")
    storage.write_json(d, "a.json", {"x": "নমস্কার"})
    assert storage.read_json(d / "a.json") == {"x": "নমস্কার"}
    assert oct(os.stat(d).st_mode & 0o777) == "0o700"
    assert not [p for p in d.iterdir() if p.name.startswith(".tmp")]


def test_subdir_refuses_symlinks(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "root"
    root.mkdir()
    (root / ".omnirank").mkdir()
    (root / ".omnirank" / "history").symlink_to(outside)
    with pytest.raises(storage.StorageError, match="is a symlink"):
        storage.state_subdir(root, "history")
    inside = root / "inside"
    inside.mkdir()
    (root / ".omnirank" / "ai-runs").symlink_to(inside)          # even pointing inside root
    with pytest.raises(storage.StorageError, match="is a symlink"):
        storage.state_subdir(root, "ai-runs")
    root2 = tmp_path / "root2"
    root2.mkdir()
    (root2 / ".omnirank").symlink_to(outside)
    with pytest.raises(Exception, match="symlink"):
        storage.state_subdir(root2, "history")


def test_write_refuses_a_symlinked_target_and_bad_names(tmp_path):
    d = storage.state_subdir(tmp_path, "history")
    (tmp_path / "victim").write_text("keep")
    (d / "a.json").symlink_to(tmp_path / "victim")
    with pytest.raises(storage.StorageError):
        storage.write_json(d, "a.json", {})
    assert (tmp_path / "victim").read_text() == "keep"
    for bad in ("../x.json", "a/b.json", ".hidden.json", "x.txt", "", "a\n.json",
                "a.json\n", "a.json/../../b.json"):
        with pytest.raises(storage.StorageError):
            storage.write_json(d, bad, {})


def test_read_refuses_symlink_and_oversize(tmp_path):
    d = storage.state_subdir(tmp_path, "history")
    (tmp_path / "t.json").write_text("{}")
    (d / "l.json").symlink_to(tmp_path / "t.json")
    with pytest.raises(storage.StorageError):
        storage.read_json(d / "l.json")
    (d / "big.json").write_text(" " * 100)
    with pytest.raises(storage.StorageError, match="larger"):
        storage.read_json(d / "big.json", max_bytes=10)


def test_storable_redacts_everything_redact_would_mask():
    secrets.register_secret(KEYS["anthropic"])
    raw = {"headers": {"x-api-key": KEYS["anthropic"]},
           "text": f"use Bearer abcdefghijklmnop and key={KEYS['anthropic']} ok",
           "nested": [{"token": "zzz-secret-zzz"}, "ya29.a0AfB_byC3kLmN0pQrStUvWxYz-12345"]}
    text = storage.storable_json(raw)
    assert KEYS["anthropic"] not in text and "zzz-secret-zzz" not in text
    assert "ya29.a0AfB" not in text and "abcdefghijklmnop" not in text
    assert secrets.redact(text) == text
    json.loads(text)
