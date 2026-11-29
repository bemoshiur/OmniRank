import json
import os
import re

import pytest
from omnirank.report_cmd import delta, model, render

from tests._report_cmd_support import (
    HOSTILE,
    current_report,
    finding,
    hostile_report,
    make_report,
    previous_report,
    write_json,
)

# ---- model.load_report -------------------------------------------------------------

def test_load_report_file(tmp_path):
    p = write_json(tmp_path / "r.json", current_report())
    assert model.load_report(p)["site"] == "https://x.example"


def test_load_report_rejects_non_report(tmp_path):
    p = write_json(tmp_path / "r.json", {"hello": "world"})
    with pytest.raises(model.ReportError):
        model.load_report(p)


def test_load_report_rejects_bad_json_and_oversize(tmp_path, monkeypatch):
    (tmp_path / "bad.json").write_text("{nope")
    with pytest.raises(model.ReportError):
        model.load_report(tmp_path / "bad.json")
    monkeypatch.setattr(model, "MAX_REPORT_BYTES", 10)
    p = write_json(tmp_path / "r.json", current_report())
    with pytest.raises(model.ReportError, match="larger"):
        model.load_report(p)


def test_load_report_rejects_malformed_findings(tmp_path):
    bad = current_report()
    bad["findings"][0]["severity"] = "catastrophic"
    with pytest.raises(model.ReportError):
        model.load_report(write_json(tmp_path / "r.json", bad))
    bad = current_report()
    bad["score"]["seo"] = "high"
    with pytest.raises(model.ReportError):
        model.load_report(write_json(tmp_path / "r2.json", bad))


def test_dir_picks_latest_and_previous(tmp_path):
    d = tmp_path / ".omnirank" / "reports"
    write_json(d / "2026-11-01-audit.json", previous_report())
    write_json(d / "2026-11-08-audit.json", current_report())
    cur, prev = model.load_pair(tmp_path, None)
    assert len(cur["findings"]) == 3
    assert len(prev["findings"]) == 1


def test_dir_single_report_has_no_previous(tmp_path):
    write_json(tmp_path / "2026-11-08-audit.json", current_report())
    cur, prev = model.load_pair(tmp_path, None)
    assert prev is None and cur["site"]


def test_dir_ignores_symlink_escaping_dir(tmp_path):
    outside = write_json(tmp_path / "outside" / "2099-01-01-audit.json", hostile_report())
    inner = tmp_path / "in"
    write_json(inner / "2026-11-08-audit.json", current_report())
    os.symlink(outside, inner / "2099-01-01-audit.json")
    cur, _ = model.load_pair(inner, None)
    assert len(cur["findings"]) == 3          # the symlink was not followed


def test_empty_dir_is_an_error(tmp_path):
    with pytest.raises(model.ReportError, match="no usable report"):
        model.load_pair(tmp_path, None)


def test_clean_text_strips_control_characters():
    assert model.clean("a\x1b[31mred\x07\x00b") == "a[31mredb"
    assert model.clean("x" * 5000, limit=10).startswith("x" * 9)
    assert len(model.clean("x" * 5000, limit=10)) <= 10


# ---- delta -------------------------------------------------------------------------

def test_delta_finds_new_findings_and_score_drops():
    d = delta.compute(previous_report(), current_report())
    ids = {f["id"] for f in d.new_findings}
    assert ids == {"seo.title.missing", "geo.facts.stale"}
    assert d.resolved == []
    assert d.score_changes["seo"] < 0
    assert d.has_regression
    assert {f["id"] for f in d.regressions} == {"seo.title.missing"}   # info is not one


def test_delta_info_only_is_not_a_regression():
    cur = make_report([finding(id="geo.x", layer="geo", gate="x", severity="info")])
    prev = make_report([])
    assert not delta.compute(prev, cur).has_regression


def test_delta_improvement_resolved():
    d = delta.compute(current_report(), previous_report())
    assert {f["id"] for f in d.resolved} == {"seo.title.missing", "geo.facts.stale"}
    assert not d.has_regression
    assert d.score_changes["seo"] > 0


def test_delta_score_drop_alone_is_a_regression():
    prev = make_report([], layers=("seo",))
    cur = make_report([finding(severity="warning", id="seo.w", gate="w")], layers=("seo",))
    d = delta.compute(prev, cur)
    assert d.has_regression


def test_delta_layer_missing_in_previous_is_not_compared():
    prev = make_report([], layers=("seo",))
    cur = make_report([], layers=("seo", "aeo"))
    d = delta.compute(prev, cur)
    assert "aeo" not in d.score_changes
    assert "aeo" in d.new_layers


def test_delta_without_previous():
    d = delta.compute(None, current_report())
    assert d.previous is None and not d.has_regression and d.new_findings == []


# ---- HTML --------------------------------------------------------------------------

def opts(**kw):
    base = {"white_label": None, "no_branding": False, "cta": True, "generated": "2026-11-29"}
    base.update(kw)
    return render.Options(**base)


def test_html_is_single_file_with_csp_and_no_external_assets():
    out = render.to_html(current_report(), delta.compute(previous_report(), current_report()),
                         opts())
    assert out.startswith("<!doctype html>")
    assert "Content-Security-Policy" in out and "default-src 'none'" in out
    assert "<script" not in out.lower()
    for bad in ("src=", "<link", "@import", "url(", "http-equiv=\"refresh\""):
        assert bad not in out, bad
    assert "<style>" in out and "@media print" in out


def test_html_escapes_all_page_derived_text():
    out = render.to_html(hostile_report(), None, opts())
    assert "<script>alert" not in out
    assert "&lt;script&gt;" in out
    # nothing from the page may become an attribute or a link
    assert "href=\"https://x.example" not in out


def test_html_escapes_white_label_name():
    out = render.to_html(current_report(), None, opts(white_label=HOSTILE))
    assert "<script>alert" not in out and "&lt;script&gt;" in out


def test_html_sections_present():
    out = render.to_html(current_report(), delta.compute(previous_report(), current_report()),
                         opts())
    for h in ("Readiness by layer", "Evidence legend", "Prioritized findings",
              "Changes since the previous run", "Limits of this report"):
        assert h in out, h
    for tag in ("[standard]", "[guideline]", "[correlational]", "[experimental]"):
        assert tag in out
    assert "page-unreachable" in out                       # not-evaluated is visible
    assert out.index("seo.title.missing") < out.index("aeo.answer.missing")  # errors first


def test_html_no_previous_says_so():
    out = render.to_html(current_report(), delta.compute(None, current_report()), opts())
    assert "No previous report" in out


def test_branding_default_white_label_and_none():
    d = None
    default = render.to_html(current_report(), d, opts())
    assert "OmniRank" in default
    wl = render.to_html(current_report(), d, opts(white_label="Acme SEO Studio"))
    assert "Acme SEO Studio" in wl
    assert "OmniRank" not in wl and "omnirank" not in wl.lower().replace("cal.com", "")
    nb = render.to_html(current_report(), d, opts(no_branding=True, cta=False))
    assert "omnirank" not in nb.lower()


def test_branding_never_alters_findings_or_scores():
    d = delta.compute(previous_report(), current_report())
    rep = current_report()
    a = render.to_markdown(rep, d, opts())
    b = render.to_markdown(rep, d, opts(white_label="Acme"))
    keep = lambda s: [ln for ln in s.splitlines() if "OmniRank" not in ln and "Acme" not in ln]
    assert keep(a) == keep(b)


def test_cta_on_by_default_and_off_with_flag():
    on = render.to_html(current_report(), None, opts())
    assert "Want us to implement it?" in on
    assert 'href="https://cal.com/ticonsys/meeting"' in on
    off = render.to_html(current_report(), None, opts(cta=False))
    assert "cal.com" not in off and "implement it" not in off
    md = render.to_markdown(current_report(), None, opts())
    assert "Want us to implement it? → https://cal.com/ticonsys/meeting" in md
    assert "cal.com" not in render.to_markdown(current_report(), None, opts(cta=False))


def test_cta_never_in_json_sarif_junit_csv():
    from omnirank import formats
    rep = current_report()
    blob = json.dumps(rep) + json.dumps(formats.to_sarif(rep)) + formats.to_junit(rep)
    blob += render.to_csv_findings(rep) + render.to_csv_scores(rep)
    assert "cal.com" not in blob and "implement it" not in blob


# ---- Markdown ----------------------------------------------------------------------

def test_markdown_neutralises_hostile_text():
    md = render.to_markdown(hostile_report(), None, opts())
    for ln in md.splitlines():                   # raw html only ever sits in a code span
        for m in re.finditer("<script>", ln):
            assert ln[:m.start()].count("`") % 2 == 1, ln
    lines = [ln for ln in md.splitlines() if "alert" in ln]
    assert lines and all("`" in ln for ln in lines)


def test_markdown_mention_is_inert():
    rep = make_report([finding(observed="ping @octocat now", fix="see @everyone")])
    md = render.to_markdown(rep, None, opts())
    for ln in md.splitlines():
        if "@octocat" in ln or "@everyone" in ln:
            idx = ln.index("@")
            assert ln[:idx].count("`") % 2 == 1      # inside a code span


def test_markdown_table_cells_cannot_break_rows():
    rep = make_report([finding(observed="a|b\nc")])
    md = render.to_markdown(rep, None, opts())
    assert any("a|b c" in ln for ln in md.splitlines())   # newline became a space


# ---- CSV ---------------------------------------------------------------------------

def test_csv_formula_injection_safe():
    import csv
    import io
    text = render.to_csv_findings(hostile_report())
    rows = list(csv.reader(io.StringIO(text)))
    assert rows[0][:3] == ["generated", "site", "layer"]
    for row in rows[1:]:
        for cell in row:
            assert not cell or cell[0] not in "=+-@\t\r", cell
    flat = "\n".join(",".join(r) for r in rows)
    assert "'=HYPERLINK" in flat and "'+1+1" in flat and "'@SUM" in flat and "'-2+3" in flat


def test_csv_scores_numeric_columns_untouched():
    import csv
    import io
    rows = list(csv.reader(io.StringIO(render.to_csv_scores(current_report()))))
    assert rows[0] == ["generated", "site", "layer", "score"]
    assert ["seo"] in [[r[2]] for r in rows[1:]]
    assert all(r[3].lstrip("-").isdigit() for r in rows[1:])


def test_csv_strips_control_chars():
    rep = make_report([finding(observed="a\x00b\x1bc")])
    assert "\x00" not in render.to_csv_findings(rep) and "\x1b" not in render.to_csv_findings(rep)
