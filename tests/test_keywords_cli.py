"""`omnirank keywords`: CLI behaviour, Search Console API wiring (mocked) and export safety."""
from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import pytest
from omnirank.cli import main
from omnirank.connect.gsc import GscRow, QueryResult
from omnirank.keywords import report, runner, source

FIX = Path(__file__).parent / "fixtures" / "keywords"
QP = str(FIX / "gsc_queries_pages.csv")


def run(capsys, *argv):
    code = main(["keywords", *argv])
    out = capsys.readouterr()
    return code, out.out, out.err


# --- CLI ----------------------------------------------------------------------------------------

def test_requires_exactly_one_source(capsys):
    code, _, err = run(capsys)
    assert code == 2 and "--gsc-csv" in err and "--property" in err
    code, _, err = run(capsys, "--gsc-csv", QP, "--property", "https://example.com/")
    assert code == 2 and "not both" in err


def test_default_runs_every_mode_and_prints_notice(capsys):
    code, out, err = run(capsys, "--gsc-csv", QP)
    assert code == 0, err
    for head in ("Striking distance", "Cannibalization", "Query clusters", "Questions"):
        assert head in out
    assert "No search volume or keyword difficulty is shown unless you supply it" in out
    assert "[experimental]" in out
    assert "decay skipped" in out          # one undated export: skipped, not failed


def test_single_mode_json(capsys):
    code, out, _ = run(capsys, "--gsc-csv", QP, "--striking", "--format", "json")
    assert code == 0
    data = json.loads(out)
    assert data["modes"] == ["striking"] and "clusters" not in data
    assert data["striking"][0]["query"] == "best running shoes"
    assert data["notice"].startswith("No search volume")


def test_explicit_decay_without_second_window_is_a_refusal(capsys):
    code, _, err = run(capsys, "--gsc-csv", QP, "--decay")
    assert code == 2 and "decay" in err and "--gsc-prev-csv" in err


def test_decay_with_two_exports(capsys):
    code, out, err = run(capsys, "--gsc-csv", str(FIX / "pages_cur.csv"), "--gsc-prev-csv",
                         str(FIX / "pages_prev.csv"), "--decay", "--format", "json")
    assert code == 0, err
    d = json.loads(out)["decay"]
    assert [x["page"] for x in d["decayed"]] == ["https://example.com/a"]


def test_prev_csv_needs_decay_inputs_and_query_modes_need_query_column(capsys):
    code, _, err = run(capsys, "--gsc-csv", str(FIX / "pages_cur.csv"), "--striking")
    assert code == 2 and "Query" in err


def test_volumes_are_attached_and_summarised(capsys):
    code, out, _ = run(capsys, "--gsc-csv", QP, "--striking", "--volumes",
                       str(FIX / "volumes.csv"), "--format", "json")
    data = json.loads(out)
    assert code == 0 and data["striking"][0]["volume"] == 1900
    assert data["volumes"] == {"rows": 4, "bad_rows": 1}


def test_no_volume_keys_without_volumes_flag(capsys):
    _, out, _ = run(capsys, "--gsc-csv", QP, "--striking", "--format", "json")
    assert "volume" not in json.loads(out)["striking"][0]
    assert "difficulty" not in json.loads(out)["striking"][0]


def test_bad_arguments(capsys):
    assert run(capsys, "--gsc-csv", QP, "--min-impressions", "0")[0] == 2
    assert run(capsys, "--gsc-csv", QP, "--limit", "0")[0] == 2
    assert run(capsys, "--gsc-csv", "/no/such.csv")[0] == 2
    assert run(capsys, "--gsc-csv", QP, "--volumes", "/no/such.csv")[0] == 2
    assert run(capsys, "--gsc-csv", QP, "--format", "csv")[0] == 2        # csv needs one mode


def test_csv_export_is_formula_injection_safe(tmp_path, capsys):
    p = tmp_path / "evil.csv"
    p.write_text("Query,Clicks,Impressions,Position\n"
                 "=HYPERLINK(\"http://x\"),1,100,10\n"
                 "+cmd how to,1,100,10\n"
                 "@sum what is,1,100,10\n"
                 "-2+3 how,1,100,10\n", encoding="utf-8")
    code, out, err = run(capsys, "--gsc-csv", str(p), "--striking", "--format", "csv")
    assert code == 0, err
    rows = list(csv.reader(io.StringIO(out)))
    assert rows[0][0] == "query"
    cells = [r[0] for r in rows[1:]]
    assert len(cells) == 4
    assert all(c.startswith("'") and c[1] in "=+-@" for c in cells)


def test_terminal_output_strips_control_characters(tmp_path, capsys):
    p = tmp_path / "ansi.csv"
    esc, rlo = chr(27), chr(0x202E)
    p.write_text(f"Query,Clicks,Impressions,Position\nhow {esc}[31mred{esc}[0m {rlo} rtl,1,100,10\n",
                 encoding="utf-8")
    code, out, _ = run(capsys, "--gsc-csv", str(p), "--striking")
    assert code == 0 and esc not in out and rlo not in out and "rtl" in out


def test_limit_caps_listed_rows(capsys):
    _, out, _ = run(capsys, "--gsc-csv", QP, "--striking", "--limit", "2", "--format", "json")
    assert len(json.loads(out)["striking"]) == 2


def test_utf16_semicolon_and_bom_exports(tmp_path, capsys):
    p = tmp_path / "de.csv"
    p.write_bytes("Suchanfrage;Klicks;Impressionen;Position\nwie geht das;3;100;9,5\n"
                  .encode("utf-16"))
    code, out, err = run(capsys, "--gsc-csv", str(p), "--striking", "--format", "json")
    assert code == 0, err
    assert json.loads(out)["striking"][0]["position"] == 9.5


# --- Search Console API wiring (mocked client) --------------------------------------------------

class FakeClient:
    def __init__(self):
        self.calls = []

    def query(self, site, start, end, dims, **kw):
        self.calls.append((site, start, end, tuple(dims)))
        cur = len(self.calls) == 1
        rows = [GscRow({"query": "how to x", "page": "https://e.com/a"},
                       30 if cur else 100, 1000, 0.03, 12.0),
                GscRow({"query": "y", "page": "https://e.com/b"}, 1.0, 5.0, 0.2, 3.0)]
        return QueryResult(rows=rows, skipped=1 if cur else 0, truncated=False, requests=1)


def test_fetch_table_converts_rows_without_inventing_fields():
    t = source.fetch_table(FakeClient(), "https://e.com/", "2026-11-01", "2026-11-28")
    assert t.columns["query"] and t.columns["page"] and t.bad_rows == 1
    r = t.rows[0]
    assert (r.query, r.page, r.clicks, r.impressions, r.position) == (
        "how to x", "https://e.com/a", 30, 1000, 12.0)


def test_windows_are_pinned_by_clock(monkeypatch):
    monkeypatch.setenv("OMNIRANK_AS_OF", "2026-11-29")
    assert source.windows(28, None) == (("2026-10-30", "2026-11-26"), ("2026-10-02", "2026-10-29"))
    assert source.windows(7, "2026-11-20") == (("2026-11-14", "2026-11-20"),
                                               ("2026-11-07", "2026-11-13"))
    with pytest.raises(source.SourceError):
        source.windows(3, None)
    with pytest.raises(source.SourceError):
        source.windows(28, "2026-12-30")        # in the future


def test_property_mode_uses_read_only_client_and_two_windows_for_decay(capsys, monkeypatch):
    monkeypatch.setenv("OMNIRANK_AS_OF", "2026-11-29")
    fake = FakeClient()
    monkeypatch.setattr(runner, "_make_client", lambda root: fake)
    code, out, err = run(capsys, "--property", "https://e.com/", "--decay", "--striking",
                         "--format", "json")
    assert code == 0, err
    assert len(fake.calls) == 2 and fake.calls[0][3] == ("query", "page")
    assert fake.calls[0][1:3] == ("2026-10-30", "2026-11-26")
    d = json.loads(out)
    assert d["decay"]["decayed"][0]["page"] == "https://e.com/a"
    assert d["striking"][0]["query"] == "how to x"


def test_property_mode_single_window_when_decay_not_requested(capsys, monkeypatch):
    monkeypatch.setenv("OMNIRANK_AS_OF", "2026-11-29")
    fake = FakeClient()
    monkeypatch.setattr(runner, "_make_client", lambda root: fake)
    code, _, err = run(capsys, "--property", "https://e.com/", "--cluster")
    assert code == 0, err
    assert len(fake.calls) == 1


def test_property_is_validated_and_errors_are_redacted(capsys, monkeypatch):
    assert run(capsys, "--property", "example.com")[0] == 2

    def boom(root):
        raise ValueError("token ya29.a0AfB_byC3kLmN0pQrStUvWxYz-1234567890_abcdefghijKLMNOPQRS")
    monkeypatch.setattr(runner, "_make_client", boom)
    code, _, err = run(capsys, "--property", "https://e.com/")
    assert code == 2 and "ya29." not in err


# --- report -------------------------------------------------------------------------------------

def test_safe_cell():
    assert report.safe_cell("=1+1") == "'=1+1"
    assert report.safe_cell("hello") == "hello"
    assert report.safe_cell("কেন") == "কেন"
    assert report.safe_cell(12) == "12" and report.safe_cell(None) == ""
    assert report.safe_cell("\rx") == "'\rx"


# --- review fixes -------------------------------------------------------------------------------

def test_property_requests_only_the_read_only_scope(capsys, monkeypatch):
    from omnirank.connect import google_auth
    from omnirank.connect.constants import SCOPE_GSC_READONLY
    seen = {}

    def fake_resolve(scopes, **kw):
        seen["scopes"] = list(scopes)
        raise google_auth.AuthError("stop here")
    monkeypatch.setattr(google_auth, "resolve_token_source", fake_resolve)
    code, _, _ = run(capsys, "--property", "https://e.com/", "--striking")
    assert code == 2 and seen["scopes"] == [SCOPE_GSC_READONLY]


def test_loader_errors_are_clean_messages(capsys):
    code, _, err = run(capsys, "--gsc-csv", "/no/such.csv")
    assert code == 2 and "cannot open" in err and "unexpected error" not in err


def test_max_queries_hard_ceiling(capsys):
    assert run(capsys, "--gsc-csv", QP, "--max-queries", "50001")[0] == 2
    assert run(capsys, "--gsc-csv", QP, "--max-queries", "50000", "--cluster")[0] == 0


def test_truncation_notes_name_the_real_cap(capsys, monkeypatch):
    class Trunc(FakeClient):
        def query(self, *a, **k):
            r = super().query(*a, **k)
            r.truncated = True
            return r
    monkeypatch.setenv("OMNIRANK_AS_OF", "2026-11-29")
    monkeypatch.setattr(runner, "_make_client", lambda root: Trunc())
    _, out, _ = run(capsys, "--property", "https://e.com/", "--striking", "--format", "json")
    notes = json.loads(out)["notes"]
    assert any("Search Analytics pull stopped at the 100,000-row cap" in n for n in notes)
    assert source.API_MAX_ROWS == 100_000


def test_default_modes_with_prev_csv_on_queries_only_export(tmp_path, capsys):
    p = tmp_path / "q.csv"
    p.write_text("Query,Clicks,Impressions,Position\nfoo bar,1,100,10\n", encoding="utf-8")
    code, out, err = run(capsys, "--gsc-csv", str(p), "--gsc-prev-csv", str(p))
    assert code == 0, err
    assert "decay skipped" in out
    assert run(capsys, "--gsc-csv", str(p), "--gsc-prev-csv", str(p), "--decay")[0] == 2


def test_decay_window_flag(tmp_path, capsys):
    from datetime import date, timedelta
    p = tmp_path / "d.csv"
    rows = ["Page,Clicks,Date"]
    for i in range(14):
        d = (date(2026, 11, 1) + timedelta(days=i)).isoformat()
        rows.append(f"https://e.com/a,{50 if i < 7 else 10},{d}")
    p.write_text("\n".join(rows) + "\n", encoding="utf-8")
    code, out, err = run(capsys, "--gsc-csv", str(p), "--decay", "--decay-window", "7",
                         "--format", "json")
    assert code == 0, err
    assert json.loads(out)["decay"]["decayed"][0]["drop_pct"] == 80.0
    assert run(capsys, "--gsc-csv", str(p), "--decay")[0] == 2          # default needs 180 days
