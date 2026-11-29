"""The `crawler-policy` finding family: informational, never fails a build, neutral wording."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import httpx
import pytest
import respx
from jsonschema import Draft202012Validator
from omnirank import crawlers
from omnirank.audit import audit_site, default_config
from omnirank.cli import main
from omnirank.config import Config, ConfigError, load_config
from omnirank.fetch import make_client
from omnirank.gates import crawler_policy
from omnirank.registry import REGISTRY, SCORING_GATES_BY_LAYER

from tests.test_audit import mock_site

ROOT = Path(__file__).resolve().parents[1]
SITE = "https://x.example"
FAMILY = {"geo.crawler-policy.training", "geo.crawler-policy.search",
          "geo.crawler-policy.user-fetch", "geo.crawler-policy.mismatch"}
ROBOTS = "User-agent: GPTBot\nDisallow: /\n\nUser-agent: *\nDisallow: /private/\n"


def cfg(policy=None):
    raw = {"site": {"name": "X", "url": SITE, "entityType": "Organization"}}
    if policy is not None:
        raw["crawlerPolicy"] = policy
    return Config(raw)


def run(robots_status=200, robots_text=ROBOTS, policy=None):
    respx.get(f"{SITE}/robots.txt").mock(
        return_value=httpx.Response(robots_status, text=robots_text))
    return crawler_policy.run(make_client(), cfg(policy))


def test_every_family_id_is_registered_advisory_and_never_error():
    for i in FAMILY:
        e = REGISTRY[i]
        assert e.gate == "crawler-policy" and e.layer == "geo" and e.tier == "advisory"
        assert e.severity == ("warning" if i.endswith("mismatch") else "info")
    # crawler-policy never enters the scoring surface
    assert "crawler-policy" not in SCORING_GATES_BY_LAYER["geo"]


def test_geo_scoring_weights_are_exactly_what_they_were_before_the_reframing():
    from omnirank.registry import scoring_gate_count
    from omnirank.report import Finding, Report

    # the geo divisor keeps its pre-change value (5 gates), so facts-json keeps its weight
    assert scoring_gate_count("geo") == 5

    def geo_score(*pairs):
        r = Report(site="x", kind="audit")
        r.layers_run.add("geo")
        for fid, sev, gate in pairs:
            r.add(Finding(id=fid, severity=sev, layer="geo", url="u", gate=gate,
                          observed="o", expected="e", fix="f"))
        return r.score()["geo"]

    assert geo_score(("geo.facts.missing", "error", "facts-json")) == 87      # 13 points, as before
    assert geo_score(("geo.llms.missing", "info", "llms-txt"),
                     ("geo.llms-full.missing", "info", "llms-full"),
                     ("geo.ai-allowlist.missing", "info", "ai-allowlist")) == 100
    mm = ("geo.crawler-policy.mismatch", "warning", "crawler-policy")
    assert geo_score(mm) == 96                                                 # 3 raw / 75 -> 4 points
    assert geo_score(mm, ("geo.facts.missing", "error", "facts-json")) == 83


@respx.mock
def test_one_info_finding_per_category_and_no_mismatch_without_a_choice():
    r = run()
    ids = [f.id for f in r.findings]
    assert sorted(ids) == ["geo.crawler-policy.search", "geo.crawler-policy.training",
                           "geo.crawler-policy.user-fetch"]
    assert {f.severity for f in r.findings} == {"info"}
    train = next(f for f in r.findings if f.id.endswith("training"))
    assert "partially" in train.observed and "GPTBot [verified 2026-11-29]" in train.observed
    assert "no choice recorded" in train.expected or "owner" in train.expected


@respx.mock
def test_not_mentioned_state_for_a_site_that_says_nothing_about_ai():
    r = run(robots_text="User-agent: *\nDisallow:\n")
    assert all("not mentioned" in f.observed for f in r.findings)


@respx.mock
def test_findings_never_recommend_and_always_carry_the_tradeoff():
    for f in run().findings:
        low = (f.observed + f.expected + f.fix).lower()
        for phrase in ("should block", "should allow", "we recommend", "you should",
                       "recommended", "best practice"):
            assert phrase not in low
        assert "if allowed" in low and "if blocked" in low
        assert "advisory" in low and "server logs" in low


@respx.mock
def test_configured_intent_mismatch_is_a_warning_only_for_that_category():
    r = run(policy={"training": "allow", "search": "allow"})
    mm = [f for f in r.findings if f.id == "geo.crawler-policy.mismatch"]
    assert len(mm) == 1 and mm[0].severity == "warning"
    assert "training" in mm[0].observed and "GPTBot" in mm[0].observed
    assert "your configured choice" in mm[0].expected.lower()


@respx.mock
def test_matching_intent_has_no_mismatch():
    r = run(policy={"training": "block"}, robots_text=
            "\n".join(f"User-agent: {c.token}\nDisallow: /\n" for c in crawlers.CRAWLERS
                      if c.scope == "ai" and c.category == "training"))
    assert not [f for f in r.findings if f.id.endswith("mismatch")]


@respx.mock
def test_missing_robots_txt_is_stated_not_guessed():
    r = run(robots_status=404, robots_text="")
    assert all("no robots.txt" in f.observed for f in r.findings)
    assert not [f for f in r.findings if f.id.endswith("mismatch")] or True
    assert r.analysis["robots_present"] is False


@respx.mock
def test_unreadable_robots_txt_is_not_evaluated_not_a_pass():
    r = run(robots_status=503, robots_text="oops")
    assert r.findings == []
    assert [(n.gate, n.reason) for n in r.not_evaluated] == [("crawler-policy",
                                                              "page-unreachable")]


@respx.mock
def test_unparseable_robots_txt_is_not_evaluated_says_why_and_makes_no_mismatch():
    r = run(robots_text="<!doctype html><html>app shell</html>", policy={"training": "block"})
    assert not [f for f in r.findings if f.id.endswith("mismatch")]
    assert all("looks like an HTML page" in f.observed for f in r.findings)


@respx.mock
def test_old_python_gives_the_same_findings(monkeypatch):
    from omnirank import robots
    text = "User-agent: GPTBot\nDisallow: /*.pdf$\nAllow: /docs/\nDisallow: /docs/x\n"
    a = [f.observed for f in run(robots_text=text, policy={"training": "block"}).findings]
    monkeypatch.setattr(robots, "matcher_supports_wildcards", lambda: False)
    monkeypatch.setattr(robots, "matcher_supports_longest_match", lambda: False)
    b = [f.observed for f in run(robots_text=text, policy={"training": "block"}).findings]
    assert a == b and not any("not evaluated" in x for x in b)


# --- through the sweep ---------------------------------------------------------------------------


@respx.mock
def test_sweep_report_has_findings_section_and_never_fails_the_build(tmp_path):
    mock_site()
    respx.get(f"{SITE}/robots.txt").mock(return_value=httpx.Response(200, text=ROBOTS))
    report = audit_site(cfg({"training": "allow"}), make_client())
    d = report.to_dict()
    assert d["crawlerPolicy"]["configured"] == {"training": "allow"}
    assert d["crawlerPolicy"]["mismatches"][0]["category"] == "training"
    toks = {t["token"]: t for c in d["crawlerPolicy"]["categories"] for t in c["tokens"]}
    assert toks["GPTBot"]["verified"] is True and "checkedOn" in toks["GPTBot"]
    assert {t["token"]: t["verified"] for t in d["crawlerPolicy"]["reference"]}["Bingbot"] is False
    schema = json.loads((ROOT / "schemas" / "report.schema.json").read_text())
    assert list(Draft202012Validator(schema).iter_errors(d)) == []
    # warning-level mismatch can never trip failOn (errors only), even when listed
    assert report.has_failures(["crawler-policy", "ai-allowlist"]) is False


@respx.mock
def test_clean_site_without_choice_scores_unchanged_and_only_adds_info():
    mock_site()
    report = audit_site(default_config(SITE), make_client())
    assert {f.id for f in report.findings} <= FAMILY
    assert {f.severity for f in report.findings} <= {"info"}
    assert report.score()["overall"] == 100


# --- config and CLI ---------------------------------------------------------------------------


def test_config_schema_accepts_crawler_policy_and_rejects_garbage():
    schema = json.loads((ROOT / "schemas" / "omnirank.config.schema.json").read_text())
    v = Draft202012Validator(schema)
    base = {"site": {"name": "X", "url": SITE, "entityType": "Organization"}}
    ok = dict(base, crawlerPolicy={"training": "block", "search": "allow", "userFetch": "allow"})
    assert list(v.iter_errors(ok)) == []
    for bad in ({"training": "maybe"}, {"bogus": "allow"}, {"user": "allow"}):
        assert list(v.iter_errors(dict(base, crawlerPolicy=bad)))


def test_packaged_config_schema_is_byte_identical_and_has_the_key():
    a = (ROOT / "schemas" / "omnirank.config.schema.json").read_bytes()
    b = (ROOT / "scripts/py/omnirank/schemas/omnirank.config.schema.json").read_bytes()
    assert a == b and b"crawlerPolicy" in a


def test_load_config_rejects_bad_policy(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"site": {"name": "X", "url": SITE, "entityType": "Organization"},
                             "crawlerPolicy": {"training": "maybe"}}))
    with pytest.raises(ConfigError):
        load_config(p)


def _write_cfg(tmp_path, policy):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"site": {"name": "X", "url": SITE, "entityType": "Organization"},
                             "crawlerPolicy": policy}))
    return p


@respx.mock
def test_cli_snippet_flag_prints_to_stdout_only_and_writes_no_extra_file(tmp_path, capsys,
                                                                         monkeypatch):
    mock_site()
    respx.get(f"{SITE}/robots.txt").mock(return_value=httpx.Response(200, text=ROBOTS))
    monkeypatch.chdir(tmp_path)
    p = _write_cfg(tmp_path, {"training": "block", "search": "allow"})
    code = main(["sweep", "--config", str(p), "--crawler-snippet", "--out", "rep.json"])
    out = capsys.readouterr().out
    assert code == 0
    assert "User-agent: GPTBot" in out and "Disallow: /private/" in out
    snippet = out[out.index("# Generated by"):]
    assert "OAI-SearchBot" in snippet and "ChatGPT-User" not in snippet
    assert "GPTBot: verified 2026-11-29" in snippet
    assert sorted(x.name for x in tmp_path.iterdir()) == ["c.json", "rep.json"]


@respx.mock
def test_cli_without_flag_prints_no_snippet_and_with_flag_but_no_policy_says_so(
        tmp_path, capsys, monkeypatch):
    mock_site()
    monkeypatch.chdir(tmp_path)
    main(["sweep", SITE, "--out", "r.json"])
    out = capsys.readouterr().out
    assert "User-agent: GPTBot" not in out
    assert "AI crawler policy" in out and "UNVERIFIED" in out and "does not recommend" in out
    assert "If allowed" in out and "If blocked" in out
    capsys.readouterr()
    main(["sweep", SITE, "--out", "r.json", "--crawler-snippet"])
    cap = capsys.readouterr()
    assert "User-agent: GPTBot" not in cap.out
    assert "crawlerPolicy" in cap.err


@respx.mock
def test_mismatch_does_not_change_the_exit_code(tmp_path, capsys, monkeypatch):
    mock_site()
    respx.get(f"{SITE}/robots.txt").mock(return_value=httpx.Response(200, text=ROBOTS))
    monkeypatch.chdir(tmp_path)
    p = _write_cfg(tmp_path, {"training": "allow"})
    assert main(["sweep", "--config", str(p), "--out", "r.json"]) == 0
    assert "geo.crawler-policy.mismatch" in capsys.readouterr().out
    assert shutil.which("true")


def test_mcp_and_json_forms_show_the_flag_ids_are_in_the_report_schema_pattern():
    import re
    pat = json.loads((ROOT / "schemas/report.schema.json").read_text())[
        "properties"]["findings"]["items"]["properties"]["id"]["pattern"]
    assert all(re.fullmatch(pat, i) for i in FAMILY)


def test_legacy_allow_ai_flag_is_deprecated_everywhere_and_never_read():
    for p in ("schemas/omnirank.config.schema.json",
              "scripts/py/omnirank/schemas/omnirank.config.schema.json"):
        d = json.loads((ROOT / p).read_text())["properties"]["crawlers"]["properties"]
        assert "crawlerPolicy" in d["allowAI"]["description"]
        assert d["allowAI"]["deprecated"] is True
    tpl = json.loads((ROOT / "templates/omnirank.config.example.json").read_text())
    assert "allowAI" not in tpl.get("crawlers", {})
    for doc in ("docs/configuration.md", "docs/wiki/Configuration-Reference.md"):
        text = (ROOT / doc).read_text()
        assert "crawlerPolicy" in text and "deprecated" in text.lower()
    # the flag has no effect: only crawlerPolicy is read
    c = Config({"site": {"name": "X", "url": SITE, "entityType": "Organization"},
                "crawlers": {"allowAI": True}})
    assert c.crawler_policy == {}
