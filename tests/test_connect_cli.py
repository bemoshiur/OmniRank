"""`omnirank connect ...` and `omnirank doctor` end to end through cli.main (respx, temp HOME)."""
import io
import json
import os

import httpx
import pytest
import respx
from omnirank.cli import main
from omnirank.connect import secrets
from omnirank.connect.constants import (
    SITE_VERIFICATION_TOKEN_ENDPOINT,
    URL_INSPECTION_ENDPOINT,
    WEBMASTERS_BASE,
)


@pytest.fixture(autouse=True)
def _no_network():
    """Every request must be mocked: an unmocked one raises instead of leaving the machine."""
    with respx.mock(assert_all_called=False):
        yield

SITE = "https://example.com/"
ENC = "https%3A%2F%2Fexample.com%2F"
TOKEN = "ya29.a0AfB_byC3kLmN0pQrStUvWxYz-1234567890_abcdefghijKLMNOPQRS"
SITEMAP_URL = f"{WEBMASTERS_BASE}/sites/{ENC}/sitemaps/https%3A%2F%2Fexample.com%2Fsitemap.xml"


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
                "OMNIRANK_USE_KEYCHAIN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(root)
    monkeypatch.setattr("sys.stdin", Stdin())
    secrets.forget_secrets()
    # Any request a test did not mock fails instead of reaching the network, even if a
    # guard under test is broken (mutation testing hit this).
    with respx.mock(assert_all_called=False):
        yield {"root": root, "home": home}
    secrets.forget_secrets()


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setenv("OMNIRANK_GOOGLE_ACCESS_TOKEN", TOKEN)


def run(capsys, *argv):
    code = main(list(argv))
    out = capsys.readouterr()
    assert TOKEN not in out.out and TOKEN not in out.err
    return code, out.out, out.err


# --- offline commands --------------------------------------------------------------------------

@pytest.mark.parametrize("ctype", ["Article", "Product", "WebPage"])
def test_indexing_api_refused_for_normal_pages(env, capsys, ctype):
    code, _, err = run(capsys, "connect", "gsc", "indexing-api", "--content-type", ctype)
    assert code == 2
    assert "JobPosting" in err and "sitemap" in err


@pytest.mark.parametrize("ctype", ["JobPosting", "BroadcastEvent"])
def test_indexing_api_allowed_types_are_still_not_built(env, capsys, ctype):
    code, _, err = run(capsys, "connect", "gsc", "indexing-api", "--content-type", ctype)
    assert code == 2
    assert "not built" in err and "allowed" in err


def test_google_cloud_setup_prints_every_api_and_the_outside_repo_rule(env, capsys):
    code, out, _ = run(capsys, "connect", "google-cloud")
    assert code == 0
    for name in ("Search Console API", "Analytics Data API", "Analytics Admin API",
                 "PageSpeed Insights API", "Chrome UX Report API", "Desktop app",
                 "service account", "GOOGLE_APPLICATION_CREDENTIALS", "OUTSIDE"):
        assert name in out


def test_connect_without_credentials_names_the_sources(env, capsys):
    code, _, err = run(capsys, "connect", "gsc", "sites")
    assert code == 2
    assert "OMNIRANK_GOOGLE_ACCESS_TOKEN" in err and "connect gsc login" in err


def test_device_login_is_refused_for_search_console(env, capsys):
    cf = env["home"] / "client.json"
    cf.write_text(json.dumps({"installed": {"client_id": "x.apps", "client_secret": "s" * 12}}))
    code, _, err = run(capsys, "connect", "gsc", "login", "--client-file", str(cf), "--device")
    assert code == 2
    assert "device flow" in err


def test_logout_deletes_the_cache(env, capsys):
    cache = env["home"] / ".config" / "omnirank" / "google-oauth.json"
    cache.parent.mkdir(parents=True)
    cache.write_text("{}")
    code, out, _ = run(capsys, "connect", "gsc", "logout")
    assert code == 0 and not cache.exists()
    code, out, _ = run(capsys, "connect", "gsc", "logout")
    assert code == 0 and "no saved login" in out.lower()


# --- doctor ------------------------------------------------------------------------------------

def test_doctor_offline_without_credentials(env, capsys):
    code, out, _ = run(capsys, "doctor", "--json")
    assert code == 0
    data = json.loads(out)
    by = {c["check"]: c for c in data["checks"]}
    assert by["connector gsc (Search Console API)"]["status"] == "not checked"
    assert by["connector gsc (Search Console API)"]["detail"] == "no credentials"
    assert by["python"]["status"] == "ok"
    assert by["dependency httpx"]["status"] == "ok"
    assert by["config"]["status"] == "not checked"


@respx.mock
def test_doctor_with_offline_flag_makes_no_request(env, capsys, token):
    route = respx.get(url__regex=r".*").mock(return_value=httpx.Response(500))
    code, out, _ = run(capsys, "doctor", "--offline")
    assert code == 0
    assert not route.called
    assert "--offline" in out
    assert "credential env:OMNIRANK_GOOGLE_ACCESS_TOKEN" in out and "present" in out


@respx.mock
def test_doctor_online_calls_sites_list_only(env, capsys, token):
    route = respx.get(f"{WEBMASTERS_BASE}/sites").mock(return_value=httpx.Response(
        200, json={"siteEntry": [{"siteUrl": SITE, "permissionLevel": "siteOwner"}]}))
    code, out, _ = run(capsys, "doctor")
    assert code == 0
    assert route.call_count == 1
    assert "1 propert" in out and "ok" in out


@respx.mock
def test_doctor_reports_a_disabled_api_as_a_problem(env, capsys, token):
    respx.get(f"{WEBMASTERS_BASE}/sites").mock(return_value=httpx.Response(403, json={
        "error": {"code": 403, "status": "PERMISSION_DENIED", "message":
                  "Google Search Console API has not been used in project 123 before or it "
                  "is disabled. Enable it by visiting https://console.developers.google.com/"}}))
    code, out, _ = run(capsys, "doctor")
    assert code == 1
    assert "not enabled" in out


def test_doctor_invalid_config_is_a_problem(env, capsys):
    (env["root"] / "omnirank.config.json").write_text('{"site": {}}')
    code, out, _ = run(capsys, "doctor", "--json")
    assert code == 1
    by = {c["check"]: c for c in json.loads(out)["checks"]}
    assert by["config"]["status"] == "problem"


def test_doctor_flags_credentials_inside_the_project_without_values(env, capsys, monkeypatch):
    key = env["root"] / "sa.json"
    key.write_text(json.dumps({"type": "service_account", "private_key": "PRIVATEKEYMATERIAL"}))
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(key))
    code, out, _ = run(capsys, "doctor", "--offline")
    assert code == 1
    assert "inside the project" in out
    assert "PRIVATEKEYMATERIAL" not in out


def test_doctor_flags_an_insecure_token_cache(env, capsys):
    cache = env["home"] / ".config" / "omnirank" / "google-oauth.json"
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({"refresh_token": "1//0gAbCdEfGhIjKlMnOpQrStUv"}))
    os.chmod(cache, 0o644)
    code, out, _ = run(capsys, "doctor", "--offline")
    assert code == 1
    assert "chmod 600" in out
    assert "1//0gAbCdEfGhIjKlMnOpQrStUv" not in out


def test_doctor_flags_missing_gitignore_entry(env, capsys):
    (env["root"] / ".git").mkdir()          # a problem only in a git repo with a .gitignore
    (env["root"] / ".gitignore").write_text("node_modules/\n")
    code, out, _ = run(capsys, "doctor", "--offline")
    assert code == 1 and ".omnirank/" in out


# --- read commands ------------------------------------------------------------------------------

@respx.mock
def test_sites_lists_properties(env, capsys, token):
    respx.get(f"{WEBMASTERS_BASE}/sites").mock(return_value=httpx.Response(
        200, json={"siteEntry": [{"siteUrl": SITE, "permissionLevel": "siteOwner"}]}))
    code, out, _ = run(capsys, "connect", "gsc", "sites")
    assert code == 0 and SITE in out and "siteOwner" in out
    code, out, _ = run(capsys, "connect", "gsc", "sites", "--json")
    assert json.loads(out) == {"sites": [{"siteUrl": SITE, "permissionLevel": "siteOwner"}]}


@respx.mock
def test_query_json_round_trips_into_report(env, capsys, token, tmp_path):
    respx.post(f"{WEBMASTERS_BASE}/sites/{ENC}/searchAnalytics/query").mock(
        return_value=httpx.Response(200, json={"rows": [
            {"keys": ["বাংলা", "https://example.com/a"], "clicks": 1, "impressions": 100,
             "ctr": 0.01, "position": 12.0}]}))
    code, out, _ = run(capsys, "connect", "gsc", "query", "--site", SITE, "--start",
                       "2026-10-01", "--end", "2026-10-31", "--dimensions", "query", "page",
                       "--json")
    assert code == 0
    data = json.loads(out)
    assert data["dimensions"] == ["query", "page"]
    assert data["rows"][0]["keys"] == ["বাংলা", "https://example.com/a"]
    rows_file = tmp_path / "rows.json"
    rows_file.write_text(out, encoding="utf-8")
    code, out, _ = run(capsys, "connect", "gsc", "report", "--rows", str(rows_file), "--json")
    assert code == 0
    rep = json.loads(out)
    assert rep["striking_distance"][0]["query"] == "বাংলা"
    assert any("country" in n for n in rep["not_run"])


@respx.mock
def test_query_text_mode_prints_a_summary(env, capsys, token):
    respx.post(f"{WEBMASTERS_BASE}/sites/{ENC}/searchAnalytics/query").mock(
        return_value=httpx.Response(200, json={"rows": [
            {"keys": ["q"], "clicks": 3, "impressions": 30, "ctr": 0.1, "position": 2.0}]}))
    code, out, _ = run(capsys, "connect", "gsc", "query", "--site", SITE, "--start",
                       "2026-10-01", "--end", "2026-10-31")
    assert code == 0 and "1 row" in out and "q" in out


def test_query_bad_site_is_refused_before_auth(env, capsys):
    code, _, err = run(capsys, "connect", "gsc", "query", "--site", "https://example.com",
                       "--start", "2026-10-01", "--end", "2026-10-31")
    assert code == 2 and "trailing slash" in err


def test_report_rejects_a_hostile_rows_file(env, capsys, tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"dimensions": ["query"], "rows": "nope"}))
    code, _, err = run(capsys, "connect", "gsc", "report", "--rows", str(bad))
    assert code == 2 and "rows" in err
    bad.write_text("{not json")
    code, _, err = run(capsys, "connect", "gsc", "report", "--rows", str(bad))
    assert code == 2


@respx.mock
def test_api_error_echoing_the_token_is_redacted(env, capsys, token):
    respx.get(f"{WEBMASTERS_BASE}/sites").mock(return_value=httpx.Response(
        401, json={"error": {"message": f"bad Authorization: Bearer {TOKEN}"}}))
    code, _, err = run(capsys, "connect", "gsc", "sites")     # run() asserts no TOKEN
    assert code == 2 and "401" in err


# --- writes ------------------------------------------------------------------------------------

def submit(capsys, *extra):
    return run(capsys, "connect", "gsc", "sitemaps", "submit", "--site", SITE, "--sitemap",
               "https://example.com/sitemap.xml", *extra)


@respx.mock
def test_sitemap_submit_is_a_dry_run_by_default(env, capsys, token):
    route = respx.put(SITEMAP_URL).mock(return_value=httpx.Response(204))
    code, out, _ = submit(capsys)
    assert code == 0 and not route.called
    assert f"PUT {SITEMAP_URL}" in out and "Dry run" in out
    assert not (env["root"] / ".omnirank" / "connect-log.jsonl").exists()


@respx.mock
def test_sitemap_submit_send_on_non_tty_without_yes_refuses(env, capsys, token, monkeypatch):
    monkeypatch.setattr("sys.stdin", Stdin("y\n", tty=False))
    route = respx.put(SITEMAP_URL).mock(return_value=httpx.Response(204))
    code, _, err = submit(capsys, "--send")
    assert code == 2 and not route.called
    assert "not a terminal" in err


@respx.mock
def test_sitemap_submit_send_tty_y_sends_and_logs_without_secrets(env, capsys, token,
                                                                  monkeypatch):
    monkeypatch.setattr("sys.stdin", Stdin("y\n", tty=True))
    route = respx.put(SITEMAP_URL).mock(return_value=httpx.Response(204))
    code, _, _ = submit(capsys, "--send")
    assert code == 0 and route.call_count == 1
    assert route.calls[0].request.headers["Authorization"] == f"Bearer {TOKEN}"
    log = (env["root"] / ".omnirank" / "connect-log.jsonl").read_text()
    assert TOKEN not in log
    assert [json.loads(line)["outcome"] for line in log.splitlines()] == ["approved", "sent"]


@respx.mock
def test_sitemap_submit_send_tty_default_answer_declines(env, capsys, token, monkeypatch):
    monkeypatch.setattr("sys.stdin", Stdin("\n", tty=True))
    route = respx.put(SITEMAP_URL).mock(return_value=httpx.Response(204))
    code, _, _ = submit(capsys, "--send")
    assert code == 1 and not route.called


@respx.mock
def test_sitemap_delete_with_yes_sends_delete(env, capsys, token):
    route = respx.delete(SITEMAP_URL).mock(return_value=httpx.Response(204))
    code, out, _ = run(capsys, "connect", "gsc", "sitemaps", "delete", "--site", SITE,
                       "--sitemap", "https://example.com/sitemap.xml", "--send", "--yes")
    assert code == 0 and route.call_count == 1
    assert "DELETE" in out


def test_sitemap_outside_the_property_is_refused_before_auth(env, capsys):
    code, _, err = run(capsys, "connect", "gsc", "sitemaps", "submit", "--site", SITE,
                       "--sitemap", "https://evil.example/sitemap.xml", "--send", "--yes")
    assert code == 2 and "not under" in err


# --- inspection --------------------------------------------------------------------------------

@respx.mock
def test_inspect_counts_quota_and_stops_at_max(env, capsys, token, tmp_path):
    respx.post(URL_INSPECTION_ENDPOINT).mock(return_value=httpx.Response(200, json={
        "inspectionResult": {"indexStatusResult": {"verdict": "PASS",
                                                   "coverageState": "Submitted and indexed"}}}))
    urls = tmp_path / "urls.txt"
    urls.write_text("https://example.com/a\nhttps://example.com/b\n\nhttps://example.com/c\n")
    code, out, _ = run(capsys, "connect", "gsc", "inspect", "--site", SITE, "--urls-file",
                       str(urls), "--max", "2", "--json")
    assert code == 1
    data = json.loads(out)
    assert [r["url"] for r in data["results"]] == ["https://example.com/a",
                                                   "https://example.com/b"]
    assert data["not_inspected"] == ["https://example.com/c"]
    quota = json.loads((env["root"] / ".omnirank" / "connect-quota.json").read_text())
    assert quota["url-inspection"][SITE] == {"date": "2026-11-29", "count": 2}


# --- verification ------------------------------------------------------------------------------

@respx.mock
def test_verify_token_prints_instructions_and_never_claims_success(env, capsys, token):
    respx.post(SITE_VERIFICATION_TOKEN_ENDPOINT).mock(return_value=httpx.Response(
        200, json={"method": "META", "token": "abcDEF123_-"}))
    code, out, _ = run(capsys, "connect", "gsc", "verify-token", "--site", SITE,
                       "--method", "META")
    assert code == 0
    assert '<meta name="google-site-verification" content="abcDEF123_-" />' in out
    assert "NOT VERIFIED YET" in out


def test_existing_commands_still_parse(env, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["sweep", "--help"])
    assert exc.value.code == 0


def test_unexpected_errors_are_redacted_too(env, capsys, token, monkeypatch):
    from omnirank.connect import gsc as gsc_mod

    def boom(self):
        raise RuntimeError(f"boom with Authorization: Bearer {TOKEN}")

    monkeypatch.setattr(gsc_mod.GscClient, "list_sites", boom)
    code, _, err = run(capsys, "connect", "gsc", "sites")      # run() asserts no TOKEN
    assert code == 2 and "unexpected error (RuntimeError)" in err
