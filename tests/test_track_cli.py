"""`omnirank track` and `omnirank track ai` end to end through cli.main (respx, fake keys,
temp project, OMNIRANK_AS_OF pinned; no network, no real accounts, no real money)."""
import io
import json

import httpx
import pytest
import respx
from omnirank.cli import main
from omnirank.connect import secrets
from omnirank.connect.constants import WEBMASTERS_BASE
from omnirank.track import constants as C
from omnirank.track import engines

KEYS = {"gemini": "AIzaSyFAKEfakeFAKEfakeFAKEfake0123456789",
        "anthropic": "sk-ant-api03-FAKEfakeFAKEfakeFAKEfake0123456789",
        "openai": "sk-proj-FAKEfakeFAKEfakeFAKEfake0123456789",
        "perplexity": "pplx-FAKEfakeFAKEfakeFAKEfake0123456789"}
TOKEN = "ya29.a0AfB_byC3kLmN0pQrStUvWxYz-1234567890_abcdefghijKLMNOPQRS"
SITE = "https://example.com/"
QURL = f"{WEBMASTERS_BASE}/sites/https%3A%2F%2Fexample.com%2F/searchAnalytics/query"
CONFIG = {"site": {"name": "Acme", "url": "https://acme.example/",
                   "entityType": "Organization"},
          "competitors": ["Globex"],
          "indexing": {"gscProperty": SITE},
          "track": {"brandAliases": ["অ্যাকমি"]}}
PROMPTS = {"version": 1, "prompts": [
    {"id": "branded-1", "category": "branded", "text": "What is Acme?"},
    {"id": "local-bn", "category": "local", "text": "ঢাকায় সেরা হিসাব সফটওয়্যার কোনটি?"}]}


class Stdin(io.StringIO):
    def __init__(self, text="", tty=False):
        super().__init__(text)
        self._tty = tty

    def isatty(self):
        return self._tty


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    root = tmp_path / "project"
    root.mkdir()
    (root / ".gitignore").write_text(".omnirank/\n")
    (root / "omnirank.config.json").write_text(json.dumps(CONFIG, ensure_ascii=False))
    (root / "prompts.json").write_text(json.dumps(PROMPTS, ensure_ascii=False))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("OMNIRANK_AS_OF", "2026-11-29")
    for var in ("XDG_CONFIG_HOME", "OMNIRANK_CONFIG_DIR", "GOOGLE_APPLICATION_CREDENTIALS",
                "OMNIRANK_GOOGLE_ACCESS_TOKEN", "OMNIRANK_GOOGLE_OAUTH_CLIENT",
                "OMNIRANK_USE_KEYCHAIN", *C.ENV_KEYS.values()):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(root)
    monkeypatch.setattr("sys.stdin", Stdin())
    secrets.forget_secrets()
    with respx.mock(assert_all_called=False) as router:
        yield {"root": root, "rx": router, "mp": monkeypatch}
    secrets.forget_secrets()


def set_keys(env, *engs):
    for e in engs:
        env["mp"].setenv(C.ENV_KEYS[e], KEYS[e])


ANSWERS = {
    "gemini": {"candidates": [{"content": {"parts": [{"text": "Acme is good. Globex too."}]},
                               "groundingMetadata": {"webSearchQueries": ["q"],
                                                     "groundingChunks": [
                                                         {"web": {"uri": "https://acme.example/a",
                                                                  "title": "a"}}]}}],
               "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 20}},
    "openai": {"output": [{"type": "web_search_call", "id": "w"},
                          {"type": "message", "content": [{"type": "output_text",
                                                           "text": "Globex leads.",
                                                           "annotations": [
                                                               {"type": "url_citation",
                                                                "url": "https://globex.example/"}]}]}],
               "usage": {"input_tokens": 8010, "output_tokens": 30}},
}


def mock_engine(env, engine, answer=None, status=200):
    model = C.DEFAULT_MODELS[engine]
    return env["rx"].post(engines.endpoint(engine, model)).mock(
        return_value=httpx.Response(status, json=answer if answer is not None
                                    else ANSWERS[engine]))


def run_dirs(root):
    d = root / ".omnirank" / "ai-runs"
    return sorted(p for p in d.iterdir()) if d.exists() else []


def all_text(root):
    return "".join(p.read_text(encoding="utf-8") for p in root.rglob("*") if p.is_file()
                   and ".omnirank" in p.parts)


# --- search side ------------------------------------------------------------------------------

def gsc(env, clicks):
    def handler(request):
        body = json.loads(request.content)
        if body["dimensions"] == []:
            rows = [{"clicks": clicks, "impressions": 1000, "ctr": clicks / 1000,
                     "position": 8.0}]
        else:
            rows = [{"keys": ["acme"], "clicks": clicks, "impressions": 500, "ctr": 0.1,
                     "position": 3.0}]
        return httpx.Response(200, json={"rows": rows[body["startRow"]:]})
    env["rx"].post(QURL).mock(side_effect=handler)


def test_track_saves_a_baseline_then_prints_deltas(env, capsys, monkeypatch):
    monkeypatch.setenv("OMNIRANK_GOOGLE_ACCESS_TOKEN", TOKEN)
    gsc(env, 100)
    monkeypatch.setenv("OMNIRANK_AS_OF", "2026-11-22")
    assert main(["track", "--since", "7d"]) == 0
    out = capsys.readouterr().out
    assert "No previous snapshot" in out and "clicks 100" in out
    gsc(env, 112)
    monkeypatch.setenv("OMNIRANK_AS_OF", "2026-11-29")
    assert main(["track", "--since", "7d"]) == 0
    out = capsys.readouterr().out
    assert "clicks 112 (+12 vs previous run)" in out
    files = list((env["root"] / ".omnirank" / "history").iterdir())
    assert len(files) == 2
    assert TOKEN not in all_text(env["root"])


def test_track_json_output(env, capsys, monkeypatch):
    monkeypatch.setenv("OMNIRANK_GOOGLE_ACCESS_TOKEN", TOKEN)
    gsc(env, 5)
    assert main(["track", "--since", "28d", "--json", "--site", SITE]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["snapshot"]["days"] == 28 and data["previous"] is None


def test_track_without_property_is_a_usage_error(env, capsys, monkeypatch):
    (env["root"] / "omnirank.config.json").write_text(json.dumps(
        {"site": CONFIG["site"]}))
    monkeypatch.setenv("OMNIRANK_GOOGLE_ACCESS_TOKEN", TOKEN)
    assert main(["track"]) == 2
    assert "--site" in capsys.readouterr().err


def test_track_bad_since(env, capsys):
    assert main(["track", "--since", "7"]) == 2


# --- ai: estimate -----------------------------------------------------------------------------

def test_estimate_needs_no_key_sends_nothing_writes_nothing(env, capsys):
    assert main(["track", "ai", "--prompts", "prompts.json", "--estimate"]) == 0
    out = capsys.readouterr().out
    for e in C.ENGINES:
        assert C.DEFAULT_MODELS[e] in out
    assert "Total" in out and "VERIFY BEFORE RELYING" in out
    assert not env["rx"].calls
    assert not (env["root"] / ".omnirank").exists()


def test_estimate_json(env, capsys):
    assert main(["track", "ai", "--prompts", "prompts.json", "--estimate", "--json",
                 "--engines", "gemini,openai", "--runs", "6"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert set(data["estimate"]["engines"]) == {"gemini", "openai"}
    assert data["estimate"]["calls"] == 2 * 2 * 6


def test_runs_below_five_are_refused_unless_explicitly_allowed(env, capsys):
    assert main(["track", "ai", "--prompts", "prompts.json", "--estimate", "--runs", "3"]) == 2
    assert "at least 5" in capsys.readouterr().err
    assert main(["track", "ai", "--prompts", "prompts.json", "--estimate", "--runs", "3",
                 "--allow-few-runs"]) == 0
    assert "variance estimates are unreliable" in capsys.readouterr().err


def test_unknown_engine_and_bad_max_cost(env, capsys):
    assert main(["track", "ai", "--prompts", "prompts.json", "--estimate",
                 "--engines", "bard"]) == 2
    assert main(["track", "ai", "--prompts", "prompts.json", "--estimate",
                 "--max-cost", "-1"]) == 2


# --- ai: real run guards ----------------------------------------------------------------------

def test_real_run_without_keys_is_refused_before_anything(env, capsys):
    assert main(["track", "ai", "--prompts", "prompts.json", "--yes"]) == 2
    assert "GEMINI_API_KEY" in capsys.readouterr().err
    assert not env["rx"].calls


def test_requested_engine_without_key_is_refused(env, capsys):
    set_keys(env, "gemini")
    assert main(["track", "ai", "--prompts", "prompts.json", "--engines", "gemini,openai",
                 "--yes"]) == 2
    assert "OPENAI_API_KEY" in capsys.readouterr().err
    assert not env["rx"].calls


def test_non_tty_without_yes_refuses_and_sends_nothing(env, capsys):
    set_keys(env, "gemini")
    route = mock_engine(env, "gemini")
    assert main(["track", "ai", "--prompts", "prompts.json"]) == 2
    captured = capsys.readouterr()
    assert "Cost estimate" in captured.out
    assert "not a terminal" in captured.err
    assert route.call_count == 0
    log = (env["root"] / ".omnirank" / "connect-log.jsonl").read_text()
    assert '"outcome": "refused"' in log


def test_declined_prompt_sends_nothing(env, capsys, monkeypatch):
    set_keys(env, "gemini")
    route = mock_engine(env, "gemini")
    monkeypatch.setattr("sys.stdin", Stdin("n\n", tty=True))
    assert main(["track", "ai", "--prompts", "prompts.json"]) == 1
    assert route.call_count == 0


def test_estimate_above_the_ceiling_is_refused_before_asking(env, capsys):
    set_keys(env, "anthropic")
    route = mock_engine(env, "anthropic", {"content": []})
    assert main(["track", "ai", "--prompts", "prompts.json", "--yes", "--max-cost",
                 "0.01"]) == 2
    assert "--max-cost" in capsys.readouterr().err
    assert route.call_count == 0


def test_approval_is_logged_before_the_first_call(env, capsys):
    set_keys(env, "gemini")
    seen = []

    def handler(request):
        seen.append((env["root"] / ".omnirank" / "connect-log.jsonl").read_text())
        return httpx.Response(200, json=ANSWERS["gemini"])
    env["rx"].post(engines.endpoint("gemini", C.DEFAULT_MODELS["gemini"])).mock(
        side_effect=handler)
    assert main(["track", "ai", "--prompts", "prompts.json", "--yes"]) == 0
    assert '"outcome": "approved"' in seen[0]


def test_unwritable_log_blocks_the_spend(env, capsys):
    set_keys(env, "gemini")
    route = mock_engine(env, "gemini")
    (env["root"] / ".omnirank").mkdir()
    (env["root"] / ".omnirank" / "connect-log.jsonl").symlink_to(env["root"] / "elsewhere")
    assert main(["track", "ai", "--prompts", "prompts.json", "--yes"]) == 2
    assert route.call_count == 0


# --- ai: a full run ---------------------------------------------------------------------------

def test_full_run_reports_per_engine_and_stores_redacted_raw(env, capsys):
    set_keys(env, "gemini", "openai")
    g = mock_engine(env, "gemini")
    o = mock_engine(env, "openai")
    assert main(["track", "ai", "--prompts", "prompts.json", "--yes"]) == 0
    out = capsys.readouterr().out
    assert g.call_count == 10 and o.call_count == 10
    assert "your brand appeared in 10 of 10 runs" in out          # gemini
    assert "your brand appeared in 0 of 10 runs" in out           # openai
    assert "not user-panel data" in out and "vary from run to run" in out
    assert "ranking is" not in out.lower()
    assert "Cost estimate" in out
    assert "Cross-engine source overlap" in out
    [run] = run_dirs(env["root"])
    results = list(run.glob("*.json"))
    assert len(results) == 21                                     # 20 results + manifest
    stored = all_text(env["root"])
    for k in KEYS.values():
        assert k not in stored
    assert secrets.redact(stored.replace("\n", " ")) == stored.replace("\n", " ")
    rec = json.loads(next(p for p in results if p.name.startswith("gemini")).read_text())
    assert rec["status"] == "ok" and rec["cost_basis"] == "usage"
    assert rec["response"]["candidates"][0]["content"]["parts"][0]["text"].startswith("Acme")


def test_report_reprints_from_stored_results_without_keys_or_network(env, capsys):
    set_keys(env, "gemini")
    mock_engine(env, "gemini")
    assert main(["track", "ai", "--prompts", "prompts.json", "--yes"]) == 0
    capsys.readouterr()
    [run] = run_dirs(env["root"])
    env["mp"].delenv("GEMINI_API_KEY")
    calls = len(env["rx"].calls)
    assert main(["track", "ai", "--report", run.name]) == 0
    out = capsys.readouterr().out
    assert "your brand appeared in 10 of 10 runs" in out
    assert len(env["rx"].calls) == calls


@pytest.mark.parametrize("bad", ["../x", "2026-11-29-zzzzzzzz", "x/y", "2026-11-29-1234567\n"])
def test_report_rejects_bad_run_ids(env, capsys, bad):
    assert main(["track", "ai", "--report", bad]) == 2


def test_report_rejects_a_path_that_only_starts_like_a_run_id(env, capsys):
    set_keys(env, "gemini")
    mock_engine(env, "gemini")
    assert main(["track", "ai", "--prompts", "prompts.json", "--yes"]) == 0
    [run] = run_dirs(env["root"])
    capsys.readouterr()
    assert main(["track", "ai", "--report", f"{run.name}/../{run.name}"]) == 2


def test_error_messages_strip_control_characters(env, capsys):
    assert main(["track", "ai", "--prompts", "missing\x1b[2J.json", "--estimate"]) == 2
    assert "\x1b" not in capsys.readouterr().err


def test_auth_error_aborts_cleanly_without_hammering(env, capsys):
    set_keys(env, "gemini", "openai")
    g = mock_engine(env, "gemini", {"error": {"message": f"bad key {KEYS['gemini']}"}},
                    status=403)
    o = mock_engine(env, "openai")
    assert main(["track", "ai", "--prompts", "prompts.json", "--yes"]) == 2
    err = capsys.readouterr().err
    assert g.call_count == 1
    assert o.call_count <= 1
    assert KEYS["gemini"] not in err
    assert "rejected" in err


def test_rate_limit_stops_that_engine_only(env, capsys):
    set_keys(env, "gemini", "openai")
    g = mock_engine(env, "gemini", {}, status=429)
    o = mock_engine(env, "openai")
    assert main(["track", "ai", "--prompts", "prompts.json", "--yes"]) == 1
    assert g.call_count == 1 and o.call_count == 10


def test_ceiling_stops_the_batch_using_actual_usage(env, capsys):
    set_keys(env, "openai")
    expensive = dict(ANSWERS["openai"])
    expensive["usage"] = {"input_tokens": 2_000_000, "output_tokens": 0}   # $0.80 each
    o = mock_engine(env, "openai", expensive)
    assert main(["track", "ai", "--prompts", "prompts.json", "--yes", "--engines", "openai",
                 "--max-cost", "1.00"]) == 1
    out = capsys.readouterr()
    assert o.call_count == 2
    assert "spending ceiling" in (out.out + out.err)
    assert "was passed" in out.out


def test_resume_skips_completed_calls(env, capsys):
    set_keys(env, "openai")
    expensive = dict(ANSWERS["openai"])
    expensive["usage"] = {"input_tokens": 2_000_000, "output_tokens": 0}
    mock_engine(env, "openai", expensive)
    assert main(["track", "ai", "--prompts", "prompts.json", "--yes", "--engines", "openai",
                 "--max-cost", "1.00"]) == 1
    [run] = run_dirs(env["root"])
    capsys.readouterr()
    o = mock_engine(env, "openai")
    before = o.call_count
    # --max-cost is cumulative per run: $1.62 is already spent
    assert main(["track", "ai", "--resume", run.name, "--yes", "--max-cost", "5"]) == 0
    assert o.call_count - before == 8
    out = capsys.readouterr().out
    assert "8 call(s)" in out
    assert "your brand appeared in 0 of 10 runs" in out


def test_server_error_is_recorded_as_failed_and_not_retried(env, capsys):
    set_keys(env, "openai")
    o = mock_engine(env, "openai", {}, status=500)
    assert main(["track", "ai", "--prompts", "prompts.json", "--yes", "--engines",
                 "openai"]) == 1
    assert o.call_count == 3              # stopped after 3 consecutive failures, 1 try each


def test_model_output_is_never_printed_raw(env, capsys):
    set_keys(env, "openai")
    evil = {"output": [{"type": "message", "content": [
        {"type": "output_text", "text": "Acme \x1b[2J\x1b]0;pwned\x07 rm -rf /"}]}],
        "usage": {"input_tokens": 1, "output_tokens": 1}}
    mock_engine(env, "openai", evil)
    assert main(["track", "ai", "--prompts", "prompts.json", "--yes", "--engines",
                 "openai"]) == 0
    captured = capsys.readouterr()
    assert "\x1b" not in captured.out and "\x1b" not in captured.err


# --- doctor -----------------------------------------------------------------------------------

def test_doctor_reports_llm_key_presence_only(env, capsys):
    set_keys(env, "anthropic")
    main(["doctor", "--offline", "--json"])
    data = json.loads(capsys.readouterr().out)
    checks = {c["check"]: c for c in data["checks"]}
    assert checks["credential env:ANTHROPIC_API_KEY"]["status"] == "present"
    assert checks["credential env:OPENAI_API_KEY"]["status"] == "absent"
    assert KEYS["anthropic"] not in json.dumps(data)


def test_ceiling_is_checked_before_each_call_not_only_after(env, capsys):
    set_keys(env, "openai")
    pricey = dict(ANSWERS["openai"])
    pricey["usage"] = {"input_tokens": 1_212_500, "output_tokens": 0}     # $0.495 each
    o = mock_engine(env, "openai", pricey)
    assert main(["track", "ai", "--prompts", "prompts.json", "--yes", "--engines", "openai",
                 "--max-cost", "1.00"]) == 1
    # after 2 calls $0.99 is spent; the next call's estimate would pass $1.00, so it is
    # never sent
    assert o.call_count == 2


def test_secrets_in_model_output_are_redacted_on_disk(env, capsys):
    set_keys(env, "openai")
    leak = {"output": [{"type": "message", "content": [
        {"type": "output_text", "text": "Acme: set api_key=sk-live-1234567890abcdef and "
                                        "Bearer abcdefghijklmnopqrstu"}]}],
        "usage": {"input_tokens": 1, "output_tokens": 1}}
    mock_engine(env, "openai", leak)
    assert main(["track", "ai", "--prompts", "prompts.json", "--yes", "--engines",
                 "openai"]) == 0
    stored = all_text(env["root"])
    assert "sk-live-1234567890abcdef" not in stored
    assert "abcdefghijklmnopqrstu" not in stored
    rec = json.loads(next(p for p in run_dirs(env["root"])[0].glob("openai-*.json"))
                     .read_text())
    assert rec["text_redacted"] is True
    assert rec["analysis"]["mentioned"] is True


def test_json_run_keeps_stdout_pure_json(env, capsys):
    set_keys(env, "gemini")
    mock_engine(env, "gemini")
    assert main(["track", "ai", "--prompts", "prompts.json", "--yes", "--json"]) == 0
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["summary"]["engines"]["gemini"]["mentioned"] == 10
    assert "not user-panel data" in data["disclaimer"]
    assert "Cost estimate" in captured.err


def test_the_confirmation_does_not_promise_the_ceiling_cannot_be_passed(env, capsys):
    set_keys(env, "openai")
    mock_engine(env, "openai")
    main(["track", "ai", "--prompts", "prompts.json", "--yes", "--engines", "openai"])
    out = capsys.readouterr()
    text = out.out + out.err
    assert "stops before exceeding" not in text
    assert "checked before each call" in text and "single call can cost more" in text
