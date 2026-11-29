"""Backlink import (spec B9): GSC / Bing / Ahrefs Webmaster Tools exports and a generic CSV.

Every expected number below was computed by hand from the fixture files in
tests/fixtures/packs/backlinks, not by running the code under test. Column names for the
real exports are UNVERIFIED (no live export was available); unknown headers are a refusal.
"""
from __future__ import annotations

import csv
import io
import json
import time
from pathlib import Path

import pytest
from omnirank.cli import main
from omnirank.packs import backlinks as bl
from omnirank.packs.model import PackError

FIX = Path(__file__).parent / "fixtures" / "packs" / "backlinks"


def summary(name, fmt="auto", **kw):
    return bl.summarise(bl.import_links(FIX / name, fmt), **kw)


# --- the Ahrefs-style fixture, hand computed ---------------------------------------------------
# 10 lines: 9 well-formed rows (one exact duplicate), 1 short row.
#   alpha.com (blog.alpha.com x2 pages + www.alpha.com page): 3 links, 3 pages
#   delta.org 2, beta.co.uk 1 (duplicate removed), gamma.edu 1, epsilon.com.bd 1  => 8 links


def test_ahrefs_counts_by_hand():
    s = summary("ahrefs-wmt.csv")
    assert s["format"] == "ahrefs-wmt"
    assert (s["rows"], s["links"], s["duplicatesRemoved"], s["badRows"]) == (9, 8, 1, 1)
    rd = s["referringDomains"]
    assert rd["count"] == 5
    assert [(d["domain"], d["links"], d["pages"]) for d in rd["top"]] == [
        ("alpha.com", 3, 3), ("delta.org", 2, 2), ("beta.co.uk", 1, 1),
        ("epsilon.com.bd", 1, 1), ("gamma.edu", 1, 1)]


def test_ahrefs_top_linked_pages():
    s = summary("ahrefs-wmt.csv")
    assert [(p["page"], p["links"]) for p in s["topLinkedPages"]] == [
        ("https://example.org/", 4), ("https://example.org/guide", 3),
        ("https://example.org/pricing", 1)]


def test_ahrefs_anchor_distribution():
    a = summary("ahrefs-wmt.csv")["anchors"]
    assert a["total"] == 8
    assert a["classes"] == {"brand": 2, "naked-url": 2, "generic": 1, "empty": 1, "other": 2}
    assert a["brandToken"] == "example"
    top = {x["anchor"]: x["links"] for x in a["top"]}
    assert top["example org"] == 2 and top["cheap casino bonus"] == 1
    assert abs(sum(x["share"] for x in a["top"]) - 1.0) < 1e-9


def test_ahrefs_rel_attributes():
    assert summary("ahrefs-wmt.csv")["rel"] == {"nofollow": 1, "ugc": 1, "sponsored": 0,
                                                "followed": 6, "unknown": 0}


def test_risky_anchors_are_experimental_heuristics_only():
    risky = summary("ahrefs-wmt.csv")["riskyAnchors"]
    assert [r["anchor"] for r in risky] == ["cheap casino bonus"]
    assert risky[0]["evidence"] == "[experimental]"
    assert "casino" in risky[0]["reason"]


def test_no_fabricated_metrics():
    s = json.dumps(summary("ahrefs-wmt.csv"))
    for forbidden in ("authority", "trustScore", "toxic", "spamScore", "disavow"):
        assert forbidden not in s
    assert summary("ahrefs-wmt.csv")["writes"] is False


# --- other formats ------------------------------------------------------------------------------


def test_gsc_linking_sites_only_fills_domains():
    s = summary("gsc-linking-sites.csv")
    assert s["format"] == "gsc"
    assert s["sections"] == {"referringDomains": True, "topLinkedPages": False, "anchors": False}
    assert s["referringDomains"]["count"] == 3
    assert [(d["domain"], d["links"]) for d in s["referringDomains"]["top"]] == [
        ("alpha.com", 5), ("beta.co.uk", 2), ("gamma.edu", 1)]
    assert s["topLinkedPages"] is None and s["anchors"] is None and s["rel"] is None
    assert any("not in this export" in n for n in s["notes"])


def test_gsc_linked_pages_and_anchors():
    p = summary("gsc-linked-pages.csv")
    assert [(x["page"], x["links"]) for x in p["topLinkedPages"]] == [
        ("https://example.org/", 6), ("https://example.org/guide", 2)]
    a = summary("gsc-anchors.csv")["anchors"]
    # an anchors-only table has no target URL, so no brand can be derived: "example org" is
    # "other" unless the caller says what the brand is
    assert a["total"] == 9 and a["classes"] == {"generic": 3, "other": 6}
    assert a["brandToken"] is None
    b = summary("gsc-anchors.csv", brand="Example")["anchors"]
    assert b["classes"] == {"brand": 4, "generic": 3, "other": 2}


def test_bing_export():
    s = summary("bing.csv")
    assert s["format"] == "bing" and s["links"] == 3
    assert [(d["domain"], d["links"]) for d in s["referringDomains"]["top"]] == [
        ("zeta.com", 2), ("eta.gov.bd", 1)]
    assert s["anchors"]["classes"] == {"brand": 1, "generic": 1, "empty": 1}
    assert [(p["page"], p["links"]) for p in s["topLinkedPages"]] == [
        ("https://example.org/", 2), ("https://example.org/blog", 1)]


def test_generic_csv_semicolon_and_rel():
    s = summary("generic.csv")
    assert s["format"] == "csv" and s["links"] == 2
    assert s["rel"] == {"nofollow": 1, "ugc": 0, "sponsored": 0, "followed": 1, "unknown": 0}


def test_forced_format_that_does_not_match_is_refused():
    with pytest.raises(PackError) as e:
        bl.import_links(FIX / "bing.csv", "ahrefs-wmt")
    assert "Referring page URL" in str(e.value) and "Source URL" in str(e.value)


def test_unknown_headers_are_refused_not_guessed(tmp_path):
    p = tmp_path / "x.csv"
    p.write_text("foo,bar\n1,2\n")
    with pytest.raises(PackError) as e:
        bl.import_links(p)
    assert "foo" in str(e.value)


def test_unknown_format_name_refused():
    with pytest.raises(PackError):
        bl.import_links(FIX / "bing.csv", "semrush")


# --- hostile input ------------------------------------------------------------------------------


def test_missing_empty_binary_and_oversize_field(tmp_path):
    with pytest.raises(PackError):
        bl.import_links(tmp_path / "nope.csv")
    empty = tmp_path / "e.csv"
    empty.write_bytes(b"")
    with pytest.raises(PackError):
        bl.import_links(empty)
    junk = tmp_path / "j.csv"
    junk.write_bytes(b"\xff\xfe\x00\x00\x80\x81\x82" * 50 + b"\xc3\x28")
    with pytest.raises(PackError):
        bl.import_links(junk)
    huge = tmp_path / "h.csv"
    huge.write_text("source,target,anchor\nhttps://a.com/x,https://b.org/," + "A" * 300_000 + "\n")
    with pytest.raises(PackError):
        bl.import_links(huge)


def test_header_only_file_gives_zero_links(tmp_path):
    p = tmp_path / "h.csv"
    p.write_text("source,target,anchor\n")
    s = bl.summarise(bl.import_links(p))
    assert s["links"] == 0 and s["referringDomains"]["count"] == 0


def test_utf16_tab_separated_ahrefs_style(tmp_path):
    p = tmp_path / "u16.csv"
    text = ("Referring page URL\tTarget URL\tAnchor\n"
            "https://উদাহরণ.বাংলা/a\thttps://example.org/\tউদাহরণ\n")
    p.write_bytes(text.encode("utf-16"))
    s = bl.summarise(bl.import_links(p))
    assert s["format"] == "ahrefs-wmt" and s["links"] == 1
    assert s["referringDomains"]["top"][0]["domain"] == "উদাহরণ.বাংলা"


def test_quoted_multiline_anchor_and_bad_hosts(tmp_path):
    p = tmp_path / "q.csv"
    p.write_text('source,target,anchor\n'
                 '"https://ok.com/a","https://b.org/","line one\nline two"\n'
                 '"not a host!!","https://b.org/","x"\n'
                 '"","https://b.org/","y"\n', encoding="utf-8")
    res = bl.import_links(p)
    s = bl.summarise(res)
    assert s["links"] == 1 and s["badRows"] == 2
    assert "\n" not in s["anchors"]["top"][0]["anchor"]


def test_control_and_bidi_characters_are_stripped(tmp_path):
    p = tmp_path / "c.csv"
    p.write_text("source,target,anchor\nhttps://ok.com/a,https://b.org/,"
                 "\"click\u202e\x1b[31m here\u200b\x07\"\n", encoding="utf-8")
    anchor = bl.summarise(bl.import_links(p))["anchors"]["top"][0]["anchor"]
    assert all(ord(ch) >= 32 and ch not in "\u202e\u200b\x7f" for ch in anchor)
    assert "click" in anchor


def test_row_cap_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(bl, "MAX_ROWS", 5)
    p = tmp_path / "many.csv"
    p.write_text("source,target\n" + "".join(f"https://d{i}.com/x,https://b.org/\n"
                                              for i in range(20)))
    res = bl.import_links(p)
    assert res.truncated and bl.summarise(res)["links"] == 5
    assert any("first 5" in n for n in bl.summarise(res)["notes"])


def test_two_hundred_thousand_rows_are_fast(tmp_path):
    p = tmp_path / "big.csv"
    with p.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["Referring page URL", "Target URL", "Anchor"])
        for i in range(200_000):
            w.writerow([f"https://d{i % 5000}.com/p{i}", f"https://example.org/{i % 50}",
                        f"anchor {i % 300}"])
    t = time.perf_counter()
    s = bl.summarise(bl.import_links(p))
    assert time.perf_counter() - t < 90   # generous: a loaded CI box; ~5s when idle
    assert s["links"] == 200_000 and s["referringDomains"]["count"] == 5000


# --- domains ------------------------------------------------------------------------------------


@pytest.mark.parametrize("host,expected", [
    ("www.example.com", "example.com"), ("blog.alpha.com", "alpha.com"),
    ("a.b.beta.co.uk", "beta.co.uk"), ("EPSILON.COM.BD", "epsilon.com.bd"),
    ("eta.gov.bd", "eta.gov.bd"), ("localhost", "localhost"), ("10.0.0.1", "10.0.0.1"),
    ("sub.example.io", "example.io"), ("x.উদাহরণ.বাংলা", "উদাহরণ.বাংলা"),
])
def test_registrable_domain_approximation(host, expected):
    assert bl.registrable_domain(host) == expected


# --- risky anchor heuristics --------------------------------------------------------------------


def test_exact_match_concentration_flagged(tmp_path):
    p = tmp_path / "conc.csv"
    rows = ["source,target,anchor"]
    rows += [f"https://d{i}.com/p,https://shop.example/,best running shoes" for i in range(12)]
    rows += [f"https://e{i}.com/p,https://shop.example/,Shop Example" for i in range(6)]
    rows += [f"https://f{i}.com/p,https://shop.example/,a different phrase {i}" for i in range(2)]
    p.write_text("\n".join(rows) + "\n")
    risky = {r["anchor"]: r for r in bl.summarise(bl.import_links(p))["riskyAnchors"]}
    assert "best running shoes" in risky
    assert "60%" in risky["best running shoes"]["reason"]
    assert risky["best running shoes"]["evidence"] == "[experimental]"
    assert "shop example" not in risky          # brand anchors are not flagged


def test_low_share_repeated_anchor_not_flagged(tmp_path):
    p = tmp_path / "low.csv"
    rows = ["source,target,anchor"]
    rows += [f"https://d{i}.com/p,https://shop.example/,popular phrase" for i in range(6)]
    rows += [f"https://e{i}.com/p,https://shop.example/,unique anchor {i}" for i in range(34)]
    p.write_text("\n".join(rows) + "\n")
    assert bl.summarise(bl.import_links(p))["riskyAnchors"] == []


def test_sitewide_repeat_flagged(tmp_path):
    p = tmp_path / "site.csv"
    rows = ["source,target,anchor"]
    rows += [f"https://spam.com/p{i},https://b.org/,great deals" for i in range(11)]
    rows += ["https://fine.com/a,https://b.org/,B.org"]
    p.write_text("\n".join(rows) + "\n")
    risky = bl.summarise(bl.import_links(p))["riskyAnchors"]
    assert any("spam.com" in r["reason"] for r in risky)


def test_thresholds_are_documented_constants():
    assert bl.EXACT_MATCH_MIN_LINKS == 5 and bl.EXACT_MATCH_SHARE == 0.30
    assert bl.SITEWIDE_MIN_LINKS == 10 and bl.EXACT_MATCH_MIN_ANCHORED == 10


# --- CSV output is formula-injection safe ---------------------------------------------------------


def test_outreach_csv_neutralises_formulas():
    res = bl.import_links(FIX / "gsc-anchors.csv")
    out = bl.anchors_csv(bl.summarise(res))
    rows = list(csv.reader(io.StringIO(out)))
    cells = [c for r in rows for c in r]
    assert not any(c[:1] in ("=", "+", "-", "@") for c in cells if c)
    assert any(c.startswith("'=hyperlink") for c in cells)


# --- CLI ----------------------------------------------------------------------------------------


def test_cli_json(capsys):
    assert main(["backlinks", "import", str(FIX / "ahrefs-wmt.csv"), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["links"] == 8 and data["referringDomains"]["count"] == 5


def test_cli_text_labels_heuristics(capsys):
    assert main(["backlinks", "import", str(FIX / "ahrefs-wmt.csv"), "--format", "ahrefs-wmt"]) == 0
    out = capsys.readouterr().out
    assert "alpha.com" in out and "[experimental]" in out
    assert "no own link index" in out.lower() and "Ahrefs" in out
    assert "\x1b" not in out


def test_cli_errors_exit_two(capsys, tmp_path):
    assert main(["backlinks", "import", str(tmp_path / "missing.csv")]) == 2
    assert "omnirank:" in capsys.readouterr().err
    assert main(["backlinks", "import", str(FIX / "bing.csv"), "--format", "gsc"]) == 2


def test_cli_writes_nothing(tmp_path, capsys):
    work = tmp_path / "w"
    work.mkdir()
    (work / "a.csv").write_text((FIX / "bing.csv").read_text())
    before = sorted(p.name for p in work.iterdir())
    assert main(["backlinks", "import", str(work / "a.csv")]) == 0
    assert sorted(p.name for p in work.iterdir()) == before
