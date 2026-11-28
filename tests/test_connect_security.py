"""Security-review follow-ups: redirects, OAuth state, quiet loopback handler, time budgets,
redaction layering, credential-path display, log-after-send failure, quota file safety,
`doctor --fix-gitignore`, GA/GTM verification guidance, argument bounds."""
import io
import json
import os
import threading

import httpx
import pytest
import respx
from omnirank.cli import main
from omnirank.connect import confirm, gsc, secrets
from omnirank.connect import google_auth as ga
from omnirank.connect.constants import TOKEN_ENDPOINT, URL_INSPECTION_ENDPOINT
from omnirank.connect.http import ApiClient, ApiError
from omnirank.connect.secrets import redact, redact_obj

TOKEN = "ya29.a0AfB_byC3kLmN0pQrStUvWxYz-1234567890_abcdefghijKLMNOPQRS"
SITE = "https://example.com/"


@pytest.fixture(autouse=True)
def _no_network():
    with respx.mock(assert_all_called=False):
        yield


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    for var in ("XDG_CONFIG_HOME", "OMNIRANK_CONFIG_DIR", "GOOGLE_APPLICATION_CREDENTIALS",
                "OMNIRANK_GOOGLE_ACCESS_TOKEN", "OMNIRANK_GOOGLE_OAUTH_CLIENT",
                "OMNIRANK_USE_KEYCHAIN"):
        monkeypatch.delenv(var, raising=False)
    secrets.forget_secrets()
    yield h
    secrets.forget_secrets()


# --- 1a: redirects are never followed ---------------------------------------------------------

@pytest.mark.parametrize("status", [301, 302, 307, 308])
@respx.mock
def test_redirect_to_another_host_is_not_followed(status):
    respx.get("https://api.example.test/v1/x").mock(return_value=httpx.Response(
        status, headers={"Location": "https://evil.example/steal"}))
    evil = respx.get(url__startswith="https://evil.example/").mock(
        return_value=httpx.Response(200, json={"ok": True}))
    client = ApiClient(lambda: TOKEN, sleep=lambda s: None, rng=lambda: 1.0, now=lambda: 0.0)
    with pytest.raises(ApiError) as exc:
        client.request("GET", "https://api.example.test/v1/x")
    assert exc.value.status == status
    assert not evil.called


# --- 1b: OAuth state must match exactly ---------------------------------------------------------

def _client_file(home):
    p = home / "client.json"
    p.write_text(json.dumps({"installed": {"client_id": "id.apps", "client_secret": "s" * 16}}))
    return p


@pytest.mark.parametrize("forge", [
    lambda st: {"code": ["c"], "state": [st[:-1]]},          # prefix of the real state
    lambda st: {"code": ["c"], "state": [st[:5]]},
    lambda st: {"code": ["c"], "state": [""]},               # empty
    lambda st: {"code": ["c"]},                               # missing
    lambda st: {"code": ["c"], "state": [st + "x"]},          # extension
])
@respx.mock
def test_state_prefix_empty_missing_or_extended_is_refused(home, tmp_path, forge):
    from urllib.parse import parse_qs, urlsplit
    project = tmp_path / "project"
    project.mkdir()
    route = respx.post(TOKEN_ENDPOINT).mock(return_value=httpx.Response(200, json={
        "access_token": TOKEN, "expires_in": 3600, "refresh_token": "1//0" + "a" * 30}))

    def receive(url, redirect):
        return forge(parse_qs(urlsplit(url).query)["state"][0])

    with pytest.raises(ga.AuthError, match="state"):
        ga.loopback_login(str(_client_file(home)), ["openid"], project_root=project,
                          receive=receive, out=io.StringIO())
    assert not route.called


# --- 1c + minor: the loopback handler is quiet and has a socket timeout --------------------------

def test_loopback_handler_never_logs_the_request_line(capsys):
    handler = object.__new__(ga._RedirectHandler)
    handler.client_address = ("127.0.0.1", 5555)
    handler.requestline = "GET /?code=4/0SECRETCODE&state=s HTTP/1.1"
    handler.log_message('"%s" %s %s', handler.requestline, "200", "-")
    handler.log_request(200)
    handler.log_error("bad %s", handler.requestline)
    assert "SECRETCODE" not in capsys.readouterr().err


def test_loopback_handler_has_a_socket_timeout():
    assert isinstance(ga._RedirectHandler.timeout, int | float)
    assert 0 < ga._RedirectHandler.timeout <= 30


def test_loopback_wait_enforces_the_deadline_with_a_fake_clock():
    clock = [0.0]
    calls = []

    def handle_request():
        calls.append(1)
        clock[0] += 50.0          # each handle_request() returns after a socket timeout

    with pytest.raises(ga.AuthError, match="timed out"):
        ga._wait_for_redirect(handle_request, lambda: None, now=lambda: clock[0],
                              deadline=300.0)
    assert len(calls) == 7       # 0,50,...,300 -> stops once now > deadline


# --- minor: total time budget across retries ----------------------------------------------------

@respx.mock
def test_total_retry_budget_aborts_instead_of_sleeping_past_it():
    respx.get("https://api.example.test/v1/x").mock(return_value=httpx.Response(503))
    sleeps = []
    client = ApiClient(lambda: TOKEN, sleep=sleeps.append, rng=lambda: 1.0, now=lambda: 0.0,
                       base_delay=10.0, max_delay=60.0, max_retries=5, max_total=15.0,
                       monotonic=lambda: sum(sleeps))
    with pytest.raises(ApiError, match="time budget"):
        client.request("GET", "https://api.example.test/v1/x")
    assert sleeps == [10.0]


@respx.mock
def test_retry_after_beyond_the_remaining_budget_aborts():
    respx.get("https://api.example.test/v1/x").mock(
        return_value=httpx.Response(429, headers={"Retry-After": "100"}))
    sleeps = []
    client = ApiClient(lambda: TOKEN, sleep=sleeps.append, rng=lambda: 1.0, now=lambda: 0.0,
                       max_total=60.0, max_retry_after=300.0, monotonic=lambda: 0.0)
    with pytest.raises(ApiError, match="time budget"):
        client.request("GET", "https://api.example.test/v1/x")
    assert sleeps == []


def test_default_total_budget_is_120_seconds():
    assert ApiClient(None).max_total == 120.0


# --- minor: URL Inspection never retries a 429 ----------------------------------------------------

@respx.mock
def test_inspection_stops_on_the_first_429_without_retrying(tmp_path):
    route = respx.post(URL_INSPECTION_ENDPOINT).mock(side_effect=[
        httpx.Response(429, json={"error": {"message": "quota"}}),
        httpx.Response(200, json={"inspectionResult": {}})])
    api = ApiClient(lambda: TOKEN, sleep=lambda s: None, rng=lambda: 1.0, now=lambda: 0.0,
                    max_retries=3)
    quota = gsc.InspectionQuota(tmp_path)
    res = gsc.inspect_batch(gsc.GscClient(api), SITE, ["https://example.com/a",
                                                       "https://example.com/b"],
                            quota=quota, max_urls=10)
    assert route.call_count == 1
    assert "429" in res.stopped_reason
    assert quota.used(SITE) == 1


# --- minor: redaction layering --------------------------------------------------------------------

@pytest.mark.parametrize("text, leaked", [
    ("{'access_token': 'pyreprSECRET1', 'x': 1}", "pyreprSECRET1"),
    ('{\\"refresh_token\\": \\"escapedSECRET2\\"}', "escapedSECRET2"),
    ("https://x/cb?access_token%3DurlencSECRET3&y=1", "urlencSECRET3"),
    ("q=%7B%22client_secret%22%3A%22urlencSECRET4%22%7D", "urlencSECRET4"),
    ("Authorization: Basic dXNlcjpwYXNzd29yZA==", "dXNlcjpwYXNzd29yZA=="),
    ("authorization: token ghp_tokenSECRET5", "ghp_tokenSECRET5"),
    ("Proxy-Authorization: Negotiate negSECRET6", "negSECRET6"),
    ("Cookie: SID=cookieSECRET7; HSID=x", "cookieSECRET7"),
    (("-----BEGIN RSA PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,ABCDEF"
      "\n\npemBODYsecret8+/=\n-----END RSA PRIVATE KEY-----\n"), "pemBODYsecret8"),
])
def test_layered_redaction(text, leaked):
    assert leaked not in redact(text)


def test_redact_obj_masks_header_names():
    out = redact_obj({"Authorization": "Bearer x", "proxy-authorization": "y",
                      "X-Goog-Api-Key": "z", "Cookie": "a=b", "accept": "json"})
    assert out == {"Authorization": "[REDACTED]", "proxy-authorization": "[REDACTED]",
                   "X-Goog-Api-Key": "[REDACTED]", "Cookie": "[REDACTED]", "accept": "json"}


# --- minor: GOOGLE_APPLICATION_CREDENTIALS that is not a path is never printed -------------------

@pytest.mark.parametrize("value", ['{"type": "service_account", "private_key": "PKSECRET"}',
                                   "token=PKSECRET", "some PKSECRET value"])
def test_non_path_application_credentials_value_is_never_printed(home, tmp_path, monkeypatch,
                                                                 capsys, value):
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", value)
    with pytest.raises(ga.AuthError) as exc:
        ga.resolve_token_source(["openid"], project_root=project)
    assert "PKSECRET" not in str(exc.value) and "<set, not a path>" in str(exc.value)
    items = ga.describe_credentials(project)
    assert "PKSECRET" not in json.dumps(items)
    assert "<set, not a path>" in json.dumps(items)


@pytest.mark.parametrize("value, shown", [("/home/u/key.json", True), ("~/key.json", True),
                                          ("C:\\keys\\k.json", True), ("relative.json", False)])
def test_display_path(value, shown):
    assert (ga.display_path(value) == value) is shown


# --- minor: the write was sent but the log append failed ------------------------------------------

def test_sent_but_log_append_failed_is_exit_1_and_unmistakable(tmp_path):
    class FlakyLog(confirm.ActionLog):
        def append(self, entry):
            if entry["outcome"] == "sent":
                raise confirm.ConfirmError("disk full")
            super().append(entry)

    out, err = io.StringIO(), io.StringIO()
    action = confirm.WriteAction(connector="gsc", action="x", method="PUT",
                                 url="https://x.test/", summary="s")
    code = confirm.confirm_and_run(action, send=True, yes=True, log=FlakyLog(tmp_path),
                                   execute=dict, out=out, err=err,
                                   stdin=io.StringIO(), isatty=lambda: False)
    assert code == 1
    assert "WRITE WAS SENT" in err.getvalue() and "log" in err.getvalue()


# --- minor: quota file writes are atomic and never follow symlinks --------------------------------

def test_quota_write_never_follows_a_planted_temp_symlink(tmp_path):
    (tmp_path / ".omnirank").mkdir()
    target = tmp_path / "victim.txt"
    target.write_text("keep")
    os.symlink(target, tmp_path / ".omnirank" / ".connect-quota.json.tmp")
    gsc.InspectionQuota(tmp_path).consume(SITE)
    assert target.read_text() == "keep"
    assert gsc.InspectionQuota(tmp_path).used(SITE) == 1


def test_quota_file_symlink_is_refused_on_consume(tmp_path):
    (tmp_path / ".omnirank").mkdir()
    target = tmp_path / "victim.json"
    target.write_text("{}")
    os.symlink(target, tmp_path / ".omnirank" / "connect-quota.json")
    with pytest.raises(gsc.GscError, match="symlink"):
        gsc.InspectionQuota(tmp_path).consume(SITE)
    assert target.read_text() == "{}"


def test_concurrent_consumes_are_not_lost(tmp_path):
    errors = []

    def worker():
        q = gsc.InspectionQuota(tmp_path)
        try:
            for _ in range(10):
                q.consume(SITE)
        except Exception as exc:  # noqa: BLE001 - surfaced by the assert below
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert gsc.InspectionQuota(tmp_path).used(SITE) == 80


# --- minor: argument bounds -------------------------------------------------------------------------

def test_max_rows_has_a_hard_cap():
    c = gsc.GscClient(ApiClient(lambda: TOKEN))
    with pytest.raises(gsc.GscError, match="max_rows"):
        c.query(SITE, "2026-10-01", "2026-10-31", ["query"], max_rows=gsc.MAX_ROWS_HARD + 1)


def test_negative_top_is_rejected(home, capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OMNIRANK_GOOGLE_ACCESS_TOKEN", TOKEN)
    code = main(["connect", "gsc", "query", "--site", SITE, "--start", "2026-10-01",
                 "--end", "2026-10-31", "--top", "-1"])
    assert code == 2 and "--top" in capsys.readouterr().err


# --- 2b: GA / GTM verification guidance (printed only) -----------------------------------------

@pytest.mark.parametrize("method, needle", [("ANALYTICS", "gtag.js"),
                                            ("TAG_MANAGER", "Publish")])
def test_ga_and_gtm_verification_is_guidance_only(home, capsys, monkeypatch, tmp_path, method,
                                                  needle):
    monkeypatch.chdir(tmp_path)
    code = main(["connect", "gsc", "verify-token", "--site", SITE, "--method", method])
    out = capsys.readouterr().out
    assert code == 0
    assert needle in out and "guidance" in out.lower()
    assert "cannot confirm" in out and "NOT VERIFIED YET" in out


def test_ga_gtm_refused_for_domain_properties(home, capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    code = main(["connect", "gsc", "verify-token", "--site", "sc-domain:example.com",
                 "--method", "ANALYTICS"])
    assert code == 2 and "Domain" in capsys.readouterr().err


# --- 2a: doctor --fix-gitignore and warnings ------------------------------------------------------

class Stdin(io.StringIO):
    def __init__(self, text="", tty=False):
        super().__init__(text)
        self._tty = tty

    def isatty(self):
        return self._tty


def _doctor(capsys, root, *extra):
    code = main(["doctor", "--root", str(root), "--offline", "--json", *extra])
    out = capsys.readouterr()
    return code, out.out, out.err


def _gi_check(out):
    data = json.loads(out[out.index("{"):]) if out.strip().startswith("{") else None
    return {c["check"]: c for c in data["checks"]}[".omnirank ignored by git"]


def test_missing_entry_without_git_repo_is_a_warning_not_a_failure(home, tmp_path, capsys):
    root = tmp_path / "p"
    root.mkdir()
    code, out, _ = _doctor(capsys, root)
    assert code == 0
    assert _gi_check(out)["status"] == "warning"


def test_missing_entry_in_a_git_repo_with_gitignore_is_a_problem(home, tmp_path, capsys):
    root = tmp_path / "p"
    (root / ".git").mkdir(parents=True)
    (root / ".gitignore").write_text("node_modules/\n")
    code, out, _ = _doctor(capsys, root)
    assert code == 1 and _gi_check(out)["status"] == "problem"


def test_fix_gitignore_non_tty_without_yes_refuses(home, tmp_path, capsys, monkeypatch):
    root = tmp_path / "p"
    (root / ".git").mkdir(parents=True)
    (root / ".gitignore").write_text("node_modules/\n")
    monkeypatch.setattr("sys.stdin", Stdin("y\n", tty=False))
    code = main(["doctor", "--root", str(root), "--offline", "--fix-gitignore"])
    cap = capsys.readouterr()
    assert code == 2 and "not a terminal" in cap.err
    assert (root / ".gitignore").read_text() == "node_modules/\n"
    assert "APPEND" in cap.out and ".omnirank/" in cap.out


def test_fix_gitignore_declined_changes_nothing(home, tmp_path, capsys, monkeypatch):
    root = tmp_path / "p"
    (root / ".git").mkdir(parents=True)
    (root / ".gitignore").write_text("node_modules/\n")
    monkeypatch.setattr("sys.stdin", Stdin("\n", tty=True))
    code = main(["doctor", "--root", str(root), "--offline", "--fix-gitignore"])
    capsys.readouterr()
    assert code == 1
    assert (root / ".gitignore").read_text() == "node_modules/\n"


@pytest.mark.parametrize("before, after", [
    ("node_modules/\n", "node_modules/\n.omnirank/\n"),
    ("node_modules/", "node_modules/\n.omnirank/\n"),
    ("node_modules/\r\n", "node_modules/\r\n.omnirank/\r\n"),
    ("a\r\nnode_modules/", "a\r\nnode_modules/\r\n.omnirank/\r\n"),
    ("", ".omnirank/\n"),
])
def test_fix_gitignore_yes_appends_one_line_and_logs(home, tmp_path, capsys, before, after):
    root = tmp_path / "p"
    (root / ".git").mkdir(parents=True)
    (root / ".gitignore").write_bytes(before.encode())
    code = main(["doctor", "--root", str(root), "--offline", "--fix-gitignore", "--yes"])
    capsys.readouterr()
    assert code == 0
    assert (root / ".gitignore").read_bytes() == after.encode()
    log = (root / ".omnirank" / "connect-log.jsonl").read_text().splitlines()
    assert [json.loads(line)["outcome"] for line in log] == ["approved", "sent"]
    assert json.loads(log[0])["connector"] == "doctor"


def test_fix_gitignore_when_already_present_does_nothing(home, tmp_path, capsys):
    root = tmp_path / "p"
    (root / ".git").mkdir(parents=True)
    (root / ".gitignore").write_text(".omnirank/\n")
    code = main(["doctor", "--root", str(root), "--offline", "--fix-gitignore", "--yes"])
    assert code == 0 and "already" in capsys.readouterr().out
    assert (root / ".gitignore").read_text() == ".omnirank/\n"


def test_fix_gitignore_refuses_a_symlinked_gitignore(home, tmp_path, capsys):
    root = tmp_path / "p"
    (root / ".git").mkdir(parents=True)
    victim = tmp_path / "victim"
    victim.write_text("x\n")
    os.symlink(victim, root / ".gitignore")
    code = main(["doctor", "--root", str(root), "--offline", "--fix-gitignore", "--yes"])
    assert code == 2 and "is a symlink; refusing" in capsys.readouterr().err
    assert victim.read_text() == "x\n"
