"""scripts/state-of-geo: the aggregator and the cost-comparison generator.

Fixtures are tiny and every expected number below is computed by hand in a comment, so a
wrong formula (mean vs median, percentile method, share denominator, which records count
as measured) fails. No real data is used and nothing touches the network.
"""
from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path

import pytest

from tests._site_support import SITE, load_script

agg = load_script("scripts/state-of-geo/aggregate.py", "geo_aggregate_under_test")
cost = load_script("scripts/state-of-geo/cost_comparison.py", "geo_cost_under_test")


# --- aggregate -------------------------------------------------------------------------------

def report(site, overall, seo, aeo, geo, perf, security, findings=(), version="0.4.0", urls=2):
    return {
        "generatedAt": "2026-11-29T00:00:00Z",
        "tool": {"name": "omnirank", "version": version},
        "site": site, "kind": "audit",
        "score": {"overall": overall, "seo": seo, "aeo": aeo, "geo": geo, "perf": perf,
                  "security": security},
        "stats": {"urlsChecked": urls, "passed": 0, "failed": 0, "warned": 0},
        "findings": [{"id": i, "severity": sev, "layer": i.split(".")[0], "url": u,
                      "gate": "g", "observed": "o", "expected": "e", "fix": "f"}
                     for i, sev, u in findings],
        "notEvaluated": [],
    }


def make_input(tmp_path: Path) -> Path:
    d = tmp_path / "in"
    d.mkdir()
    reports = {
        # site A: overall 70; h1 error once, faq warning on two urls
        "a.json": report("https://a.example", 70, 80, 60, 70, 100, 100, [
            ("seo.h1.missing", "error", "https://a.example/"),
            ("aeo.faq.too-few", "warning", "https://a.example/"),
            ("aeo.faq.too-few", "warning", "https://a.example/x")]),
        "b.json": report("https://b.example", 80, 70, 90, 80, 75, 100, [
            ("seo.h1.missing", "error", "https://b.example/")]),
        "c.json": report("https://c.example", 90, 100, 100, 80, 100, 80),
        "d.json": report("https://d.example", 100, 100, 100, 100, 100, 100),
        "e.json": report("https://e.example", 10, 10, 10, 10, 10, 10),     # no opt-in
        "g.json": report("https://a.example/other", 5, 5, 5, 5, 5, 5),     # duplicate host of A
    }
    for name, rep in reports.items():
        (d / name).write_text(json.dumps(rep), encoding="utf-8")
    (d / "f.json").write_text("{not json", encoding="utf-8")                # invalid
    manifest = {
        "schema": "omnirank.state-of-geo.manifest", "version": 1,
        "collected": "2026-12-01", "frame": "volunteers who opted in",
        "entries": [
            {"file": "a.json", "optIn": True, "category": "blog"},
            {"file": "b.json", "optIn": True, "category": "saas", "publishHost": True},
            {"file": "c.json", "optIn": True, "category": "blog"},
            {"file": "d.json", "optIn": True, "category": "docs"},
            {"file": "e.json", "optIn": False, "category": "blog"},
            {"file": "f.json", "optIn": True, "category": "blog"},
            {"file": "g.json", "optIn": True, "category": "blog"},
        ]}
    (d / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return d


def run_agg(tmp_path):
    src, out = make_input(tmp_path), tmp_path / "out"
    assert agg.main(["--in", str(src), "--out", str(out)]) == 0
    return src, out


def test_inclusion_and_exclusion_counts(tmp_path):
    _, out = run_agg(tmp_path)
    s = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert s["sites"]["included"] == 4
    assert s["sites"]["excluded"] == {"no-opt-in": 1, "invalid-report": 1, "duplicate-host": 1}
    assert s["sites"]["listed"] == 7


def test_hand_computed_score_statistics(tmp_path):
    _, out = run_agg(tmp_path)
    s = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    overall = s["scores"]["overall"]
    # values 70, 80, 90, 100: mean 85, median 85, min 70, max 100,
    # linear-interpolation quartiles: p25 = 70 + 0.75*10 = 77.5, p75 = 90 + 0.25*10 = 92.5
    assert overall == {"n": 4, "mean": 85.0, "median": 85.0, "min": 70.0, "max": 100.0,
                       "p25": 77.5, "p75": 92.5}
    seo = s["scores"]["seo"]
    # values 70, 80, 100, 100: mean 87.5, median (80+100)/2 = 90, p25 77.5, p75 100
    assert (seo["mean"], seo["median"], seo["p25"], seo["p75"]) == (87.5, 90.0, 77.5, 100.0)
    # security values 80, 100, 100, 100: mean 95.0
    assert s["scores"]["security"]["mean"] == 95.0
    # perf values 75, 100, 100, 100: mean 93.75 -> half-up to one decimal: 93.8
    assert s["scores"]["perf"]["mean"] == 93.8


def test_prevalence_counts_sites_not_findings(tmp_path):
    _, out = run_agg(tmp_path)
    s = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    prev = {p["id"]: p for p in s["findings"]}
    # seo.h1.missing is on A and B: 2 of 4 sites
    assert (prev["seo.h1.missing"]["sites"], prev["seo.h1.missing"]["share_percent"]) == (2, 50.0)
    # aeo.faq.too-few fires twice on A only: 1 site, 25.0 percent, 2 findings in total
    assert (prev["aeo.faq.too-few"]["sites"], prev["aeo.faq.too-few"]["share_percent"],
            prev["aeo.faq.too-few"]["findings"]) == (1, 25.0, 2)
    assert [p["id"] for p in s["findings"]] == ["seo.h1.missing", "aeo.faq.too-few"]


def test_dataset_csv_columns_and_privacy(tmp_path):
    _, out = run_agg(tmp_path)
    rows = list(csv.DictReader((out / "dataset.csv").open(encoding="utf-8", newline="")))
    assert [r["site_id"] for r in rows] == ["site-0001", "site-0002", "site-0003", "site-0004"]
    # only B granted publishHost
    assert [r["host"] for r in rows] == ["", "b.example", "", ""]
    a = rows[0]
    assert (a["overall"], a["errors"], a["warnings"], a["infos"]) == ("70", "1", "2", "0")
    assert (a["f.seo.h1.missing"], a["f.aeo.faq.too-few"]) == ("1", "2")
    assert rows[1]["f.aeo.faq.too-few"] == "0"
    text = (out / "dataset.csv").read_text(encoding="utf-8")
    for hidden in ("a.example", "c.example", "d.example", "e.example"):
        assert hidden not in text
    assert hidden not in (out / "dataset.json").read_text(encoding="utf-8")


def test_summary_is_labelled_pilot_with_bias_and_licence(tmp_path):
    _, out = run_agg(tmp_path)
    md = (out / "summary.md").read_text(encoding="utf-8")
    assert "pilot" in md.lower() and "500" in md
    assert "selection bias" in md.lower()
    assert "CC BY 4.0" in md
    assert "2026-12-01" in md
    assert not re.search(r"20\d\d-\d\d-\d\dT", md)  # no wall-clock timestamp


def test_output_is_byte_identical_across_runs(tmp_path):
    src = make_input(tmp_path)
    one, two = tmp_path / "o1", tmp_path / "o2"
    assert agg.main(["--in", str(src), "--out", str(one)]) == 0
    assert agg.main(["--in", str(src), "--out", str(two)]) == 0
    for name in ("dataset.csv", "dataset.json", "summary.json", "summary.md"):
        assert (one / name).read_bytes() == (two / name).read_bytes(), name


def test_mixed_tool_versions_are_flagged(tmp_path):
    src = make_input(tmp_path)
    (src / "d.json").write_text(json.dumps(report(
        "https://d.example", 100, 100, 100, 100, 100, 100, version="0.5.0")), encoding="utf-8")
    out = tmp_path / "out"
    assert agg.main(["--in", str(src), "--out", str(out)]) == 0
    s = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert s["tool_versions"] == ["0.4.0", "0.5.0"] and s["mixed_tool_versions"] is True
    assert "not comparable" in (out / "summary.md").read_text(encoding="utf-8")


def test_manifest_cannot_escape_the_input_directory(tmp_path, capsys):
    src = make_input(tmp_path)
    (tmp_path / "secret.json").write_text(json.dumps(report(
        "https://x.example", 1, 1, 1, 1, 1, 1)), encoding="utf-8")
    m = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
    m["entries"].append({"file": "../secret.json", "optIn": True, "category": "blog"})
    (src / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
    assert agg.main(["--in", str(src), "--out", str(tmp_path / "out")]) == 2
    assert "../secret.json" in capsys.readouterr().err


def test_symlinked_report_is_refused(tmp_path, capsys):
    src = make_input(tmp_path)
    (tmp_path / "real.json").write_text((src / "a.json").read_text(encoding="utf-8"),
                                        encoding="utf-8")
    (src / "h.json").symlink_to(tmp_path / "real.json")
    m = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
    m["entries"].append({"file": "h.json", "optIn": True, "category": "blog"})
    (src / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
    assert agg.main(["--in", str(src), "--out", str(tmp_path / "out")]) == 2


def test_missing_manifest_or_missing_file_is_a_usage_error(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    assert agg.main(["--in", str(empty), "--out", str(tmp_path / "o")]) == 2
    src = make_input(tmp_path)
    m = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
    m["entries"].append({"file": "nope.json", "optIn": True, "category": "blog"})
    (src / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
    assert agg.main(["--in", str(src), "--out", str(tmp_path / "o2")]) == 2


def test_report_without_score_is_invalid_not_a_zero(tmp_path):
    src = make_input(tmp_path)
    bad = report("https://b.example", 80, 70, 90, 80, 75, 100)
    del bad["score"]["overall"]
    (src / "b.json").write_text(json.dumps(bad), encoding="utf-8")
    out = tmp_path / "out"
    assert agg.main(["--in", str(src), "--out", str(out)]) == 0
    s = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert s["sites"]["included"] == 3
    assert s["sites"]["excluded"]["invalid-report"] == 2


def test_percentile_is_exact_for_odd_sizes():
    assert agg.percentile([1, 2, 3, 4, 5], 50) == 3
    assert agg.percentile([10], 25) == 10
    assert agg.percentile([1, 2, 3, 4], 25) == 1.75   # 1 + 0.75*1


def test_round_half_up_one_decimal():
    assert agg.fmt1(93.75) == 93.8
    assert agg.fmt1(0.25) == 0.3   # round() would give 0.2 (banker's rounding)


# --- cost comparison ------------------------------------------------------------------------

def rec(engine, model, prompt, run, status, usage, usd, basis):
    return {"schema": "omnirank.track.ai-result", "version": 1, "run_id": "2026-11-29-aaaa1111",
            "engine": engine, "model": model, "prompt_id": prompt, "run": run,
            "status": status, "usage": usage, "cost_usd": usd, "cost_basis": basis,
            "analysis": {"mentioned": False}}


def make_runs(tmp_path: Path) -> Path:
    d = tmp_path / "run"
    d.mkdir()
    records = {
        "g1.json": rec("gemini", "m1", "p1", 0, "ok",
                       {"input_tokens": 100, "output_tokens": 50, "searches": 1}, 0.0010, "usage"),
        "g2.json": rec("gemini", "m1", "p2", 0, "ok",
                       {"input_tokens": 200, "output_tokens": 100, "searches": 1}, 0.0020, "usage"),
        "g3.json": rec("gemini", "m1", "p3", 0, "ok", None, 0.0050, "estimate"),
        "g4.json": rec("gemini", "m1", "p4", 0, "error", None, 0.0070, "estimate"),
        "a1.json": rec("anthropic", "m2", "p1", 0, "ok",
                       {"input_tokens": 300, "output_tokens": 80, "searches": 0}, 0.0030, "usage"),
    }
    for n, r in records.items():
        (d / n).write_text(json.dumps(r), encoding="utf-8")
    (d / "manifest.json").write_text(json.dumps({"schema": "omnirank.track.ai-run"}),
                                     encoding="utf-8")
    return d


def test_cost_summary_counts_only_usage_priced_ok_calls(tmp_path):
    summary = cost.summarize(cost.load_records(make_runs(tmp_path))[0])
    rows = {(r["engine"], r["model"]): r for r in summary["rows"]}
    g = rows[("gemini", "m1")]
    # measured: g1 + g2 only. tokens 100+200 in, 50+100 out, 2 searches, 0.0010+0.0020 usd
    assert (g["measured_calls"], g["input_tokens"], g["output_tokens"], g["searches"]) == (2, 300, 150, 2)
    assert g["measured_usd"] == "0.003000" and g["mean_usd_per_call"] == "0.001500"
    # g3 (estimate) and g4 (error) are reported separately and never added to measured
    assert g["unmeasured_calls"] == 2
    a = rows[("anthropic", "m2")]
    assert (a["measured_calls"], a["measured_usd"], a["unmeasured_calls"]) == (1, "0.003000", 0)
    assert summary["total_measured_usd"] == "0.006000"
    assert summary["measured_calls"] == 3
    assert summary["prompts"] == 4


def test_invalid_records_are_counted_and_never_summed(tmp_path):
    d = make_runs(tmp_path)
    (d / "bad1.json").write_text("{nope", encoding="utf-8")
    bad = rec("gemini", "<script>alert(1)</script>", "p9", 0, "ok",
              {"input_tokens": 1, "output_tokens": 1, "searches": 0}, 99.0, "usage")
    (d / "bad2.json").write_text(json.dumps(bad), encoding="utf-8")
    neg = rec("gemini", "m1", "p8", 0, "ok",
              {"input_tokens": 1, "output_tokens": 1, "searches": 0}, -5.0, "usage")
    (d / "bad3.json").write_text(json.dumps(neg), encoding="utf-8")
    records, invalid = cost.load_records(d)
    assert invalid == 3 and len(records) == 5
    assert cost.summarize(records)["total_measured_usd"] == "0.006000"


def test_empty_input_renders_not_measured_yet_and_no_numbers():
    html = cost.render_table(cost.summarize([]))
    assert html.count("not measured yet") >= 4
    assert not re.search(r"\d", re.sub(r"<[^>]+>", "", html))


def test_populated_table_shows_measured_numbers_and_no_savings_claim(tmp_path):
    html = cost.render_table(cost.summarize(cost.load_records(make_runs(tmp_path))[0]))
    assert "0.003000" in html and "0.001500" in html and "0.006000" in html
    assert "not measured yet" not in html
    assert not re.search(r"(?i)\bsav(es?|ings?)\b|cheaper", html)
    assert "not compared" in html.lower()


def test_html_escapes_untrusted_names():
    summary = {"rows": [{"engine": "gemini", "model": "m<b>1", "measured_calls": 1,
                         "input_tokens": 1, "output_tokens": 1, "searches": 0,
                         "measured_usd": "0.000001", "mean_usd_per_call": "0.000001",
                         "unmeasured_calls": 0}],
               "total_measured_usd": "0.000001", "measured_calls": 1, "prompts": 1,
               "unmeasured_calls": 0, "invalid_records": 0}
    assert "<b>" not in cost.render_table(summary)


def test_committed_cost_page_matches_the_generator_with_no_data():
    page = (SITE / "cost-comparison.html").read_text(encoding="utf-8")
    assert cost.region(page) == cost.render_table(cost.summarize([]))
    assert cost.main(["--page", str(SITE / "cost-comparison.html"), "--check"]) == 0


def test_check_fails_when_the_region_is_edited(tmp_path):
    page = tmp_path / "p.html"
    page.write_text((SITE / "cost-comparison.html").read_text(encoding="utf-8").replace(
        "<td>not measured yet</td>", "<td>saves 80 percent</td>", 1), encoding="utf-8")
    assert cost.main(["--page", str(page), "--check"]) == 1
    assert cost.main(["--page", str(page)]) == 0
    assert cost.main(["--page", str(page), "--check"]) == 0


def test_runs_directory_fills_the_page(tmp_path):
    page = tmp_path / "p.html"
    page.write_text((SITE / "cost-comparison.html").read_text(encoding="utf-8"), encoding="utf-8")
    assert cost.main(["--page", str(page), "--runs", str(make_runs(tmp_path))]) == 0
    assert "0.006000" in page.read_text(encoding="utf-8")


def test_missing_runs_directory_or_page_is_a_usage_error(tmp_path):
    page = str(SITE / "cost-comparison.html")
    assert cost.main(["--page", page, "--runs", str(tmp_path / "nope")]) == 2
    assert cost.main(["--page", str(tmp_path / "nope.html")]) == 2


def test_a_call_saved_twice_is_counted_once(tmp_path):
    d = make_runs(tmp_path)
    (d / "g1-copy.json").write_text((d / "g1.json").read_text(encoding="utf-8"),
                                    encoding="utf-8")
    records, invalid = cost.load_records(d)
    assert invalid == 1 and len(records) == 5
    assert cost.summarize(records)["total_measured_usd"] == "0.006000"


# --- review fixes: CSV/markdown injection, hostile hosts, parser exhaustion -------------------

@pytest.mark.parametrize("value", ["=cmd|calc!a0", "+1+1", "-2+3", "@SUM(1)", "\tx", "\rx"])
def test_csv_cells_starting_with_formula_characters_are_neutralised(value):
    assert agg.csv_cell(value) == "'" + value
    assert agg.csv_cell("plain") == "plain"
    assert agg.csv_cell(7) == 7


def test_render_csv_neutralises_every_cell_and_header():
    out = agg.render_csv(["=a", "b"], [{"=a": "=HYPERLINK(1)", "b": "ok"}])
    rows = list(csv.reader(io.StringIO(out)))
    assert rows == [["'=a", "b"], ["'=HYPERLINK(1)", "ok"]]


@pytest.mark.parametrize("site", [
    "https://=cmd|calc!a0/", "https://a_b.example/", "https://-bad.example/",
    "https://" + "a" * 64 + ".example/", "https://" + ".".join(["a"] * 130) + "/",
    "https://[::1]/", "https://exa mple.com/"])
def test_hostile_hosts_make_the_report_invalid(site):
    assert agg.parse_report(report(site, 1, 1, 1, 1, 1, 1)) is None


def test_idn_and_punycode_hosts_are_accepted():
    ok = agg.parse_report(report("https://xn--bcher-kva.example/", 1, 1, 1, 1, 1, 1))
    assert ok and ok["host"] == "xn--bcher-kva.example"


def test_hostile_host_never_reaches_the_dataset(tmp_path):
    src = make_input(tmp_path)
    (src / "b.json").write_text(json.dumps(report(
        "https://=cmd|calc!a0/", 80, 70, 90, 80, 75, 100)), encoding="utf-8")
    out = tmp_path / "out"
    assert agg.main(["--in", str(src), "--out", str(out)]) == 0
    assert "calc" not in (out / "dataset.csv").read_text(encoding="utf-8")
    s = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert s["sites"]["excluded"]["invalid-report"] == 2


@pytest.mark.parametrize("field,value", [
    ("category", "=cmd|calc"), ("category", "@x"), ("category", "a|b"),
    ("category", "x\ny")])
def test_hostile_manifest_category_is_refused(tmp_path, field, value):
    src = make_input(tmp_path)
    m = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
    m["entries"][0][field] = value
    (src / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
    assert agg.main(["--in", str(src), "--out", str(tmp_path / "o")]) == 2


@pytest.mark.parametrize("bad", [
    {"version": "=1+1"}, {"finding": "=evil.id"}, {"finding": "a|b.c"}])
def test_hostile_version_or_finding_id_makes_report_invalid(bad):
    rep = report("https://a.example/", 1, 1, 1, 1, 1, 1,
                 findings=[("seo.x", "error", "https://a.example/")])
    if "version" in bad:
        rep["tool"]["version"] = bad["version"]
    else:
        rep["findings"][0]["id"] = bad["finding"]
    assert agg.parse_report(rep) is None


def test_markdown_cells_are_escaped():
    assert agg.md_cell("a|b\nc") == "a\\|b c"
    assert "<" not in agg.md_cell("<script>")


def test_hostile_frame_cannot_inject_markdown(tmp_path):
    src = make_input(tmp_path)
    m = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
    m["frame"] = "x\n# injected heading | <script>alert(1)</script>"
    (src / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
    out = tmp_path / "out"
    assert agg.main(["--in", str(src), "--out", str(out)]) == 0
    md = (out / "summary.md").read_text(encoding="utf-8")
    assert "\n# injected" not in md and "<script>" not in md
    frame = json.loads((out / "summary.json").read_text(encoding="utf-8"))["frame"]
    assert "\n" not in frame


def test_deeply_nested_report_is_counted_invalid_and_the_run_continues(tmp_path):
    src = make_input(tmp_path)
    (src / "b.json").write_text("[" * 200_000 + "]" * 200_000, encoding="utf-8")
    out = tmp_path / "out"
    assert agg.main(["--in", str(src), "--out", str(out)]) == 0
    s = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert s["sites"]["included"] == 3
    assert s["sites"]["excluded"]["invalid-report"] == 2


def test_huge_number_report_is_counted_invalid(tmp_path):
    src = make_input(tmp_path)
    (src / "b.json").write_text('{"score": {"overall": ' + "9" * 100_000 + "}}",
                                encoding="utf-8")
    out = tmp_path / "out"
    assert agg.main(["--in", str(src), "--out", str(out)]) == 0
    s = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert s["sites"]["included"] == 3


def test_deeply_nested_manifest_is_a_usage_error_not_a_crash(tmp_path):
    src = make_input(tmp_path)
    (src / "manifest.json").write_text("[" * 200_000, encoding="utf-8")
    assert agg.main(["--in", str(src), "--out", str(tmp_path / "o")]) == 2


def test_cost_loader_survives_deep_nesting_and_huge_numbers(tmp_path):
    d = make_runs(tmp_path)
    (d / "deep.json").write_text("[" * 200_000, encoding="utf-8")
    (d / "big.json").write_text("9" * 100_000, encoding="utf-8")
    records, invalid = cost.load_records(d)
    assert len(records) == 5 and invalid == 2
