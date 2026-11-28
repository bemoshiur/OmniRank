"""`omnirank connect yandex|naver` and the Yandex doctor line, end to end through cli.main
(respx, temp HOME, no network, no real credentials)."""
import io
import json

import httpx
import pytest
import respx
from omnirank.cli import main
from omnirank.connect import secrets
from omnirank.connect.constants import YANDEX_BASE

TOKEN = "y0_AgAAAAAexampleTokenValue1234567890abcdef"
UID = 4242
HID = "https:example.com:443"
SM_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"


class Stdin(io.StringIO):
    def __init__(self, text="", tty=False):
        super().__init__(text)
        self._tty = tty

    def isatty(self):
        return self._tty


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    root = tmp_path / "project"
    root.mkdir()
    (root / ".gitignore").write_text(".omnirank/\n")
    monkeypatch.setenv("HOME", str(home))
    for var in ("XDG_CONFIG_HOME", "OMNIRANK_CONFIG_DIR", "GOOGLE_APPLICATION_CREDENTIALS",
                "OMNIRANK_GOOGLE_ACCESS_TOKEN", "OMNIRANK_GOOGLE_OAUTH_CLIENT",
                "OMNIRANK_USE_KEYCHAIN", "OMNIRANK_BING_API_KEY", "OMNIRANK_INDEXNOW_KEY",
                "OMNIRANK_YANDEX_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(root)
    monkeypatch.setattr("sys.stdin", Stdin())
    secrets.forget_secrets()
    with respx.mock(assert_all_called=False) as router:
        yield {"root": root, "rx": router}
    secrets.forget_secrets()


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setenv("OMNIRANK_YANDEX_TOKEN", TOKEN)


def run(capsys, *argv):
    code = main(list(argv))
    out = capsys.readouterr()
    assert TOKEN not in out.out and TOKEN not in out.err
    return code, out.out, out.err


def log_lines(root):
    path = root / ".omnirank" / "connect-log.jsonl"
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def mock_user(env):
    return env["rx"].get(f"{YANDEX_BASE}/user").mock(
        return_value=httpx.Response(200, json={"user_id": UID}))


# --- yandex reads -------------------------------------------------------------------------------

def test_yandex_without_token_exits_2_naming_the_variable(env, capsys):
    code, _, err = run(capsys, "connect", "yandex", "hosts")
    assert code == 2 and "OMNIRANK_YANDEX_TOKEN" in err


def test_yandex_hosts_looks_up_user_then_lists(env, token, capsys):
    mock_user(env)
    env["rx"].get(f"{YANDEX_BASE}/user/{UID}/hosts").mock(return_value=httpx.Response(
        200, json={"hosts": [{"host_id": HID, "ascii_host_url": "https://example.com/",
                              "verified": True}]}))
    code, out, _ = run(capsys, "connect", "yandex", "hosts")
    assert code == 0 and HID in out and "as listed by Yandex" in out


def test_yandex_user_id_flag_skips_the_lookup(env, token, capsys):
    user = mock_user(env)
    env["rx"].get(f"{YANDEX_BASE}/user/{UID}/hosts").mock(
        return_value=httpx.Response(200, json={"hosts": []}))
    code, out, _ = run(capsys, "connect", "yandex", "hosts", "--user-id", str(UID), "--json")
    assert code == 0 and json.loads(out) == {"hosts": [], "dropped": 0} and not user.called


def test_yandex_bad_user_id_and_host_id_are_usage_errors(env, token, capsys):
    assert run(capsys, "connect", "yandex", "hosts", "--user-id", "12a")[0] == 2
    assert run(capsys, "connect", "yandex", "summary", "--host-id", "nope")[0] == 2


def test_yandex_summary_json(env, token, capsys):
    mock_user(env)
    env["rx"].get(f"{YANDEX_BASE}/user/{UID}/hosts/{HID}/summary").mock(
        return_value=httpx.Response(200, json={"sqi": 10, "searchable_pages_count": 3,
                                               "excluded_pages_count": 1,
                                               "site_problems": {"FATAL": 2}}))
    code, out, _ = run(capsys, "connect", "yandex", "summary", "--host-id", HID, "--json")
    assert code == 0 and json.loads(out)["problems"] == {"FATAL": 2}


def test_yandex_sitemaps_truncated_exits_1(env, token, capsys):
    mock_user(env)
    env["rx"].get(f"{YANDEX_BASE}/user/{UID}/hosts/{HID}/user-added-sitemaps").mock(
        return_value=httpx.Response(200, json={"sitemaps": [
            {"sitemap_id": "same", "sitemap_url": "https://example.com/s.xml",
             "added_date": "d"}] * 100, "count": 500}))
    code, out, _ = run(capsys, "connect", "yandex", "sitemaps", "--host-id", HID)
    assert code == 1 and "TRUNCATED" in out


def test_yandex_verification_prints_instructions_and_state_without_claiming(env, token, capsys):
    mock_user(env)
    env["rx"].get(f"{YANDEX_BASE}/user/{UID}/hosts/{HID}/verification").mock(
        return_value=httpx.Response(200, json={
            "verification_uin": "b01288afe67b1595", "verification_state": "NONE",
            "applicable_verifiers": ["META_TAG", "DNS"]}))
    code, out, _ = run(capsys, "connect", "yandex", "verification", "--host-id", HID)
    assert code == 0
    assert 'content="b01288afe67b1595"' in out and "yandex_b01288afe67b1595.html" in out
    assert "Yandex reports verification state NONE" in out
    assert "does not verify anything" in out and "is verified" not in out.lower()


def test_yandex_api_error_exits_2_without_token(env, token, capsys):
    mock_user(env)
    env["rx"].get(f"{YANDEX_BASE}/user/{UID}/hosts").mock(return_value=httpx.Response(
        403, json={"error_code": "INVALID_USER_ID", "error_message": f"x {TOKEN}"}))
    code, _, err = run(capsys, "connect", "yandex", "hosts")
    assert code == 2 and "INVALID_USER_ID" in err


# --- yandex writes ------------------------------------------------------------------------------

def test_add_host_dry_run_sends_nothing_and_needs_no_token(env, capsys):
    code, out, _ = run(capsys, "connect", "yandex", "add-host", "--host-url",
                       "https://example.com/")
    assert code == 0 and "Dry run" in out and "<user-id>" in out
    assert '"host_url": "https://example.com"' in out and "does NOT verify" in out
    assert not env["rx"].calls and log_lines(env["root"]) == []


def test_add_host_send_yes_prints_exact_request_logs_before_sending(env, token, capsys):
    mock_user(env)
    post = env["rx"].post(f"{YANDEX_BASE}/user/{UID}/hosts").mock(
        return_value=httpx.Response(201, json={"host_id": HID}))
    code, out, _ = run(capsys, "connect", "yandex", "add-host", "--host-url",
                       "https://example.com", "--send", "--yes")
    assert code == 0 and f"POST {YANDEX_BASE}/user/{UID}/hosts" in out
    assert "<user-id>" not in out and HID in out
    assert json.loads(post.calls[0].request.content) == {"host_url": "https://example.com"}
    assert [e["outcome"] for e in log_lines(env["root"])] == ["approved", "sent"]


def test_write_non_tty_without_yes_is_refused(env, token, capsys):
    mock_user(env)
    post = env["rx"].post(f"{YANDEX_BASE}/user/{UID}/hosts").mock(
        return_value=httpx.Response(201, json={"host_id": HID}))
    code, _, err = run(capsys, "connect", "yandex", "add-host", "--host-url",
                       "https://example.com", "--send")
    assert code == 2 and "not a terminal" in err and not post.called
    assert [e["outcome"] for e in log_lines(env["root"])] == ["refused"]


def test_write_interactive_no_declines(env, token, capsys, monkeypatch):
    mock_user(env)
    post = env["rx"].post(f"{YANDEX_BASE}/user/{UID}/hosts").mock(
        return_value=httpx.Response(201, json={"host_id": HID}))
    monkeypatch.setattr("sys.stdin", Stdin("n\n", tty=True))
    code, out, _ = run(capsys, "connect", "yandex", "add-host", "--host-url",
                       "https://example.com", "--send")
    assert code == 1 and "Not sent" in out and not post.called
    assert [e["outcome"] for e in log_lines(env["root"])] == ["declined"]


def test_write_interactive_yes_sends(env, token, capsys, monkeypatch):
    mock_user(env)
    env["rx"].post(f"{YANDEX_BASE}/user/{UID}/hosts").mock(
        return_value=httpx.Response(201, json={"host_id": HID}))
    monkeypatch.setattr("sys.stdin", Stdin("y\n", tty=True))
    code, out, _ = run(capsys, "connect", "yandex", "add-host", "--host-url",
                       "https://example.com", "--send")
    assert code == 0 and "Sent." in out


def test_verify_send_posts_query_parameter_and_is_not_retried(env, token, capsys):
    mock_user(env)
    post = env["rx"].post(f"{YANDEX_BASE}/user/{UID}/hosts/{HID}/verification").mock(
        return_value=httpx.Response(503, json={"error_code": "X", "error_message": "down"}))
    code, out, _ = run(capsys, "connect", "yandex", "verify", "--host-id", HID, "--method",
                         "META_TAG", "--send", "--yes")
    assert code == 2 and post.call_count == 1
    assert "verification_type=META_TAG" in out and "cannot tell whether" in out
    assert [e["outcome"] for e in log_lines(env["root"])] == ["approved", "failed"]


def test_verify_rejects_unknown_method(env, token, capsys):
    with pytest.raises(SystemExit):
        main(["connect", "yandex", "verify", "--host-id", HID, "--method", "WHOIS"])
    capsys.readouterr()


def test_add_sitemap_off_host_is_refused_before_any_request(env, token, capsys):
    code, _, err = run(capsys, "connect", "yandex", "add-sitemap", "--host-id", HID,
                       "--sitemap", "https://evil.example/s.xml", "--send", "--yes")
    assert code == 2 and "nothing was sent" in err and not env["rx"].calls


def test_add_sitemap_send(env, token, capsys):
    mock_user(env)
    post = env["rx"].post(f"{YANDEX_BASE}/user/{UID}/hosts/{HID}/user-added-sitemaps").mock(
        return_value=httpx.Response(201, json={"sitemap_id": "c7-fe:80-c0"}))
    code, out, _ = run(capsys, "connect", "yandex", "add-sitemap", "--host-id", HID,
                       "--sitemap", "https://example.com/sitemap.xml", "--send", "--yes")
    assert code == 0 and "c7-fe:80-c0" in out
    assert json.loads(post.calls[0].request.content) == {
        "url": "https://example.com/sitemap.xml"}


def test_action_log_never_holds_the_token(env, token, capsys):
    mock_user(env)
    env["rx"].post(f"{YANDEX_BASE}/user/{UID}/hosts").mock(
        return_value=httpx.Response(201, json={"host_id": HID}))
    run(capsys, "connect", "yandex", "add-host", "--host-url", "https://example.com",
        "--send", "--yes")
    assert TOKEN not in (env["root"] / ".omnirank" / "connect-log.jsonl").read_text()


# --- naver --------------------------------------------------------------------------------------

def test_naver_checklist_text_and_no_network(env, capsys):
    code, out, _ = run(capsys, "connect", "naver", "checklist", "--site", "https://example.com")
    assert code == 0 and "naver-site-verification" in out and "UNVERIFIED" in out
    assert not env["rx"].calls


def test_naver_checklist_json_and_bad_site(env, capsys):
    code, out, _ = run(capsys, "connect", "naver", "checklist", "--json")
    assert code == 0 and json.loads(out)["steps"][0]["id"] == "console"
    assert run(capsys, "connect", "naver", "checklist", "--site", "ftp://x")[0] == 2


def test_naver_check_clean_site_exits_0(env, capsys):
    root = env["root"]
    (root / "sitemap.xml").write_text(
        f'<urlset xmlns="{SM_NS}"><url><loc>https://a.com/</loc></url></urlset>')
    (root / "robots.txt").write_text("User-agent: *\nAllow: /\nSitemap: https://a.com/sitemap.xml\n")
    (root / "index.html").write_text(
        '<html lang="ko"><head><link rel="alternate" type="application/rss+xml" href="/rss.xml">'
        "</head><body>안녕하세요 নমস্কার</body></html>", encoding="utf-8")
    code, out, _ = run(capsys, "connect", "naver", "check")
    assert code == 0 and "allows '/'" in out and "does not call any Naver service" in out
    assert not env["rx"].calls


def test_naver_check_problem_exits_1_json(env, capsys):
    (env["root"] / "robots.txt").write_text("User-agent: Yeti\nDisallow: /\n")
    code, out, _ = run(capsys, "connect", "naver", "check", "--json")
    data = json.loads(out)
    ids = {f["id"] for f in data["findings"]}
    assert code == 1 and {"naver.sitemap.missing", "naver.robots.blocks"} <= ids


def test_naver_check_missing_explicit_file_exits_2(env, capsys):
    code, _, err = run(capsys, "connect", "naver", "check", "--sitemap", "nope.xml")
    assert code == 2 and "does not exist" in err and "unexpected error" not in err


# --- doctor -------------------------------------------------------------------------------------

def test_doctor_reports_yandex_token_presence_only(env, monkeypatch, capsys):
    _, out, _ = run(capsys, "doctor", "--offline", "--json")
    rows = {c["check"]: c for c in json.loads(out)["checks"]}
    assert rows["credential env:OMNIRANK_YANDEX_TOKEN"]["status"] == "absent"
    monkeypatch.setenv("OMNIRANK_YANDEX_TOKEN", TOKEN)
    _, out, _ = run(capsys, "doctor", "--offline", "--json")
    rows = {c["check"]: c for c in json.loads(out)["checks"]}
    row = rows["credential env:OMNIRANK_YANDEX_TOKEN"]
    assert row["status"] == "present" and "value not shown" in row["detail"]
    assert not env["rx"].calls
