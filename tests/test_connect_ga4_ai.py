"""`omnirank connect ga4 ai-referrals`: AI-assistant referrals vs organic search over a
window (mocked Data API contract; no network, no real account). Expected numbers are
hand-summed from the mocked rows below."""
import json

import httpx
import pytest
import respx
from omnirank.cli import main
from omnirank.connect import ga4, ga4_ai, secrets
from omnirank.connect.constants import GA4_DATA_BASE
from omnirank.connect.http import ApiClient

TOKEN = "ya29.a0AfB_byC3kLmN0pQrStUvWxYz-1234567890_abcdefghijKLMNOPQRS"
URL = f"{GA4_DATA_BASE}/properties/123:runReport"
METRICS = ["sessions", "engagedSessions", "keyEvents"]

# (date, source, sessions, engaged, key events)
AI_ROWS = [("20261101", "chatgpt.com", 4, 3, 1), ("20261102", "perplexity.ai", 2, 1, 0),
           ("20261102", "chatgpt.com", 1, 1, 0), ("20261127", "claude.ai", 3, 2, 1),
           ("garbage", "chatgpt.com", 9, 9, 9), ("20261201", "chatgpt.com", 9, 9, 9),
           ("20261105", "bing.com", 9, 9, 9)]                  # not in the AI list
ORGANIC_ROWS = [("20261101", 100, 60, 5), ("20261120", 50, 30, 2)]


def _resp(dims, rows, offset=0, limit=None):
    total = len(rows)
    rows = rows[offset:offset + limit if limit is not None else None]
    return httpx.Response(200, json={
        "dimensionHeaders": [{"name": d} for d in dims],
        "metricHeaders": [{"name": m} for m in METRICS],
        "rows": [{"dimensionValues": [{"value": v} for v in r[:len(dims)]],
                  "metricValues": [{"value": str(v)} for v in r[len(dims):]]} for r in rows],
        "rowCount": total})


def _handler(request):
    body = json.loads(request.content)
    dims = [d["name"] for d in body["dimensions"]]
    page = (body["offset"], body["limit"])
    if dims == ["date", "sessionSource"]:
        return _resp(dims, AI_ROWS, *page)
    if dims == ["date"]:
        return _resp(dims, ORGANIC_ROWS, *page)
    return httpx.Response(400, json={"error": {"message": "unexpected"}})


@pytest.fixture
def rx():
    secrets.forget_secrets()
    with respx.mock(assert_all_called=False) as router:
        yield router
    secrets.forget_secrets()


def _client():
    return ga4.Ga4Client(ApiClient(lambda: TOKEN, allowed_hosts=("analyticsdata.googleapis.com",)))


@pytest.mark.parametrize("raw,days", [("28d", 28), ("1d", 1), ("365d", 365), ("90D", 90)])
def test_since_parses(raw, days):
    assert ga4_ai.parse_since(raw) == days


@pytest.mark.parametrize("raw", ["0d", "28", "366d", "28d ", "-3d", "d", "1e3d", "٣d", ""])
def test_since_refuses_anything_else(raw):
    with pytest.raises(ga4.Ga4Error):
        ga4_ai.parse_since(raw)


def test_window_ends_yesterday():
    assert ga4_ai.window(28) == ("2026-11-01", "2026-11-28")     # today pinned 2026-11-29
    assert ga4_ai.window(1) == ("2026-11-28", "2026-11-28")


def test_requests_use_documented_names_and_filters(rx):
    route = rx.post(URL).mock(side_effect=_handler)
    ga4_ai.ai_vs_organic(_client(), "123", 28, ga4.load_ai_referrers())
    bodies = [json.loads(c.request.content) for c in route.calls]
    assert len(bodies) == 2
    ai, organic = bodies
    for b in bodies:
        assert b["dateRanges"] == [{"startDate": "2026-11-01", "endDate": "2026-11-28"}]
        assert [m["name"] for m in b["metrics"]] == METRICS
    assert ai["dimensionFilter"]["filter"]["fieldName"] == "sessionSource"
    assert "chatgpt.com" in ai["dimensionFilter"]["filter"]["inListFilter"]["values"]
    assert organic["dimensionFilter"]["filter"] == {
        "fieldName": "sessionDefaultChannelGroup",
        "stringFilter": {"matchType": "EXACT", "value": "Organic Search"}}


def test_totals_trend_and_lower_bound(rx):
    rx.post(URL).mock(side_effect=_handler)
    rep = ga4_ai.ai_vs_organic(_client(), "123", 28, ga4.load_ai_referrers())
    assert rep["lower_bound"] is True and "LOWER BOUND" in rep["caveat"]
    assert rep["startDate"] == "2026-11-01" and rep["endDate"] == "2026-11-28"
    assert rep["ai"]["totals"] == {"sessions": 10, "engagedSessions": 7, "keyEvents": 2}
    assert rep["organic"]["totals"] == {"sessions": 150, "engagedSessions": 90, "keyEvents": 7}
    assert [(a["name"], a["sessions"]) for a in rep["ai"]["by_assistant"]] == [
        ("ChatGPT", 5), ("Claude", 3), ("Perplexity", 2)]
    assert rep["ai_sessions_per_100_organic"] == 6.67
    assert rep["trend"] == {
        "first_half": {"start": "2026-11-01", "end": "2026-11-14",
                       "ai_sessions": 7, "organic_sessions": 100},
        "second_half": {"start": "2026-11-15", "end": "2026-11-28",
                        "ai_sessions": 3, "organic_sessions": 50}}
    assert rep["skipped_rows"] == 3          # "garbage", a date outside, an unlisted source
    days = {d["date"]: d for d in rep["daily"]}
    assert len(days) == 28
    assert days["2026-11-02"]["ai_sessions"] == 3 and days["2026-11-02"]["organic_sessions"] == 0
    assert days["2026-11-20"]["organic_sessions"] == 50


def test_no_organic_sessions_gives_no_ratio(rx):
    def handler(request):
        dims = [d["name"] for d in json.loads(request.content)["dimensions"]]
        return _resp(dims, AI_ROWS[:1] if len(dims) == 2 else [])
    rx.post(URL).mock(side_effect=handler)
    rep = ga4_ai.ai_vs_organic(_client(), "123", 28, ga4.load_ai_referrers())
    assert rep["ai_sessions_per_100_organic"] is None


def test_one_day_window_has_no_halves(rx):
    rx.post(URL).mock(side_effect=_handler)
    rep = ga4_ai.ai_vs_organic(_client(), "123", 1, ga4.load_ai_referrers())
    assert rep["trend"] is None


# --- CLI ----------------------------------------------------------------------------------

@pytest.fixture
def env(tmp_path, monkeypatch, rx):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for var in ("XDG_CONFIG_HOME", "OMNIRANK_CONFIG_DIR", "GOOGLE_APPLICATION_CREDENTIALS",
                "OMNIRANK_GOOGLE_OAUTH_CLIENT", "OMNIRANK_USE_KEYCHAIN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("OMNIRANK_GOOGLE_ACCESS_TOKEN", TOKEN)
    monkeypatch.chdir(tmp_path)
    return rx


def run(capsys, *argv):
    code = main(list(argv))
    out = capsys.readouterr()
    assert TOKEN not in out.out and TOKEN not in out.err
    return code, out.out, out.err


def test_cli_text(env, capsys):
    env.post(URL).mock(side_effect=_handler)
    code, out, _ = run(capsys, "connect", "ga4", "ai-referrals", "--property", "123")
    assert code == 0
    assert "at least 10" in out and "LOWER BOUND" in out
    assert "Organic Search" in out and "150" in out
    assert "2026-11-01..2026-11-28" in out


def test_cli_json(env, capsys):
    env.post(URL).mock(side_effect=_handler)
    code, out, _ = run(capsys, "connect", "ga4", "ai-referrals", "--property", "123",
                       "--since", "28d", "--json")
    assert code == 0
    data = json.loads(out)
    assert data["property"] == "properties/123" and data["ai"]["totals"]["sessions"] == 10


def test_cli_bad_since_and_property_are_refused_before_any_request(env, capsys):
    route = env.post(URL).mock(side_effect=_handler)
    code, _, err = run(capsys, "connect", "ga4", "ai-referrals", "--property", "123",
                       "--since", "28")
    assert code == 2 and "--since" in err
    code, _, err = run(capsys, "connect", "ga4", "ai-referrals", "--property", "G-ABC")
    assert code == 2
    assert route.call_count == 0


def test_cli_truncation_exits_1(env, capsys, monkeypatch):
    monkeypatch.setattr(ga4_ai, "MAX_ROWS", 2)
    env.post(URL).mock(side_effect=_handler)
    code, out, _ = run(capsys, "connect", "ga4", "ai-referrals", "--property", "123")
    assert code == 1 and "TRUNCATED" in out


def test_existing_report_preset_is_unchanged(env, capsys):
    env.post(URL).mock(return_value=_resp(["sessionSource"], [("chatgpt.com", 4, 3, 0)]))
    code, out, _ = run(capsys, "connect", "ga4", "report", "--property", "123", "--start",
                       "2026-11-01", "--end", "2026-11-28", "--preset", "ai-referrals")
    assert code == 0 and "at least 4" in out
