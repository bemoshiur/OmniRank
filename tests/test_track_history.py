"""`omnirank track` search side: Search Console snapshots in .omnirank/history/ and deltas
computed only from stored numbers (respx, fake token, OMNIRANK_AS_OF pinned)."""
import json

import httpx
import pytest
import respx
from omnirank.connect import secrets
from omnirank.connect.constants import WEBMASTERS_BASE
from omnirank.connect.gsc import GscClient
from omnirank.connect.http import ApiClient
from omnirank.track import history, storage

SITE = "https://example.com/"
QURL = f"{WEBMASTERS_BASE}/sites/https%3A%2F%2Fexample.com%2F/searchAnalytics/query"


@pytest.fixture(autouse=True)
def rx(monkeypatch):
    monkeypatch.setenv("OMNIRANK_AS_OF", "2026-11-29")
    secrets.forget_secrets()
    with respx.mock(assert_all_called=False) as router:
        yield router
    secrets.forget_secrets()


def client():
    return GscClient(ApiClient(lambda: "ya29.fake-token-for-tests-only-0123456789",
                               sleep=lambda s: None, rng=lambda: 1.0))


def gsc_responder(totals, queries, pages):
    def handler(request):
        body = json.loads(request.content)
        dims = body["dimensions"]
        if dims == []:
            rows = [totals] if totals else []
        elif dims == ["query"]:
            rows = queries
        else:
            rows = pages
        rows = rows[body["startRow"]:body["startRow"] + body["rowLimit"]]
        return httpx.Response(200, json={"rows": rows} if rows else {})
    return handler


def row(key, clicks, imp, ctr, pos):
    r = {"clicks": clicks, "impressions": imp, "ctr": ctr, "position": pos}
    if key is not None:
        r["keys"] = [key]
    return r


# --- arguments --------------------------------------------------------------------------------

@pytest.mark.parametrize("text,days", [("7d", 7), ("28d", 28), ("1d", 1), ("480d", 480)])
def test_parse_since(text, days):
    assert history.parse_since(text) == days


@pytest.mark.parametrize("text", ["7", "0d", "481d", "7d\n", "-7d", "7w", "", "07d", "1e2d"])
def test_parse_since_rejects(text):
    with pytest.raises(history.HistoryError):
        history.parse_since(text)


def test_window_defaults_to_the_data_lag_before_as_of():
    start, end = history.window(7)
    assert end == "2026-11-26"           # 2026-11-29 minus the 3-day lag
    assert start == "2026-11-20"         # 7 days inclusive


def test_window_with_explicit_end():
    assert history.window(1, "2026-11-01") == ("2026-11-01", "2026-11-01")
    with pytest.raises(history.HistoryError):
        history.window(7, "2026-12-01")              # in the future
    with pytest.raises(history.HistoryError):
        history.window(7, "2026-11-1")


# --- pull + store -----------------------------------------------------------------------------

def test_pull_builds_a_compact_schema_versioned_snapshot(rx, tmp_path):
    rx.post(QURL).mock(side_effect=gsc_responder(
        row(None, 100, 4000, 0.025, 12.5),
        [row("acme", 60, 900, 0.0667, 3.1), row("অ্যাকমি", 10, 50, 0.2, 2.0)],
        [row("https://example.com/", 80, 3000, 0.0267, 9.0)]))
    snap = history.pull(client(), SITE, "2026-11-20", "2026-11-26")
    assert snap["schema"] == history.SCHEMA and snap["version"] == 1
    assert snap["site"] == SITE and snap["days"] == 7
    assert snap["createdOn"] == "2026-11-29"
    assert snap["totals"] == {"clicks": 100, "impressions": 4000, "ctr": 0.025, "position": 12.5}
    assert [q["key"] for q in snap["queries"]] == ["acme", "অ্যাকমি"]
    assert snap["pages"][0]["key"] == "https://example.com/"
    path = history.save(tmp_path, snap)
    assert path.parent == tmp_path / ".omnirank" / "history"
    assert storage.read_json(path) == snap


def test_no_data_gives_null_totals_not_zero(rx):
    rx.post(QURL).mock(side_effect=gsc_responder(None, [], []))
    snap = history.pull(client(), SITE, "2026-11-20", "2026-11-26")
    assert snap["totals"] is None and snap["queries"] == []


def test_snapshot_file_name_is_safe_for_any_property():
    name = history.snapshot_name("sc-domain:বাংলা.example", "2026-11-26", 7)
    assert name.startswith("gsc-") and name.endswith("-2026-11-26-7d.json")
    assert "/" not in name and ":" not in name


# --- previous + deltas ------------------------------------------------------------------------

def snap(end, totals, queries=(), days=7, site=SITE):
    return {"schema": history.SCHEMA, "version": 1, "site": site, "start": "x", "end": end,
            "days": days, "searchType": "web", "createdOn": end,
            "totals": totals, "queries": [{"key": k, "clicks": c, "impressions": i, "ctr": t,
                                           "position": p} for k, c, i, t, p in queries],
            "pages": [], "truncated": {"queries": False, "pages": False}, "skippedRows": 0}


T1 = {"clicks": 100, "impressions": 4000, "ctr": 0.025, "position": 12.5}
T2 = {"clicks": 112, "impressions": 3900, "ctr": 0.0287, "position": 11.9}


def test_previous_picks_latest_earlier_snapshot_for_same_site_and_length(tmp_path):
    history.save(tmp_path, snap("2026-11-12", T1))
    history.save(tmp_path, snap("2026-11-19", T1))
    history.save(tmp_path, snap("2026-11-19", T1, days=28))
    history.save(tmp_path, snap("2026-11-19", T1, site="https://other.example/"))
    cur = snap("2026-11-26", T2)
    prev, _notes = history.previous(tmp_path, cur)
    assert prev["end"] == "2026-11-19" and prev["days"] == 7 and prev["site"] == SITE


def test_previous_ignores_same_or_later_end_and_corrupt_files(tmp_path):
    history.save(tmp_path, snap("2026-11-26", T1))
    d = tmp_path / ".omnirank" / "history"
    (d / history.snapshot_name(SITE, "2026-11-19", 7)).write_text("{broken")
    prev, notes = history.previous(tmp_path, snap("2026-11-26", T2))
    assert prev is None
    assert any("not readable" in n for n in notes)


def test_missing_previous_is_reported_not_invented(tmp_path):
    text = history.format_report(snap("2026-11-26", T2), None, None)
    assert "No previous snapshot" in text
    assert "+" not in text.split("No previous")[1].split("\n")[0]


def test_deltas_are_exact_differences_of_stored_numbers():
    prev = snap("2026-11-19", T1, [("acme", 50, 800, 0.0625, 3.5), ("gone", 5, 100, 0.05, 9.0)])
    cur = snap("2026-11-26", T2, [("acme", 62, 820, 0.0756, 3.0), ("new", 4, 30, 0.13, 7.0)])
    d = history.compare(prev, cur)
    assert d["totals"]["clicks"] == 12
    assert d["totals"]["impressions"] == -100
    assert d["totals"]["ctr_pp"] == pytest.approx((0.0287 - 0.025) * 100)
    assert d["totals"]["position"] == pytest.approx(11.9 - 12.5)
    assert d["queries"]["movers"][0]["key"] == "acme"
    assert d["queries"]["movers"][0]["clicks_delta"] == 12
    assert d["queries"]["new"] == ["new"] and d["queries"]["dropped"] == ["gone"]
    text = history.format_report(cur, prev, d)
    assert "clicks 112 (+12 vs previous run)" in text
    assert "impressions 3900 (-100 vs previous run)" in text
    assert "lower is better" in text and "average" in text


def test_compare_with_missing_totals_says_not_comparable():
    d = history.compare(snap("2026-11-19", None), snap("2026-11-26", T2))
    assert d["totals"] is None


def test_overlapping_windows_are_noted():
    prev = snap("2026-11-24", T1)
    cur = snap("2026-11-26", T2)
    cur["start"] = "2026-11-20"
    d = history.compare(prev, cur)
    assert d["overlap_days"] == 5
    assert "overlap" in history.format_report(cur, prev, d)


def test_movers_are_bounded_and_deterministic():
    qs_prev = [(f"q{i}", i, 10, 0.1, 5.0) for i in range(50)]
    qs_cur = [(f"q{i}", i + (i % 7) - 3, 10, 0.1, 5.0) for i in range(50)]
    d1 = history.compare(snap("2026-11-19", T1, qs_prev), snap("2026-11-26", T2, qs_cur), top=5)
    d2 = history.compare(snap("2026-11-19", T1, qs_prev), snap("2026-11-26", T2, qs_cur), top=5)
    assert d1 == d2 and len(d1["queries"]["movers"]) == 5


def test_untrusted_query_text_is_printed_without_control_characters():
    prev = snap("2026-11-19", T1, [("evil\x1b[2Jq", 1, 10, 0.1, 5.0)])
    cur = snap("2026-11-26", T2, [("evil\x1b[2Jq", 9, 10, 0.1, 5.0)])
    text = history.format_report(cur, prev, history.compare(prev, cur))
    assert "\x1b" not in text
