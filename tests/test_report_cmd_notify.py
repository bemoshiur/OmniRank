import json
import socket

import httpx
import pytest
from omnirank.connect import secrets as sec
from omnirank.connect.confirm import ActionLog, confirm_and_run
from omnirank.report_cmd import delta, files, notify, pdf

from tests._report_cmd_support import (
    HOSTILE,
    current_report,
    finding,
    make_report,
    previous_report,
)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network used")
    monkeypatch.setattr(socket.socket, "connect", boom)
    sec.forget_secrets()
    yield
    sec.forget_secrets()


# ---- the acceptance scenario: previous + current fixtures -> issue body, offline -----

def test_scheduled_run_simulation_produces_issue_body_offline():
    d = delta.compute(previous_report(), current_report())
    assert d.has_regression
    title = notify.issue_title(d)
    body = notify.issue_body(d)
    assert "regression" in title.lower() and "https://x.example" in title
    assert "seo.title.missing" in body                 # the new error
    assert "seo" in body and "-" in body               # the layer score drop
    assert "not evaluated" in body.lower()


def test_issue_body_regression_section_lists_only_error_and_warning():
    d = delta.compute(previous_report(), current_report())
    body = notify.issue_body(d)
    regress = body.split("## New regressions")[1].split("\n## ")[0]
    assert "seo.title.missing" in regress and "geo.facts.stale" not in regress


def test_no_regression_means_no_issue():
    d = delta.compute(current_report(), previous_report())
    assert not d.has_regression and notify.should_notify(d) is False
    assert notify.should_notify(delta.compute(None, current_report())) is False


def test_issue_body_is_inert_for_hostile_text():
    rep = make_report([finding(id="seo.x", observed="ping @octocat " + HOSTILE,
                               url="https://x.example/<img src=x onerror=1>")])
    d = delta.compute(make_report([]), rep)
    body = notify.issue_body(d)
    for ln in body.splitlines():
        for needle in ("@octocat", "<script>", "<img"):
            if needle in ln:
                assert ln[:ln.index(needle)].count("`") % 2 == 1, ln


def test_issue_body_is_capped(monkeypatch):
    monkeypatch.setattr(notify, "MAX_BODY", 2000)
    many = make_report([finding(id=f"seo.k{i}", gate=f"g{i}", url=f"https://x.example/{i}",
                                observed="o" * 1500) for i in range(400)])
    body = notify.issue_body(delta.compute(make_report([]), many))
    assert len(body) <= notify.MAX_BODY
    assert "truncated" in body


# ---- GitHub issue write ------------------------------------------------------------

@pytest.mark.parametrize("repo", ["bemoshiur/OmniRank", "a-b/c_d.e"])
def test_repo_valid(repo):
    assert notify.validate_repo(repo) == repo


@pytest.mark.parametrize("repo", ["", "a", "a/b/c", "../x/y", "a/..", "a b/c", "a/b?x=1",
                                  "a/b\n", "a/b#f", "x" * 101 + "/y", "a\\b/c", "a/b/"])
def test_repo_invalid(repo):
    with pytest.raises(notify.NotifyError):
        notify.validate_repo(repo)


def test_github_action_shape(monkeypatch):
    a = notify.github_action("o/r", "T", "B")
    assert (a.method, a.url) == ("POST", "https://api.github.com/repos/o/r/issues")
    assert a.body == {"title": "T", "body": "B"}
    assert a.connector == "github"


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)


def test_github_execute_uses_env_token_bearer_and_host_pin(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ghs_" + "a" * 36)
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(201, json={"number": 7, "html_url": "https://github.com/o/r/issues/7"})
    out = notify.execute_github(notify.github_action("o/r", "T", "B"), http=_client(handler))
    assert out["number"] == 7
    assert seen[0].headers["authorization"] == "Bearer ghs_" + "a" * 36
    assert seen[0].url.host == "api.github.com"


def test_github_missing_token_is_clear_error(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    with pytest.raises(notify.NotifyError, match="GITHUB_TOKEN"):
        notify.execute_github(notify.github_action("o/r", "T", "B"),
                              http=_client(lambda r: httpx.Response(500)))


def test_github_redirect_is_not_followed(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ghs_" + "b" * 36)
    calls = []

    def handler(req):
        calls.append(str(req.url))
        return httpx.Response(302, headers={"Location": "https://evil.example/x"})
    with pytest.raises(Exception):  # noqa: B017
        notify.execute_github(notify.github_action("o/r", "T", "B"), http=_client(handler))
    assert calls == ["https://api.github.com/repos/o/r/issues"]


def test_github_token_never_echoed(monkeypatch):
    tok = "ghs_" + "c" * 36
    monkeypatch.setenv("GITHUB_TOKEN", tok)
    sec.register_secret(tok)

    def handler(req):
        return httpx.Response(401, json={"message": f"bad credentials {tok}"})
    with pytest.raises(Exception) as ei:
        notify.execute_github(notify.github_action("o/r", "T", "B"), http=_client(handler))
    assert tok not in sec.redact(str(ei.value))


def test_github_and_slack_clients_refuse_any_other_host(monkeypatch):
    from omnirank.connect.confirm import WriteAction
    monkeypatch.setenv("GITHUB_TOKEN", "ghs_" + "d" * 36)
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(200, text="ok")
    for fn in (notify.execute_github, notify.execute_slack):
        action = WriteAction(connector="x", action="y", method="POST", summary="s",
                             url="https://evil.example/repos/o/r/issues", body={})
        with pytest.raises(Exception, match="not an allowed host"):
            fn(action, http=_client(handler))
    assert calls == []


# ---- Slack -------------------------------------------------------------------------

HOOK = "https://hooks.slack.com/services/T000/B000/" + "x" * 24


def test_webhook_valid():
    assert notify.validate_webhook(HOOK) == HOOK


@pytest.mark.parametrize("url", [
    "http://hooks.slack.com/services/T/B/x", "https://evil.example/services/T/B/x",
    "https://hooks.slack.com.evil.example/services/T/B/x",
    "https://evilhooks.slack.com/services/T/B/x",
    "https://user:pw@hooks.slack.com/services/T/B/x",
    "https://hooks.slack.com:8443/services/T/B/x", "https://hooks.slack.com/other/T/B/x",
    "https://hooks.slack.com/services/", "", "hooks.slack.com/services/T/B/x",
    "https://hooks.slack.com/services/T/B/x\n", "https://hooks.slack.com/services/T/B/x?y=1",
    "https://hooks.slack.com/services/T/B/x#f"])
def test_webhook_invalid(url):
    with pytest.raises(notify.NotifyError):
        notify.validate_webhook(url)


def test_slack_text_is_escaped_and_cannot_ping():
    rep = make_report([finding(id="seo.x", observed=HOSTILE, url="u<!channel>")])
    d = delta.compute(make_report([]), rep)
    text = notify.slack_text(d)
    assert "<!channel>" not in text and "<script>" not in text
    assert "&lt;" in text


def test_slack_webhook_is_masked_in_the_confirmation_display(monkeypatch):
    monkeypatch.setenv("OMNIRANK_SLACK_WEBHOOK", HOOK)
    a = notify.slack_action(notify.webhook_from_env(), "hi")
    assert HOOK not in a.render()
    assert "x" * 24 not in a.render()


def test_slack_execute_posts_json_without_following_redirects(monkeypatch):
    monkeypatch.setenv("OMNIRANK_SLACK_WEBHOOK", HOOK)
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, text="ok")
    out = notify.execute_slack(notify.slack_action(notify.webhook_from_env(), "hi"),
                               http=_client(handler))
    assert out == {"httpStatus": 200}
    assert json.loads(seen[0].content) == {"text": "hi"}
    assert "authorization" not in seen[0].headers


def test_slack_redirect_not_followed(monkeypatch):
    monkeypatch.setenv("OMNIRANK_SLACK_WEBHOOK", HOOK)
    calls = []

    def handler(req):
        calls.append(req.url.host)
        return httpx.Response(307, headers={"Location": "https://evil.example/"})
    with pytest.raises(Exception):  # noqa: B017
        notify.execute_slack(notify.slack_action(HOOK, "hi"), http=_client(handler))
    assert calls == ["hooks.slack.com"]


def test_missing_webhook_env(monkeypatch):
    monkeypatch.delenv("OMNIRANK_SLACK_WEBHOOK", raising=False)
    with pytest.raises(notify.NotifyError, match="OMNIRANK_SLACK_WEBHOOK"):
        notify.webhook_from_env()


# ---- confirm flow: dry run default, refusal in CI without --yes -----------------------

def test_dry_run_sends_nothing(tmp_path, capsys):
    called = []
    a = notify.github_action("o/r", "T", "B")
    rc = confirm_and_run(a, send=False, yes=False, log=ActionLog(tmp_path),
                         execute=lambda: called.append(1) or {})
    assert rc == 0 and called == []
    assert "Dry run" in capsys.readouterr().out


def test_send_without_yes_in_non_tty_refused(tmp_path):
    called = []
    a = notify.github_action("o/r", "T", "B")
    import io
    rc = confirm_and_run(a, send=True, yes=False, log=ActionLog(tmp_path),
                         execute=lambda: called.append(1) or {},
                         stdin=io.StringIO(""), isatty=lambda: False)
    assert rc == 2 and called == []


# ---- PDF ---------------------------------------------------------------------------

def test_pdf_no_converter_raises_with_guidance():
    with pytest.raises(pdf.PdfUnavailable) as ei:
        pdf.convert("/tmp/a.html", "/tmp/a.pdf", which=lambda n: None)
    assert "print" in str(ei.value).lower() and "weasyprint" in str(ei.value)


def test_pdf_uses_argv_list_never_a_shell(tmp_path):
    html = tmp_path / "a b; $(touch pwned).html"
    html.write_text("x")
    out = tmp_path / "o ut`id`.pdf"
    seen = {}

    def run(argv, **kw):
        seen["argv"], seen["kw"] = argv, kw
        out.write_bytes(b"%PDF")

        class R:
            returncode = 0
            stderr = b""
        return R()
    pdf.convert(html, out, which=lambda n: "/usr/bin/" + n if n == "weasyprint" else None,
                run=run)
    assert isinstance(seen["argv"], list) and all(isinstance(x, str) for x in seen["argv"])
    assert seen["argv"][0] == "/usr/bin/weasyprint"
    assert str(html.resolve()) in seen["argv"] and str(out.resolve()) in seen["argv"]
    assert not seen["kw"].get("shell")
    assert seen["kw"]["timeout"] > 0


def test_pdf_argv_rejects_option_lookalike_and_nul(tmp_path):
    with pytest.raises(pdf.PdfError):
        pdf.build_argv("/usr/bin/weasyprint", "/tmp/a\x00.html", "/tmp/o.pdf")
    argv = pdf.build_argv("/usr/bin/wkhtmltopdf", "-evil.html", "-o.pdf")
    assert all(not a.startswith("-evil") and a != "-o.pdf" for a in argv)   # made absolute


def test_pdf_failure_is_reported(tmp_path):
    html = tmp_path / "a.html"
    html.write_text("x")

    def run(argv, **kw):
        class R:
            returncode = 3
            stderr = b"boom \x1b[31m"
        return R()
    with pytest.raises(pdf.PdfError, match="exit 3"):
        pdf.convert(html, tmp_path / "o.pdf", which=lambda n: "/x/" + n, run=run)


# ---- safe writes -------------------------------------------------------------------

def test_write_confined_to_root(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    files.write_text(root, "out/r.html", "hi")
    assert (root / "out" / "r.html").read_text() == "hi"
    with pytest.raises(files.WriteRefused):
        files.write_text(root, "../escape.html", "x")
    with pytest.raises(files.WriteRefused):
        files.write_text(root, str(tmp_path / "abs.html"), "x")


def test_write_refuses_symlinks(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (tmp_path / "secret.txt").write_text("keep")
    (root / "link.html").symlink_to(tmp_path / "secret.txt")
    with pytest.raises(files.WriteRefused):
        files.write_text(root, "link.html", "x")
    (root / "d").symlink_to(tmp_path)
    with pytest.raises(files.WriteRefused):
        files.write_text(root, "d/new.html", "x")
    assert (tmp_path / "secret.txt").read_text() == "keep"


@pytest.mark.parametrize("name", [".env", ".env.local", "id_rsa", "server.pem", "a.key",
                                  "package-lock.json", "yarn.lock", "poetry.lock",
                                  "Cargo.lock", "pnpm-lock.yaml", "credentials.json"])
def test_write_denylist(tmp_path, name):
    with pytest.raises(files.WriteRefused):
        files.write_text(tmp_path, name, "x")
