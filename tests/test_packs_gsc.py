"""Search Console CSV input for the blog pack: cannibalization and content decay.

Offline only. The tests state exactly which columns are required and prove the reader is
defensive (BOM, UTF-16, localized headers/numbers, quoted commas, huge or hostile files).
"""
from __future__ import annotations

import time
from datetime import date, timedelta
from pathlib import Path

import pytest
from omnirank.packs.blog import run_blog
from omnirank.packs.gsc import GscError, cannibalization, decay, load_export
from omnirank.packs.model import PackError

FIX = Path(__file__).parent / "fixtures" / "packs" / "blog"
TODAY = date(2026, 11, 29)


def write(tmp_path, name, text, encoding="utf-8"):
    p = tmp_path / name
    p.write_bytes(text.encode(encoding))
    return p


def test_gsc_error_is_a_pack_error():
    assert issubclass(GscError, PackError)


# --- the reader ----------------------------------------------------------------------------


def test_reads_bom_quoted_commas_and_normalises_pages(tmp_path):
    p = write(tmp_path, "a.csv", "﻿Query,Page,Clicks,Impressions,CTR,Position\n"
                                  "\"a, b\",https://e.com/x/,3,10,30%,2.5\n"
                                  "\"a, b\",https://e.com/x/#frag,2,10,20%,3.5\n")
    t = load_export(p)
    assert t.columns == {"query": "Query", "page": "Page", "clicks": "Clicks",
                         "impressions": "Impressions", "position": "Position"}
    assert len(t.rows) == 2
    assert t.rows[0].query == "a, b"
    assert t.rows[1].page == "https://e.com/x"           # fragment and trailing slash normalised
    assert t.bad_rows == 0


def test_localized_german_export_with_semicolons_and_decimal_commas():
    t = load_export(FIX / "gsc" / "localized-de.csv")
    assert t.delimiter == ";"
    first = t.rows[0]
    assert (first.clicks, first.impressions, first.position) == (1234, 25000, pytest.approx(3.4))


def test_utf16_excel_export_is_read(tmp_path):
    p = tmp_path / "u16.csv"
    p.write_bytes("Query\tPage\tClicks\tImpressions\nrust\thttps://e.com/a\t5\t50\n".encode("utf-16"))
    t = load_export(p)
    assert t.delimiter == "\t" and t.rows[0].clicks == 5


def test_bengali_queries_survive(tmp_path):
    p = write(tmp_path, "bn.csv", "Query,Page,Clicks,Impressions\nরাস্ট শেখা,https://e.com/bn,4,40\n")
    assert load_export(p).rows[0].query == "রাস্ট শেখা"


def test_missing_required_columns_refuse_with_the_headers_found():
    with pytest.raises(GscError) as exc:
        load_export(FIX / "gsc" / "missing-columns.csv")
    msg = str(exc.value)
    assert "Clicks" in msg and "Query" in msg and "Page" in msg
    assert "Foo" in msg and "Bar" in msg                      # what the file actually had


def test_clicks_without_query_or_page_is_refused(tmp_path):
    p = write(tmp_path, "x.csv", "Clicks,Impressions\n1,2\n")
    with pytest.raises(GscError):
        load_export(p)


def test_bad_rows_are_counted_and_skipped_not_fatal(tmp_path):
    p = write(tmp_path, "b.csv", "Query,Page,Clicks,Impressions\n"
                                  "ok,https://e.com/a,1,2\n"
                                  "neg,https://e.com/a,-5,2\n"
                                  "nan,https://e.com/a,abc,2\n"
                                  "short,https://e.com/a\n"
                                  "\n")
    t = load_export(p)
    assert [r.query for r in t.rows] == ["ok"]
    assert t.bad_rows == 3


def test_binary_garbage_and_huge_fields_are_gsc_errors_not_crashes(tmp_path):
    with pytest.raises(GscError):
        load_export(write(tmp_path, "g.csv", "Query,Page,Clicks\n" + "x" * 300_000 + ",y,1\n"))
    bad = tmp_path / "bin.csv"
    bad.write_bytes(b"Query,Page,Clicks\n\xff\xfe\x00\x81,y,1\n")
    with pytest.raises(GscError):
        load_export(bad)
    with pytest.raises(GscError):
        load_export(tmp_path / "does-not-exist.csv")


def test_row_cap_truncates_and_says_so(tmp_path, monkeypatch):
    from omnirank.packs import gsc
    monkeypatch.setattr(gsc, "MAX_ROWS", 50)
    rows = "".join(f"q{i},https://e.com/{i},1,10\n" for i in range(200))
    t = load_export(write(tmp_path, "h.csv", "Query,Page,Clicks,Impressions\n" + rows))
    assert t.truncated is True and len(t.rows) == 50


def test_large_file_is_read_in_linear_time(tmp_path):
    rows = "".join(f"q{i % 5000},https://e.com/p{i % 800},1,10,1%,3.0\n" for i in range(200_000))
    p = write(tmp_path, "big.csv", "Query,Page,Clicks,Impressions,CTR,Position\n" + rows)
    start = time.perf_counter()
    t = load_export(p)
    cannibalization(t)
    assert time.perf_counter() - start < 10
    assert len(t.rows) == 200_000


# --- cannibalization -----------------------------------------------------------------------------


def test_cannibalization_needs_the_same_query_on_two_or_more_pages():
    t = load_export(FIX / "gsc" / "current.csv")
    found = cannibalization(t)
    queries = {c["query"] for c in found}
    assert queries == {"best rust web framework"}
    c = found[0]
    assert {p["page"] for p in c["pages"]} == {
        "https://example.com/blog/rust-web-frameworks-compared",
        "https://example.com/blog/choosing-a-rust-web-framework"}
    assert c["total_impressions"] == 1600
    assert sum(p["share_of_impressions"] for p in c["pages"]) == pytest.approx(1.0)


def test_noise_floor_excludes_pages_with_a_handful_of_impressions():
    t = load_export(FIX / "gsc" / "current.csv")
    assert "rust ownership" not in {c["query"] for c in cannibalization(t)}   # 2000 vs 6
    assert "rust ownership" in {c["query"] for c in cannibalization(t, min_impressions=1)}


def test_cannibalization_normalises_query_case_and_whitespace(tmp_path):
    p = write(tmp_path, "c.csv", "Query,Page,Clicks,Impressions\n"
                                  "Rust  Web,https://e.com/a,1,50\nrust web,https://e.com/b,1,50\n")
    assert len(cannibalization(load_export(p))) == 1


def test_one_page_listed_twice_for_a_query_is_not_cannibalization(tmp_path):
    p = write(tmp_path, "d.csv", "Query,Page,Clicks,Impressions\n"
                                  "q,https://e.com/a,1,50\nq,https://e.com/a/,1,50\n")
    assert cannibalization(load_export(p)) == []


def test_cannibalization_without_a_query_column_is_not_possible(tmp_path):
    p = write(tmp_path, "e.csv", "Page,Clicks\nhttps://e.com/a,1\n")
    assert cannibalization(load_export(p)) is None


# --- decay -------------------------------------------------------------------------------------------


def test_decay_compares_two_exports_page_by_page():
    cur = load_export(FIX / "gsc" / "current.csv")
    prev = load_export(FIX / "gsc" / "previous.csv")
    res = decay(cur, prev)
    pages = {d["page"]: d for d in res["decayed"]}
    assert set(pages) == {"https://example.com/blog/getting-started-with-rust"}
    d = pages["https://example.com/blog/getting-started-with-rust"]
    assert (d["previous_clicks"], d["current_clicks"]) == (300, 120)
    assert d["drop_pct"] == pytest.approx(60.0)
    assert res["mode"] == "two-exports"


def test_pages_missing_from_the_current_export_are_not_called_decayed():
    cur = load_export(FIX / "gsc" / "current.csv")
    prev = load_export(FIX / "gsc" / "previous.csv")
    res = decay(cur, prev)
    assert [a["page"] for a in res["absent_from_current"]] == [
        "https://example.com/blog/rust-vs-go"]
    assert "rust-vs-go" not in {d["page"].rsplit("/", 1)[-1] for d in res["decayed"]}


def test_small_drops_and_low_volume_pages_are_not_flagged(tmp_path):
    prev = write(tmp_path, "p.csv", "Page,Clicks\nhttps://e.com/small,10\nhttps://e.com/steady,100\n"
                                    "https://e.com/big,100\n")
    cur = write(tmp_path, "c.csv", "Page,Clicks\nhttps://e.com/small,1\nhttps://e.com/steady,85\n"
                                   "https://e.com/big,60\n")
    res = decay(load_export(cur), load_export(prev))
    assert [d["page"] for d in res["decayed"]] == ["https://e.com/big"]   # -40%; 15% and tiny ignored


def test_single_export_with_a_date_column_is_split_into_two_windows(tmp_path):
    latest = date(2026, 11, 1)
    rows = []
    for i in range(180):
        d = latest - timedelta(days=i)
        clicks = 1 if i < 90 else 3
        rows.append(f"{d.isoformat()},https://e.com/a,{clicks}")
    p = write(tmp_path, "d.csv", "Date,Page,Clicks\n" + "\n".join(rows) + "\n")
    res = decay(load_export(p), None, window_days=90)
    assert res["mode"] == "date-column"
    assert res["decayed"][0]["previous_clicks"] == 270 and res["decayed"][0]["current_clicks"] == 90


def test_date_column_that_does_not_cover_two_windows_is_refused(tmp_path):
    latest = date(2026, 11, 1)
    rows = "\n".join(f"{(latest - timedelta(days=i)).isoformat()},https://e.com/a,5" for i in range(100))
    p = write(tmp_path, "d.csv", "Date,Page,Clicks\n" + rows + "\n")
    with pytest.raises(GscError, match="180"):
        decay(load_export(p), None, window_days=90)


def test_non_iso_dates_are_refused(tmp_path):
    p = write(tmp_path, "d.csv", "Date,Page,Clicks\n03/11/2026,https://e.com/a,5\n")
    with pytest.raises(GscError, match="ISO"):
        decay(load_export(p), None)


def test_decay_needs_a_page_column(tmp_path):
    a = write(tmp_path, "a.csv", "Query,Clicks\nq,5\n")
    with pytest.raises(GscError, match="Page"):
        decay(load_export(a), load_export(a))


def test_single_export_without_dates_cannot_compute_decay(tmp_path):
    p = write(tmp_path, "e.csv", "Query,Page,Clicks\nq,https://e.com/a,5\n")
    assert decay(load_export(p), None) is None


# --- through the blog pack -----------------------------------------------------------------------------


def test_blog_pack_maps_gsc_pages_to_posts_and_emits_findings():
    rep = run_blog(FIX, gsc_csv=FIX / "gsc" / "current.csv",
                   gsc_prev_csv=FIX / "gsc" / "previous.csv", today=TODAY, use_git=False)
    cannib = [f for f in rep.findings if f.id == "blog.gsc.cannibalization"]
    assert len(cannib) == 1 and cannib[0].evidence == "[experimental]"
    assert "rust-web-frameworks-compared" in cannib[0].message
    assert "choosing-a-rust-web-framework" in cannib[0].message
    assert "not an error" in cannib[0].message                 # does not overclaim
    decayed = [f for f in rep.findings if f.id == "blog.gsc.decay"]
    assert len(decayed) == 1
    assert decayed[0].path == "content/posts/getting-started-with-rust.md"
    assert decayed[0].evidence == "[correlational]"
    assert "fake" in decayed[0].message or "only if" in decayed[0].message   # never "bump the date"
    assert rep.gsc["decay"]["mode"] == "two-exports"
    assert any("equal-length" in n for n in rep.notes)


def test_blog_pack_without_csv_notes_that_gsc_checks_were_not_run():
    rep = run_blog(FIX, today=TODAY, use_git=False)
    assert rep.gsc is None
    assert any("--gsc-csv" in n for n in rep.notes)
    assert not [f for f in rep.findings if f.id.startswith("blog.gsc.")]


def test_blog_pack_unusable_csv_is_a_pack_error():
    with pytest.raises(PackError):
        run_blog(FIX, gsc_csv=FIX / "gsc" / "missing-columns.csv", today=TODAY, use_git=False)


def test_a_thousand_row_export_is_flagged_as_possibly_truncated(tmp_path):
    rows = "".join(f"q{i},https://e.com/p{i},1,10\n" for i in range(1000))
    p = write(tmp_path, "t.csv", "Query,Page,Clicks,Impressions\n" + rows)
    rep = run_blog(tmp_path, gsc_csv=p, today=TODAY, use_git=False)
    assert any("1,000" in n for n in rep.notes)


# --- review round ---------------------------------------------------------------------------------


@pytest.mark.parametrize("before,now,flagged", [
    (90, 63, True),      # exactly -30%: inclusive
    (90, 64, False),
    (100, 70, True), (100, 71, False),
    (40, 30, False),     # -25%
    (20, 14, False),     # -30% but only 6 clicks: under the 10-click floor
    (30, 20, True),      # -33%, 10 clicks
])
def test_decay_threshold_boundary_is_inclusive_and_exact(tmp_path, before, now, flagged):
    prev = write(tmp_path, "p.csv", f"Page,Clicks\nhttps://e.com/a,{before}\n")
    cur = write(tmp_path, "c.csv", f"Page,Clicks\nhttps://e.com/a,{now}\n")
    res = decay(load_export(cur), load_export(prev))
    assert bool(res["decayed"]) is flagged


@pytest.mark.parametrize("text,expected", [
    ("1,234", 1234), ("1.234", 1234), ("1.234.567", 1234567), ("12.0", 12), ("12,00", 12),
    ("1,234.00", 1234), ("0", 0), ("1.000", 1000), ("7", 7),
])
def test_clicks_parse_thousands_and_zero_decimals(tmp_path, text, expected):
    p = write(tmp_path, "n.csv", f'Page,Clicks\nhttps://e.com/a,"{text}"\n')
    assert load_export(p).rows[0].clicks == expected


@pytest.mark.parametrize("text", ["3.5", "3,5", "12.25", "1.2345", "1,23", "abc", "-4", "1e3"])
def test_non_integer_click_values_are_rejected_with_an_explanation(tmp_path, text):
    p = write(tmp_path, "n.csv", f'Page,Clicks\nhttps://e.com/a,"{text}"\nhttps://e.com/b,5\n')
    t = load_export(p)
    assert [r.clicks for r in t.rows] == [5] and t.bad_rows == 1
    assert text in t.bad_sample


def test_bad_rows_are_surfaced_in_notes_with_an_example(tmp_path):
    p = write(tmp_path, "n.csv", 'Page,Clicks\nhttps://e.com/a,"3.5"\n')
    rep = run_blog(tmp_path, gsc_csv=p, today=TODAY, use_git=False)
    assert any("1 row(s) skipped" in n and "3.5" in n for n in rep.notes)


def test_date_column_decay_wording_does_not_claim_two_exports(tmp_path):
    latest = date(2026, 11, 1)
    rows = "\n".join(f"{(latest - timedelta(days=i)).isoformat()},https://e.com/a,{1 if i < 90 else 3}"
                     for i in range(180))
    p = write(tmp_path, "d.csv", "Date,Page,Clicks\n" + rows + "\n")
    rep = run_blog(tmp_path, gsc_csv=p, today=TODAY, use_git=False)
    f = next(x for x in rep.findings if x.id == "blog.gsc.decay")
    assert "two windows" in f.message and "two exports" not in f.message


def test_share_is_labelled_by_its_basis(tmp_path):
    p = write(tmp_path, "s.csv", "Query,Page,Clicks\nq,https://e.com/a,5\nq,https://e.com/b,5\n")
    c = cannibalization(load_export(p))[0]
    assert c["share_basis"] == "clicks"
    full = cannibalization(load_export(FIX / "gsc" / "current.csv"))[0]
    assert full["share_basis"] == "impressions"


def test_export_guidance_is_accurate_about_dimension_tables():
    with pytest.raises(GscError) as exc:
        load_export(FIX / "gsc" / "missing-columns.csv")
    msg = str(exc.value)
    assert "one dimension" in msg and "Looker Studio" in msg and "API" in msg
    assert "Performance with Query and Page dimensions" not in msg
