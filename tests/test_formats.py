import json
import xml.etree.ElementTree as ET

import httpx
import pytest
import respx
from omnirank import __version__
from omnirank.cli import main
from omnirank.formats import to_junit, to_sarif

from tests.test_audit import SITE, mock_site

BENGALI = "শিরোনাম নেই"


def _finding(id_, severity="error", layer="seo", gate="h1", url="https://x.example/",
             observed="o", expected="e", fix="f"):
    return {"id": id_, "severity": severity, "layer": layer, "url": url, "gate": gate,
            "observed": observed, "expected": expected, "fix": fix, "fixTier": "advisory"}


def _report(findings, not_evaluated=(), score=None):
    return {
        "tool": {"name": "omnirank", "version": __version__},
        "site": "https://x.example",
        "kind": "site",
        "score": score or {"seo": 70, "aeo": 100, "overall": 85},
        "findings": list(findings),
        "notEvaluated": list(not_evaluated),
    }


def test_sarif_structure():
    rep = _report([
        _finding("seo.h1.missing", url="https://x.example/a"),
        _finding("seo.h1.missing", url="https://x.example/b"),
        _finding("aeo.faq.none", "warning", "aeo", "faq"),
        _finding("seo.title.long", "info", url=""),
    ])
    sarif = to_sarif(rep)
    assert sarif["version"] == "2.1.0"
    assert "$schema" in sarif
    assert len(sarif["runs"]) == 1
    run = sarif["runs"][0]
    driver = run["tool"]["driver"]
    assert driver["name"] == "omnirank"
    assert driver["version"] == __version__
    rule_ids = [r["id"] for r in driver["rules"]]
    assert len(rule_ids) == len(set(rule_ids)) == 3
    assert len(run["results"]) == 4
    assert {r["ruleId"] for r in run["results"]} <= set(rule_ids)
    levels = [r["level"] for r in run["results"]]
    assert levels == ["error", "error", "warning", "note"]
    first = run["results"][0]
    assert first["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] \
        == "https://x.example/a"
    for part in ("o", "e", "f"):
        assert part in first["message"]["text"]
    # a finding with no url still yields a result, just without a location
    assert "locations" not in run["results"][3]
    json.dumps(sarif)


def test_sarif_empty_report():
    sarif = to_sarif(_report([]))
    assert sarif["runs"][0]["results"] == []
    assert sarif["runs"][0]["tool"]["driver"]["rules"] == []


def test_junit_counts_and_failures():
    rep = _report([
        _finding("seo.h1.missing", url="https://x.example/a"),
        _finding("seo.h1.missing", url="https://x.example/b"),
        _finding("aeo.faq.none", "warning", "aeo", "faq"),
        _finding("seo.title.long", "error", "seo", "title"),
    ], not_evaluated=[{"gate": "perf-x", "reason": "page-unreachable",
                       "url": "https://x.example/z"}])
    root = ET.fromstring(to_junit(rep))
    assert root.tag == "testsuites"
    suites = {s.get("name"): s for s in root.findall("testsuite")}
    assert {"seo", "aeo"} <= set(suites)
    seo = suites["seo"]
    assert [c.get("name") for c in seo.findall("testcase")] == ["h1", "title"]
    assert seo.get("tests") == "2" and seo.get("failures") == "2"
    # a warning-only gate is a testcase that does not fail
    aeo = suites["aeo"]
    assert aeo.get("tests") == "1" and aeo.get("failures") == "0"
    assert len(root.findall(".//failure")) == 2
    h1_failure = seo.find("testcase").find("failure")
    assert "2" in h1_failure.get("message")
    skipped = root.findall(".//skipped")
    assert len(skipped) == 1 and "page-unreachable" in skipped[0].get("message")
    assert int(root.get("failures")) == 2


def test_junit_escapes_special_characters():
    nasty = f'<b>&"quote"\' {BENGALI} ]]>'
    rep = _report([_finding("seo.h1.missing", observed=nasty, expected="a<b", fix="x&y")])
    text = to_junit(rep)
    root = ET.fromstring(text)  # must parse
    failure = root.find(".//failure")
    assert nasty in failure.text
    assert BENGALI in failure.get("message") or BENGALI in failure.text
    assert "a<b" in failure.text and "x&y" in failure.text


@respx.mock
def test_cli_writes_both_files_and_output_unchanged(tmp_path, capsys):
    mock_site()
    respx.get(f"{SITE}/").mock(return_value=httpx.Response(
        200, text="<html><body><p>no h1</p></body></html>"))
    plain = tmp_path / "plain.json"
    code0 = main(["sweep", SITE, "--out", str(plain), "--fail-on", "h1"])
    out0 = capsys.readouterr()

    sarif = tmp_path / "deep" / "dir" / "o.sarif"
    junit = tmp_path / "deep" / "o.xml"
    code1 = main(["sweep", SITE, "--out", str(plain), "--fail-on", "h1",
                  "--sarif", str(sarif), "--junit", str(junit)])
    out1 = capsys.readouterr()

    assert code0 == code1 == 1
    assert out0.out == out1.out
    assert out0.err == out1.err
    s = json.loads(sarif.read_text())
    assert s["version"] == "2.1.0" and s["runs"][0]["results"]
    ET.fromstring(junit.read_text())


@respx.mock
def test_deprecated_audit_accepts_the_flags(tmp_path, capsys):
    mock_site()
    sarif = tmp_path / "a.sarif"
    code = main(["audit", SITE, "--out", str(tmp_path / "r.json"), "--sarif", str(sarif)])
    err = capsys.readouterr().err
    assert code == 0
    assert sarif.exists()
    assert err.splitlines() == [
        'omnirank: "audit" is now "sweep"; the old name still works for one more release.']


def test_prescribe_does_not_get_the_flags():
    with pytest.raises(SystemExit):
        main(["prescribe", SITE, "--sarif", "x.sarif"])


def test_junit_well_formed_with_illegal_xml_characters():
    obs = f"x\x00y\x0b￾z￿ {BENGALI} \ud800"
    rep = _report([_finding("seo.h1.missing", observed=obs, gate="h\x01")],
                  not_evaluated=[{"gate": "g\x02", "reason": "page-unreachable",
                                  "url": "https://x.example/\x00"}])
    root = ET.fromstring(to_junit(rep))  # must not raise
    failure = root.find(".//failure")
    assert BENGALI in failure.text
    assert "\x00" not in failure.text and "�" in failure.text
    sarif = to_sarif(rep)
    assert json.loads(json.dumps(sarif)) == sarif
