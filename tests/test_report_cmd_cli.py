import json
import socket
from pathlib import Path

import httpx
import pytest
from omnirank.cli import main
from omnirank.config import ConfigError, load_config
from omnirank.connect import secrets as sec
from omnirank.report_cmd import notify, pdf, portfolio

from tests._report_cmd_support import (
    HOSTILE,
    current_report,
    hostile_report,
    make_report,
    previous_report,
    write_json,
)

HOOK = "https://hooks.slack.com/services/T000/B000/" + "x" * 24
TOKEN = "ghs_" + "q" * 36


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network used")
    monkeypatch.setattr(socket.socket, "connect", boom)
    for v in ("GITHUB_TOKEN", "GITHUB_REPOSITORY", "OMNIRANK_SLACK_WEBHOOK"):
        monkeypatch.delenv(v, raising=False)
    sec.forget_secrets()
    notify.HTTP_FACTORY = None
    yield
    notify.HTTP_FACTORY = None
    sec.forget_secrets()


def project(tmp_path, *, with_previous=True):
    d = tmp_path / ".omnirank" / "reports"
    if with_previous:
        write_json(d / "2026-11-22-audit.json", previous_report())
    write_json(d / "2026-11-29-audit.json", current_report())
    return tmp_path


def run(*argv):
    return main(list(argv))


# ---- report ------------------------------------------------------------------------

def test_report_html_default_output_path(tmp_path, capsys):
    root = project(tmp_path)
    rc = run("report", "--root", str(root), "--input", str(root))
    assert rc == 0
    out = root / ".omnirank" / "reports" / "2026-11-29-report.html"
    html = out.read_text()
    assert "Site readiness report" in html and "Want us to implement it?" in html
    assert "2026-11-29-report.html" in capsys.readouterr().out
    assert "seo.title.missing" in html and "Changes since the previous run" in html


def test_report_markdown_to_stdout(tmp_path, capsys):
    root = project(tmp_path)
    rc = run("report", "--root", str(root), "--input", str(root), "--format", "md",
             "--out", "-")
    assert rc == 0
    out = capsys.readouterr().out
    assert out.startswith("# Site readiness report")
    assert "Want us to implement it? → https://cal.com/ticonsys/meeting" in out


def test_report_no_cta_flag(tmp_path, capsys):
    root = project(tmp_path)
    run("report", "--root", str(root), "--input", str(root), "--format", "md", "--out", "-",
        "--no-cta")
    assert "cal.com" not in capsys.readouterr().out


def test_report_cta_off_via_config(tmp_path, capsys):
    root = project(tmp_path)
    (root / "omnirank.config.json").write_text(json.dumps(
        {"site": {"name": "A", "url": "https://x.example", "entityType": "Organization"},
         "report": {"cta": False}}))
    run("report", "--root", str(root), "--input", str(root), "--format", "md", "--out", "-")
    assert "cal.com" not in capsys.readouterr().out


def test_report_white_label_and_no_branding(tmp_path, capsys):
    root = project(tmp_path)
    run("report", "--root", str(root), "--input", str(root), "--format", "md", "--out", "-",
        "--white-label", "Acme Studio")
    out = capsys.readouterr().out
    assert "Acme Studio" in out and "OmniRank" not in out
    run("report", "--root", str(root), "--input", str(root), "--format", "md", "--out", "-",
        "--no-branding")
    assert "OmniRank" not in capsys.readouterr().out


def test_white_label_and_no_branding_conflict(tmp_path):
    with pytest.raises(SystemExit) as ei:
        run("report", "--white-label", "A", "--no-branding")
    assert ei.value.code == 2


@pytest.mark.parametrize("name", ["", "x" * 81, "bad\x1b[0mname", "line\nbreak"])
def test_white_label_validated(tmp_path, name, capsys):
    root = project(tmp_path)
    rc = run("report", "--root", str(root), "--input", str(root), "--out", "-",
             "--white-label", name)
    assert rc == 2


def test_report_csv_writes_findings_and_scores(tmp_path):
    root = project(tmp_path)
    rc = run("report", "--root", str(root), "--input", str(root), "--format", "csv",
             "--out", "looker/report.csv")
    assert rc == 0
    assert (root / "looker" / "report.csv").read_text().startswith("generated,site,layer")
    assert (root / "looker" / "report-scores.csv").read_text().startswith(
        "generated,site,layer,score")


def test_report_hostile_input_end_to_end(tmp_path):
    write_json(tmp_path / "r.json", hostile_report())
    rc = run("report", "--root", str(tmp_path), "--input", str(tmp_path / "r.json"),
             "--out", "o.html")
    assert rc == 0
    html = (tmp_path / "o.html").read_text()
    assert "<script>alert" not in html and "&lt;script&gt;" in html


def test_report_out_cannot_escape_root(tmp_path, capsys):
    root = project(tmp_path)
    rc = run("report", "--root", str(root), "--input", str(root), "--out", "../x.html")
    assert rc == 2 and not (tmp_path.parent / "x.html").exists()
    assert "outside" in capsys.readouterr().err


def test_report_bad_input_exit_2(tmp_path, capsys):
    rc = run("report", "--root", str(tmp_path), "--input", str(tmp_path / "missing.json"))
    assert rc == 2 and "omnirank:" in capsys.readouterr().err


def test_pdf_without_converter_exits_2_with_guidance(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(pdf.shutil, "which", lambda n: None)
    root = project(tmp_path)
    rc = run("report", "--root", str(root), "--input", str(root), "--format", "pdf")
    assert rc == 2
    assert "browser" in capsys.readouterr().err
    assert not list(root.rglob("*.pdf"))


def test_pdf_with_converter(tmp_path, monkeypatch, capsys):
    root = project(tmp_path)
    calls = []

    def fake_convert(html, out, **kw):
        calls.append((Path(html).read_text(), Path(out)))
        Path(out).write_bytes(b"%PDF")
        return "weasyprint"
    monkeypatch.setattr(pdf, "convert", fake_convert)
    rc = run("report", "--root", str(root), "--input", str(root), "--format", "pdf",
             "--out", "r.pdf")
    assert rc == 0 and (root / "r.pdf").read_bytes() == b"%PDF"
    assert "<!doctype html>" in calls[0][0]


# ---- monitor -----------------------------------------------------------------------

def test_monitor_no_previous_is_baseline(tmp_path, capsys):
    root = project(tmp_path, with_previous=False)
    assert run("monitor", "--root", str(root), "--input", str(root)) == 0
    assert "no previous" in capsys.readouterr().out.lower()


def test_monitor_no_regression(tmp_path, capsys):
    root = tmp_path
    d = root / ".omnirank" / "reports"
    write_json(d / "2026-11-22-audit.json", current_report())
    write_json(d / "2026-11-29-audit.json", previous_report())
    assert run("monitor", "--root", str(root), "--input", str(root)) == 0
    assert "no regression" in capsys.readouterr().out.lower()


def test_monitor_regression_prints_issue_body_offline(tmp_path, capsys):
    root = project(tmp_path)
    assert run("monitor", "--root", str(root), "--input", str(root)) == 0
    out = capsys.readouterr().out
    assert "Regression detected" in out and "seo.title.missing" in out


def test_monitor_fail_on_regression_exit_1(tmp_path):
    root = project(tmp_path)
    assert run("monitor", "--root", str(root), "--input", str(root),
               "--fail-on-regression") == 1


def test_monitor_issue_body_file_confined(tmp_path, capsys):
    root = project(tmp_path)
    assert run("monitor", "--root", str(root), "--input", str(root),
               "--issue-body", "out/body.md") == 0
    assert "seo.title.missing" in (root / "out" / "body.md").read_text()
    assert run("monitor", "--root", str(root), "--input", str(root),
               "--issue-body", "../body.md") == 2


def test_monitor_github_issue_dry_run_sends_nothing(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    root = project(tmp_path)
    calls = []
    notify.HTTP_FACTORY = lambda: httpx.Client(transport=httpx.MockTransport(
        lambda r: calls.append(r) or httpx.Response(201, json={})))
    assert run("monitor", "--root", str(root), "--input", str(root), "--github-issue") == 0
    out = capsys.readouterr().out
    assert "POST https://api.github.com/repos/o/r/issues" in out and "Dry run" in out
    assert calls == []
    assert not (root / ".omnirank" / "connect-log.jsonl").exists()


def test_monitor_send_non_tty_without_yes_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    root = project(tmp_path)
    calls = []
    notify.HTTP_FACTORY = lambda: httpx.Client(transport=httpx.MockTransport(
        lambda r: calls.append(r) or httpx.Response(201, json={})))
    rc = run("monitor", "--root", str(root), "--input", str(root), "--github-issue", "--send")
    assert rc == 2 and calls == []


def test_monitor_send_yes_opens_issue_and_logs_without_token(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    root = project(tmp_path)
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(201, json={"number": 3, "html_url": "https://github.com/o/r/issues/3"})
    notify.HTTP_FACTORY = lambda: httpx.Client(transport=httpx.MockTransport(handler))
    rc = run("monitor", "--root", str(root), "--input", str(root), "--github-issue",
             "--send", "--yes")
    assert rc == 0 and len(seen) == 1
    payload = json.loads(seen[0].content)
    assert "regression" in payload["title"].lower() and "seo.title.missing" in payload["body"]
    log = (root / ".omnirank" / "connect-log.jsonl").read_text()
    assert '"outcome": "approved"' in log and '"outcome": "sent"' in log
    assert TOKEN not in log and TOKEN not in capsys.readouterr().out


def test_monitor_slack_send_yes(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OMNIRANK_SLACK_WEBHOOK", HOOK)
    root = project(tmp_path)
    seen = []
    notify.HTTP_FACTORY = lambda: httpx.Client(transport=httpx.MockTransport(
        lambda r: seen.append(r) or httpx.Response(200, text="ok")))
    rc = run("monitor", "--root", str(root), "--input", str(root), "--slack", "--send",
             "--yes")
    assert rc == 0 and len(seen) == 1 and seen[0].url.host == "hooks.slack.com"
    out = capsys.readouterr()
    assert HOOK not in out.out and HOOK not in out.err
    assert HOOK not in (root / ".omnirank" / "connect-log.jsonl").read_text()


def test_monitor_no_regression_never_notifies(tmp_path, monkeypatch):
    monkeypatch.setenv("OMNIRANK_SLACK_WEBHOOK", HOOK)
    d = tmp_path / ".omnirank" / "reports"
    write_json(d / "2026-11-22-audit.json", current_report())
    write_json(d / "2026-11-29-audit.json", previous_report())
    notify.HTTP_FACTORY = lambda: pytest.fail("must not send")
    assert run("monitor", "--root", str(tmp_path), "--input", str(tmp_path), "--slack",
               "--send", "--yes") == 0


def test_monitor_bad_webhook_exit_2(tmp_path, monkeypatch):
    monkeypatch.setenv("OMNIRANK_SLACK_WEBHOOK", "https://evil.example/services/T/B/x")
    root = project(tmp_path)
    assert run("monitor", "--root", str(root), "--input", str(root), "--slack") == 2


def test_monitor_missing_repo_exit_2(tmp_path):
    root = project(tmp_path)
    assert run("monitor", "--root", str(root), "--input", str(root), "--github-issue") == 2


# ---- portfolio ---------------------------------------------------------------------

def test_portfolio_config_run_table_json_csv(tmp_path, monkeypatch, capsys):
    cfgp = tmp_path / "p.json"
    cfgp.write_text(json.dumps({"sites": [{"name": "A", "url": "https://a.example"},
                                          {"name": "B", "url": "https://b.example"}]}))
    monkeypatch.setattr(portfolio, "default_sweep",
                        lambda s, **kw: make_report([], site=s.url))
    assert run("portfolio", str(cfgp)) == 0
    assert "OVERALL" in capsys.readouterr().out
    assert run("portfolio", str(cfgp), "--format", "json") == 0
    assert json.loads(capsys.readouterr().out)["sites"][1]["name"] == "B"
    assert run("portfolio", str(cfgp), "--format", "csv") == 0
    assert capsys.readouterr().out.startswith("site,url,status")


def test_portfolio_directory_mode_offline(tmp_path, capsys):
    write_json(tmp_path / "s1" / "r1.json", previous_report())
    assert run("portfolio", str(tmp_path)) == 0
    assert "s1" in capsys.readouterr().out


def test_portfolio_fail_on_regression_flag(tmp_path, monkeypatch):
    cfgp = tmp_path / "p.json"
    cfgp.write_text(json.dumps({"sites": [{"name": "A", "url": "https://a.example"}]}))
    seq = iter([previous_report(), current_report()])
    monkeypatch.setattr(portfolio, "default_sweep", lambda s, **kw: next(seq))
    assert run("portfolio", str(cfgp), "--fail-on-regression") == 0      # baseline
    assert run("portfolio", str(cfgp), "--fail-on-regression") == 1      # regressed


def test_portfolio_bad_config_exit_2(tmp_path, capsys):
    p = tmp_path / "p.json"
    p.write_text("{}")
    assert run("portfolio", str(p)) == 2 and "omnirank:" in capsys.readouterr().err


def test_portfolio_hostile_names_safe_in_table(tmp_path, monkeypatch, capsys):
    cfgp = tmp_path / "p.json"
    cfgp.write_text(json.dumps({"sites": [{"name": HOSTILE, "url": "https://a.example"}]}))
    monkeypatch.setattr(portfolio, "default_sweep", lambda s, **kw: make_report([]))
    assert run("portfolio", str(cfgp)) == 0


# ---- config schema -----------------------------------------------------------------

def test_config_accepts_report_cta(tmp_path):
    base = {"site": {"name": "A", "url": "https://x.example", "entityType": "Organization"}}
    p = tmp_path / "c.json"
    p.write_text(json.dumps({**base, "report": {"cta": False}}))
    assert load_config(p).raw["report"]["cta"] is False
    for bad in ({"cta": "no"}, {"other": 1}):
        p.write_text(json.dumps({**base, "report": bad}))
        with pytest.raises(ConfigError):
            load_config(p)


def test_config_schema_copies_identical():
    root = Path(__file__).resolve().parents[1]
    a = (root / "schemas" / "omnirank.config.schema.json").read_bytes()
    b = (root / "scripts/py/omnirank/schemas/omnirank.config.schema.json").read_bytes()
    assert a == b
