"""Review-round tests: truncation safety, hostile JSON, defaults, noise control."""
import json
import re
import socket

import httpx
import pytest
import yaml
from omnirank.cli import main
from omnirank.connect import secrets as sec
from omnirank.report_cmd import delta, model, notify, portfolio, render

from tests._report_cmd_support import (
    current_report,
    finding,
    make_report,
    previous_report,
    write_json,
)

PAYLOAD = "@org/team #123 <img src=x> `tick` ``two`` ```three``` [l](http://e.x) " 


@pytest.fixture(autouse=True)
def _iso(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network used")
    monkeypatch.setattr(socket.socket, "connect", boom)
    sec.forget_secrets()
    notify.HTTP_FACTORY = None
    yield
    notify.HTTP_FACTORY = None
    sec.forget_secrets()


def _inert(line: str, needle: str) -> bool:
    """Every occurrence of needle sits inside a code span (parsed like CommonMark)."""
    spans = []
    i = 0
    while i < len(line):
        if line[i] == "`":
            j = i
            while j < len(line) and line[j] == "`":
                j += 1
            n = j - i
            k = line.find("`" * n, j)
            while k != -1 and (line[k + n:k + n + 1] == "`" or line[k - 1:k] == "`" and k > j):
                k = line.find("`" * n, k + 1)
            if k == -1:
                i = j
                continue
            spans.append((i, k + n))
            i = k + n
        else:
            i += 1
    return all(any(a <= m.start() < b for a, b in spans)
               for m in re.finditer(re.escape(needle), line))


# ---- (1) truncation per item ----------------------------------------------------------

def _big_delta():
    fs = [finding(id=f"seo.k{i}", gate=f"g{i}", url=f"https://x.example/{i}",
                  observed=(PAYLOAD * 40)[:2000], fix=(PAYLOAD * 40)[:2000])
          for i in range(25)]
    return delta.compute(make_report([]), make_report(fs))


@pytest.mark.parametrize("budget", list(range(1200, 9000, 331)) + [60_000])
def test_truncation_never_cuts_inside_an_item(monkeypatch, budget):
    monkeypatch.setattr(notify, "MAX_BODY", budget)
    body = notify.issue_body(_big_delta())
    assert len(body) <= budget
    for line in body.splitlines():
        for needle in ("@org/team", "#123", "<img"):
            assert _inert(line, needle), (budget, line[:80])
    # items are whole: every list line ends exactly like the renderer made it
    assert body.rstrip().endswith("capped.") or "truncated: " in body


def test_truncation_reports_count_of_omitted_items(monkeypatch):
    monkeypatch.setattr(notify, "MAX_BODY", 5000)
    body = notify.issue_body(_big_delta())
    m = re.search(r"truncated: (\d+) more item", body)
    assert m and int(m.group(1)) > 0


# ---- (2) hostile JSON -----------------------------------------------------------------

def test_deeply_nested_json_is_a_report_error(tmp_path):
    p = tmp_path / "deep.json"
    p.write_text("[" * 200_000 + "]" * 200_000)
    with pytest.raises(model.ReportError):
        model.load_report(p)


@pytest.mark.parametrize("cmd", ["report", "monitor"])
def test_cli_deep_json_exit_2_not_traceback(tmp_path, cmd, capsys):
    p = tmp_path / "deep.json"
    p.write_text("[" * 200_000)
    assert main([cmd, "--root", str(tmp_path), "--input", str(p)]) == 2
    assert "Traceback" not in capsys.readouterr().err


def test_portfolio_dir_survives_one_bad_site(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "r.json").write_text("[" * 200_000)
    write_json(tmp_path / "b" / "r.json", make_report([]))
    rows = {r["name"]: r for r in portfolio.from_directory(tmp_path)}
    assert rows["a"]["status"] in ("error", "skipped") and rows["b"]["status"] == "ok"


def test_portfolio_dir_survives_unexpected_load_error(tmp_path, monkeypatch):
    write_json(tmp_path / "a" / "r.json", make_report([]))
    write_json(tmp_path / "b" / "r.json", make_report([]))
    real = model.load_pair_info

    def flaky(src, prev):
        if str(src).endswith("a"):
            raise OSError("disk exploded")
        return real(src, prev)
    monkeypatch.setattr(model, "load_pair_info", flaky)
    rows = {r["name"]: r for r in portfolio.from_directory(tmp_path)}
    assert rows["a"]["status"] == "error" and rows["b"]["status"] == "ok"


# ---- M3 action / example ----------------------------------------------------------------

def test_action_default_is_opt_in_and_example_pins_placeholder():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    action = yaml.safe_load((root / "monitor" / "action.yml").read_text())
    assert action["inputs"]["github-issue"]["default"] == "false"
    ex = (root / "monitor" / "weekly-workflow.example.yml").read_text()
    assert "monitor@main" not in ex and "<TAG-OR-SHA>" in ex
    assert 'github-issue: "true"' in ex


# ---- M4 portfolio SSRF-ish urls ---------------------------------------------------------

def _cfg(tmp_path, site):
    p = tmp_path / "p.json"
    p.write_text(json.dumps({"sites": [site]}))
    return p


@pytest.mark.parametrize("url", [
    "http://localhost", "http://LOCALHOST:8080/x", "http://a.localhost", "http://127.0.0.1",
    "http://10.0.0.5", "http://192.168.1.1", "http://172.16.0.1", "http://169.254.169.254/latest",
    "http://0.0.0.0", "http://2130706433", "http://0x7f.0.0.1", "http://127.1",
    "http://metadata.google.internal", "http://x.internal", "http://printer.local",
    "http://100.64.0.1"])
def test_private_hosts_refused(tmp_path, url):
    with pytest.raises(portfolio.PortfolioError):
        portfolio.load_config(_cfg(tmp_path, {"name": "A", "url": url}))


def test_private_hosts_allowed_only_with_explicit_flag(tmp_path):
    c = portfolio.load_config(_cfg(tmp_path, {"name": "A", "url": "http://localhost:3000",
                                              "allowPrivate": True}))
    assert c.sites[0].url == "http://localhost:3000"
    with pytest.raises(portfolio.PortfolioError):
        portfolio.load_config(_cfg(tmp_path, {"name": "A", "url": "http://localhost",
                                              "allowPrivate": "yes"}))


def test_public_hosts_still_fine(tmp_path):
    portfolio.load_config(_cfg(tmp_path, {"name": "A", "url": "https://example.com/x"}))


# ---- M5 overall / min-drop ---------------------------------------------------------------

def test_overall_is_not_a_layer():
    d = delta.compute(previous_report(), current_report())
    assert "overall" not in d.score_changes and "overall" not in d.score_drops


def test_min_drop_controls_noise():
    prev = make_report([], layers=("seo",))
    cur = make_report([finding(severity="info", id="seo.i", gate="i")], layers=("seo",))
    cur["score"]["seo"] = 97
    assert delta.compute(prev, cur).has_regression               # default 1
    assert delta.compute(prev, cur, min_drop=3).has_regression
    assert not delta.compute(prev, cur, min_drop=4).has_regression
    assert delta.compute(prev, cur, min_drop=4).score_drops == {}


def test_cli_min_drop(tmp_path, capsys):
    d = tmp_path / ".omnirank" / "reports"
    prev = make_report([], layers=("seo",))
    cur = make_report([], layers=("seo",))
    cur["score"]["seo"] = 98
    write_json(d / "2026-11-22-audit.json", model.to_raw(prev))
    write_json(d / "2026-11-29-audit.json", model.to_raw(cur))
    assert main(["monitor", "--root", str(tmp_path), "--input", str(tmp_path)]) == 0
    assert "Regression detected" in capsys.readouterr().out
    main(["monitor", "--root", str(tmp_path), "--input", str(tmp_path), "--min-drop", "5"])
    assert "no regression" in capsys.readouterr().out.lower()


# ---- M6 directory mode transparency -------------------------------------------------------

def test_monitor_fails_when_newest_report_is_broken(tmp_path, capsys):
    d = tmp_path / ".omnirank" / "reports"
    write_json(d / "2026-11-22-audit.json", previous_report())
    write_json(d / "2026-11-29-audit.json", current_report())
    (d / "2026-12-06-audit.json").write_text("{broken")
    rc = main(["monitor", "--root", str(tmp_path), "--input", str(tmp_path)])
    err = capsys.readouterr()
    assert rc == 2 and "2026-12-06-audit.json" in err.err and "no regression" not in err.out.lower()


def test_report_warns_on_broken_newest_and_names_files(tmp_path, capsys):
    d = tmp_path / ".omnirank" / "reports"
    write_json(d / "2026-11-22-audit.json", previous_report())
    write_json(d / "2026-11-29-audit.json", current_report())
    (d / "2026-12-06-audit.json").write_text("{broken")
    rc = main(["report", "--root", str(tmp_path), "--input", str(tmp_path), "--out", "-",
               "--format", "md"])
    err = capsys.readouterr().err
    assert rc == 0 and "WARNING" in err and "2026-12-06-audit.json" in err
    assert "2026-11-29-audit.json" in err and "2026-11-22-audit.json" in err


def test_pair_info_lists_files(tmp_path):
    d = tmp_path / ".omnirank" / "reports"
    write_json(d / "2026-11-22-audit.json", previous_report())
    write_json(d / "2026-11-29-audit.json", current_report())
    info = model.load_pair_info(tmp_path, None)
    assert info.current_path.name == "2026-11-29-audit.json"
    assert info.previous_path.name == "2026-11-22-audit.json"
    assert not info.newest_broken and info.skipped == []


# ---- M7 former survivors -----------------------------------------------------------------

def test_csv_leading_whitespace_formula():
    assert render.csv_cell(" =cmd") == "' =cmd"
    assert render.csv_cell("\t=cmd") == "' =cmd"
    assert render.csv_cell("  +1").startswith("'")


def test_md_code_backtick_breakout():
    for text in ("a`b", "a``b", "``", "`", "x```y``z"):
        out = render.md_code(text)
        longest = max(len(m) for m in re.findall("`+", text))
        fence = re.match("`+", out).group()
        assert len(fence) == longest + 1 and out.endswith(fence)
        assert render.md_code("`a`").startswith("`` `a` ``")


def test_bidi_controls_stripped():
    assert model.clean("a" + chr(0x202E) + "b" + chr(0x2066) + "c" + chr(0x2069) + "d" + chr(0x202C) + "e") == "abcde"
    assert model.clean("বাংলা" + chr(0x200C) + "x") == "বাংলা" + chr(0x200C) + "x"


def test_posts_are_never_retried(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ghs_" + "r" * 36)
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(503, json={"message": "x"})
    c = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(Exception):  # noqa: B017
        notify.execute_github(notify.github_action("o/r", "T", "B"), http=c)
    assert len(calls) == 1
    calls.clear()
    with pytest.raises(Exception):  # noqa: B017
        notify.execute_slack(notify.slack_action(
            "https://hooks.slack.com/services/T/B/xxxxxxxx", "hi"), http=c)
    assert len(calls) == 1


def test_max_findings_cap(monkeypatch):
    raw = model.to_raw(make_report([finding(id=f"seo.{i}", gate=str(i)) for i in range(3)]))
    monkeypatch.setattr(model, "MAX_FINDINGS", 2)
    with pytest.raises(model.ReportError, match="more than 2"):
        model.validate(raw)


# ---- M8 CTA default constant ------------------------------------------------------------

def test_cta_default_flag_drives_cli(tmp_path, monkeypatch, capsys):
    d = tmp_path / ".omnirank" / "reports"
    write_json(d / "2026-11-29-audit.json", current_report())
    assert render.CTA_DEFAULT_ON is True
    monkeypatch.setattr(render, "CTA_DEFAULT_ON", False)
    main(["report", "--root", str(tmp_path), "--input", str(tmp_path), "--out", "-",
          "--format", "md"])
    assert "cal.com" not in capsys.readouterr().out


# ---- M9 validate before writing ----------------------------------------------------------

def test_invalid_repo_prevents_issue_body_file(tmp_path):
    d = tmp_path / ".omnirank" / "reports"
    write_json(d / "2026-11-22-audit.json", previous_report())
    write_json(d / "2026-11-29-audit.json", current_report())
    rc = main(["monitor", "--root", str(tmp_path), "--input", str(tmp_path), "--github-issue",
               "--repo", "../bad", "--issue-body", "body.md"])
    assert rc == 2 and not (tmp_path / "body.md").exists()


# ---- M10 md_text -----------------------------------------------------------------------------

def test_md_text_neutralises_refs_and_autolinks():
    out = render.md_text("fix #123 at https://evil.example/x and www.evil.example, a@b.co")
    assert "#123" not in out.replace("\\#123", "")
    assert "https://" not in out and "www." not in out and "@" not in out.replace("\\@", "")
