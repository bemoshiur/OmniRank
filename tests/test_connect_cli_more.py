"""`omnirank connect ga4|bing|indexnow` and the extended `doctor`, end to end through cli.main
(respx, temp HOME, no network, no real credentials)."""
import io
import json
import os
import subprocess

import httpx
import pytest
import respx
from omnirank.cli import main
from omnirank.connect import secrets
from omnirank.connect.constants import (
    BING_BASE,
    GA4_ADMIN_BASE,
    GA4_DATA_BASE,
    INDEXNOW_ENDPOINT,
)

TOKEN = "ya29.a0AfB_byC3kLmN0pQrStUvWxYz-1234567890_abcdefghijKLMNOPQRS"
BING_KEY = "fedcba9876543210fedcba9876543210"
IX_KEY = "0123456789abcdef0123456789abcdef"
ID = "G-ABCDE12345"
SITE = "https://example.com/"
LOADER = f'<script async src="https://www.googletagmanager.com/gtag/js?id={ID}"></script>'
CLEAN = ("<html><head><script>window.dataLayer=window.dataLayer||[];function gtag()"
         "{dataLayer.push(arguments);}gtag('consent','default',{'analytics_storage':'denied'});"
         f"</script>{LOADER}<script>gtag('js', new Date());gtag('config','{ID}');</script>"
         "</head><body>নমস্কার</body></html>")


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
                "OMNIRANK_USE_KEYCHAIN", "OMNIRANK_BING_API_KEY", "OMNIRANK_INDEXNOW_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(root)
    monkeypatch.setattr("sys.stdin", Stdin())
    secrets.forget_secrets()
    with respx.mock(assert_all_called=False) as router:
        yield {"root": root, "home": home, "rx": router}
    secrets.forget_secrets()


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setenv("OMNIRANK_GOOGLE_ACCESS_TOKEN", TOKEN)


@pytest.fixture
def bing_key(monkeypatch):
    monkeypatch.setenv("OMNIRANK_BING_API_KEY", BING_KEY)


def run(capsys, *argv):
    code = main(list(argv))
    out = capsys.readouterr()
    for secret in (TOKEN, BING_KEY):
        assert secret not in out.out and secret not in out.err
    return code, out.out, out.err


def log_lines(root):
    path = root / ".omnirank" / "connect-log.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


# --- ga4 ----------------------------------------------------------------------------------------

def test_ga4_tags_clean_site_exits_0_and_says_findings_only(env, capsys):
    (env["root"] / "index.html").write_text(CLEAN, encoding="utf-8")
    code, out, _ = run(capsys, "connect", "ga4", "tags")
    assert code == 0
    assert "does not measure" in out and "1 file" in out


def test_ga4_tags_duplicate_exits_1_with_evidence(env, capsys):
    (env["root"] / "index.html").write_text(CLEAN.replace(LOADER, LOADER * 2), encoding="utf-8")
    code, out, _ = run(capsys, "connect", "ga4", "tags", "--json")
    assert code == 1
    data = json.loads(out)
    dup = [f for f in data["findings"] if f["id"] == "ga4.tag.duplicate"]
    assert dup and dup[0]["path"] == "index.html" and dup[0]["evidence"] == "[guideline]"


def test_ga4_tags_bad_expect_id_is_a_usage_error(env, capsys):
    (env["root"] / "index.html").write_text(CLEAN, encoding="utf-8")
    code, _, err = run(capsys, "connect", "ga4", "tags", "--expect-id", "UA-1-1")
    assert code == 2 and "measurement ID" in err


def test_ga4_report_needs_credentials(env, capsys):
    code, _, err = run(capsys, "connect", "ga4", "report", "--property", "123", "--start",
                       "2026-11-01", "--end", "2026-11-28", "--preset", "channels")
    assert code == 2 and "no Google credentials" in err


def test_ga4_report_channels(env, capsys, token):
    route = env["rx"].post(f"{GA4_DATA_BASE}/properties/123:runReport").mock(
        return_value=httpx.Response(200, json={
            "dimensionHeaders": [{"name": "sessionDefaultChannelGroup"}],
            "metricHeaders": [{"name": m} for m in ("sessions", "engagedSessions",
                                                     "keyEvents")],
            "rows": [{"dimensionValues": [{"value": "Organic Search"}],
                      "metricValues": [{"value": "10"}, {"value": "7"}, {"value": "1"}]}],
            "rowCount": 1}))
    code, out, _ = run(capsys, "connect", "ga4", "report", "--property", "123", "--start",
                       "2026-11-01", "--end", "2026-11-28", "--preset", "channels")
    assert code == 0 and "Organic Search" in out and "sessions 10" in out
    assert route.calls[0].request.headers["Authorization"] == f"Bearer {TOKEN}"


def test_ga4_ai_referrals_are_reported_as_a_lower_bound(env, capsys, token):
    env["rx"].post(f"{GA4_DATA_BASE}/properties/123:runReport").mock(
        return_value=httpx.Response(200, json={
            "rows": [{"dimensionValues": [{"value": "chatgpt.com"}],
                      "metricValues": [{"value": "4"}, {"value": "3"}, {"value": "0"}]}],
            "rowCount": 1}))
    code, out, _ = run(capsys, "connect", "ga4", "report", "--property", "123", "--start",
                       "2026-11-01", "--end", "2026-11-28", "--preset", "ai-referrals")
    assert code == 0
    assert "at least 4" in out and "LOWER BOUND" in out and "referrer" in out


def test_ga4_streams_json(env, capsys, token):
    env["rx"].get(f"{GA4_ADMIN_BASE}/properties/123/dataStreams").mock(
        return_value=httpx.Response(200, json={"dataStreams": [
            {"name": "properties/123/dataStreams/1", "type": "WEB_DATA_STREAM",
             "webStreamData": {"measurementId": ID}}]}))
    code, out, _ = run(capsys, "connect", "ga4", "streams", "--property", "123", "--json")
    assert code == 0 and json.loads(out)["dataStreams"][0]["measurementId"] == ID


def test_ga4_search_console_link_is_guidance_only(env, capsys, token):
    route = env["rx"].route().mock(return_value=httpx.Response(200, json={}))
    code, out, _ = run(capsys, "connect", "ga4", "search-console-link", "--property", "123")
    assert code == 0 and "Product links" in out and not route.called


def test_ga4_bad_property_is_refused_before_auth(env, capsys):
    code, _, err = run(capsys, "connect", "ga4", "streams", "--property", "G-ABCDE12345")
    assert code == 2 and "property ID" in err


# --- bing ---------------------------------------------------------------------------------------

def test_bing_without_key_names_the_variable(env, capsys):
    code, _, err = run(capsys, "connect", "bing", "sites")
    assert code == 2 and "OMNIRANK_BING_API_KEY" in err


def test_bing_sites(env, capsys, bing_key):
    route = env["rx"].get(f"{BING_BASE}/GetUserSites").mock(return_value=httpx.Response(
        200, json={"d": [{"Url": SITE, "IsVerified": True}]}))
    code, out, _ = run(capsys, "connect", "bing", "sites")
    assert code == 0 and SITE in out
    assert route.calls[0].request.url.params["apikey"] == BING_KEY


def test_bing_error_echoing_the_key_is_redacted(env, capsys, bing_key):
    env["rx"].get(f"{BING_BASE}/GetCrawlIssues").mock(return_value=httpx.Response(
        400, json={"ErrorCode": 3, "Message": f"bad key {BING_KEY} in ?apikey={BING_KEY}"}))
    code, _, err = run(capsys, "connect", "bing", "crawl-issues", "--site", SITE)
    assert code == 2 and "[REDACTED]" in err


def test_bing_submit_urls_dry_run_sends_nothing_and_needs_no_key(env, capsys):
    route = env["rx"].route().mock(return_value=httpx.Response(200, json={"d": None}))
    code, out, _ = run(capsys, "connect", "bing", "submit-urls", "--site", SITE,
                       "--url", "https://example.com/a")
    assert code == 0 and "Dry run" in out and "SubmitUrlbatch" in out
    assert not route.called and log_lines(env["root"]) == []


def test_bing_submit_urls_refuses_on_non_tty_without_yes(env, capsys, bing_key):
    env["rx"].get(f"{BING_BASE}/GetUrlSubmissionQuota").mock(return_value=httpx.Response(
        200, json={"d": {"DailyQuota": 10, "MonthlyQuota": 100}}))
    submit = env["rx"].post(f"{BING_BASE}/SubmitUrlbatch").mock(
        return_value=httpx.Response(200, json={"d": None}))
    code, _, err = run(capsys, "connect", "bing", "submit-urls", "--site", SITE,
                       "--url", "https://example.com/a", "--send")
    assert code == 2 and "not a terminal" in err and not submit.called
    assert log_lines(env["root"])[-1]["outcome"] == "refused"


def test_bing_submit_urls_over_quota_sends_nothing(env, capsys, bing_key):
    env["rx"].get(f"{BING_BASE}/GetUrlSubmissionQuota").mock(return_value=httpx.Response(
        200, json={"d": {"DailyQuota": 1, "MonthlyQuota": 100}}))
    submit = env["rx"].post(f"{BING_BASE}/SubmitUrlbatch").mock(
        return_value=httpx.Response(200, json={"d": None}))
    code, _, err = run(capsys, "connect", "bing", "submit-urls", "--site", SITE,
                       "--url", "https://example.com/a", "--url", "https://example.com/b",
                       "--send", "--yes")
    assert code == 2 and "quota" in err and not submit.called


def test_bing_submit_urls_within_quota_is_logged_before_and_after(env, capsys, bing_key):
    env["rx"].get(f"{BING_BASE}/GetUrlSubmissionQuota").mock(return_value=httpx.Response(
        200, json={"d": {"DailyQuota": 10, "MonthlyQuota": 100}}))
    submit = env["rx"].post(f"{BING_BASE}/SubmitUrlbatch").mock(
        return_value=httpx.Response(200, json={"d": None}))
    code, out, _ = run(capsys, "connect", "bing", "submit-urls", "--site", SITE,
                       "--url", "https://example.com/a", "--send", "--yes")
    assert code == 0 and submit.called and "Sent." in out
    lines = log_lines(env["root"])
    assert [entry["outcome"] for entry in lines] == ["approved", "sent"]
    raw = (env["root"] / ".omnirank" / "connect-log.jsonl").read_text()
    assert BING_KEY not in raw


def test_bing_submit_sitemap_tty_yes(env, capsys, bing_key, monkeypatch):
    monkeypatch.setattr("sys.stdin", Stdin("y\n", tty=True))
    submit = env["rx"].post(f"{BING_BASE}/SubmitFeed").mock(
        return_value=httpx.Response(200, json={"d": None}))
    code, out, _ = run(capsys, "connect", "bing", "submit-sitemap", "--site", SITE,
                       "--sitemap", "https://example.com/sitemap.xml", "--send")
    assert code == 0 and submit.called and "[y/N]" in out


def test_bing_import_gsc_is_guidance(env, capsys):
    code, out, _ = run(capsys, "connect", "bing", "import-gsc")
    assert code == 0 and "Search Console" in out


# --- indexnow -----------------------------------------------------------------------------------

def test_indexnow_key_prints_a_new_key_and_the_google_note(env, capsys):
    code, out, _ = run(capsys, "connect", "indexnow", "key")
    assert code == 0 and "Google does not use IndexNow" in out
    import re
    assert re.search(r"\b[0-9a-f]{32}\b", out)


def test_indexnow_key_file_is_a_dry_run_by_default(env, capsys):
    (env["root"] / "public").mkdir()
    code, out, _ = run(capsys, "connect", "indexnow", "key-file", "--key", IX_KEY,
                       "--dir", "public")
    assert code == 0 and "Dry run" in out
    assert not (env["root"] / "public" / f"{IX_KEY}.txt").exists()


def test_indexnow_key_file_send_yes_writes_and_logs(env, capsys):
    (env["root"] / "public").mkdir()
    code, _, _ = run(capsys, "connect", "indexnow", "key-file", "--key", IX_KEY,
                     "--dir", "public", "--send", "--yes")
    assert code == 0
    assert (env["root"] / "public" / f"{IX_KEY}.txt").read_text() == IX_KEY
    assert [e["outcome"] for e in log_lines(env["root"])] == ["approved", "sent"]


def test_indexnow_key_file_send_on_non_tty_refuses(env, capsys):
    code, _, _err = run(capsys, "connect", "indexnow", "key-file", "--key", IX_KEY, "--send")
    assert code == 2 and not (env["root"] / f"{IX_KEY}.txt").exists()


def test_indexnow_key_file_outside_root_is_refused(env, capsys):
    code, _, err = run(capsys, "connect", "indexnow", "key-file", "--key", IX_KEY,
                       "--dir", "../elsewhere", "--send", "--yes")
    assert code == 2 and "refused" in err


def test_indexnow_submit_dry_run(env, capsys):
    route = env["rx"].route().mock(return_value=httpx.Response(200))
    code, out, _ = run(capsys, "connect", "indexnow", "submit", "--host", "example.com",
                       "--key", IX_KEY, "--url", "https://example.com/a")
    assert code == 0 and "Dry run" in out and "Google does not use IndexNow" in out
    assert '"urlList"' in out and not route.called


def test_indexnow_submit_send_yes_posts_and_logs(env, capsys, monkeypatch):
    monkeypatch.setenv("OMNIRANK_INDEXNOW_KEY", IX_KEY)
    route = env["rx"].post(INDEXNOW_ENDPOINT).mock(return_value=httpx.Response(200))
    code, _, _ = run(capsys, "connect", "indexnow", "submit", "--host", "example.com",
                     "--url", "https://example.com/a", "--send", "--yes")
    assert code == 0
    assert json.loads(route.calls[0].request.content)["urlList"] == ["https://example.com/a"]
    assert [e["outcome"] for e in log_lines(env["root"])] == ["approved", "sent"]


def test_indexnow_submit_over_the_cap_is_refused(env, capsys, tmp_path):
    urls = tmp_path / "urls.txt"
    urls.write_text("\n".join(f"https://example.com/p{i}" for i in range(101)))
    route = env["rx"].route().mock(return_value=httpx.Response(200))
    code, _, err = run(capsys, "connect", "indexnow", "submit", "--host", "example.com",
                       "--key", IX_KEY, "--urls-file", str(urls), "--send", "--yes")
    assert code == 2 and "--all-confirmed" in err and not route.called


def test_indexnow_submit_chunks_with_all_confirmed(env, capsys, tmp_path):
    urls = tmp_path / "urls.txt"
    urls.write_text("\n".join(f"https://example.com/p{i}" for i in range(10_001)))
    route = env["rx"].post(INDEXNOW_ENDPOINT).mock(return_value=httpx.Response(202))
    code, _, _ = run(capsys, "connect", "indexnow", "submit", "--host", "example.com",
                     "--key", IX_KEY, "--urls-file", str(urls), "--all-confirmed",
                     "--send", "--yes")
    assert code == 0 and route.call_count == 2
    sizes = [len(json.loads(c.request.content)["urlList"]) for c in route.calls]
    assert sizes == [10_000, 1]


def test_indexnow_submit_refuses_off_host_urls(env, capsys):
    code, _, err = run(capsys, "connect", "indexnow", "submit", "--host", "example.com",
                       "--key", IX_KEY, "--url", "https://evil.test/a")
    assert code == 2 and "not on example.com" in err


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
                        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull})


def test_indexnow_submit_changed_since_maps_and_lists_skips(env, capsys):
    root = env["root"]
    (root / "index.html").write_text("<h1>home</h1>")
    (root / "about").mkdir()
    (root / "about" / "index.html").write_text("<h1>about</h1>")
    (root / "sitemap.xml").write_text(
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        "<url><loc>https://example.com/</loc></url>"
        "<url><loc>https://example.com/about/</loc></url></urlset>")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "1")
    (root / "about" / "index.html").write_text("<h1>about 2</h1>")
    (root / "notes.md").write_text("x")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "2")
    code, out, _ = run(capsys, "connect", "indexnow", "submit", "--host", "example.com",
                       "--key", IX_KEY, "--changed-since", "HEAD~1", "--sitemap",
                       "sitemap.xml")
    assert code == 0
    assert "https://example.com/about/" in out and "skipped notes.md" in out
    assert "https://example.com/\"" not in out


# --- doctor and GSC host allow-list --------------------------------------------------------------

def test_doctor_offline_reports_new_connectors_without_values(env, capsys, bing_key,
                                                             monkeypatch):
    monkeypatch.setenv("OMNIRANK_INDEXNOW_KEY", IX_KEY)
    route = env["rx"].route().mock(return_value=httpx.Response(200, json={}))
    _code, out, _ = run(capsys, "doctor", "--offline")
    assert "env:OMNIRANK_BING_API_KEY" in out and "env:OMNIRANK_INDEXNOW_KEY" in out
    assert "connector bing" in out and "connector ga4" in out and "connector indexnow" in out
    assert IX_KEY not in out and not route.called


def test_doctor_online_calls_bing_get_user_sites_only(env, capsys, bing_key):
    route = env["rx"].get(f"{BING_BASE}/GetUserSites").mock(return_value=httpx.Response(
        200, json={"d": [{"Url": SITE, "IsVerified": True}]}))
    _code, out, _ = run(capsys, "doctor", "--json")
    data = json.loads(out)
    bing = next(c for c in data["checks"] if c["check"].startswith("connector bing"))
    assert bing["status"] == "ok" and route.call_count == 1


def test_doctor_bing_rejected_key_is_a_problem(env, capsys, bing_key):
    env["rx"].get(f"{BING_BASE}/GetUserSites").mock(return_value=httpx.Response(
        400, json={"ErrorCode": 3, "Message": "InvalidApiKey"}))
    code, out, _ = run(capsys, "doctor")
    assert code == 1 and "InvalidApiKey" in out


def test_gsc_client_only_sends_the_token_to_google_hosts(env, token):
    from omnirank.connect import runner
    from omnirank.connect.http import ApiError
    route = env["rx"].route().mock(return_value=httpx.Response(200, json={}))
    with pytest.raises(ApiError, match="not an allowed host"):
        runner._api(env["root"], ["x"]).api.request("GET", "https://evil.example/")
    assert not route.called


def test_saved_login_without_analytics_scope_names_the_flag(env, capsys, monkeypatch):
    from omnirank.connect import google_auth
    cache = google_auth.TokenCache(project_root=env["root"])
    cache.save({"refresh_token": "1//0abcdefghijklmnopqrstuvwxyz", "client_file": "/x.json",
                "scopes": ["https://www.googleapis.com/auth/webmasters.readonly"]})
    code, _, err = run(capsys, "connect", "ga4", "streams", "--property", "123")
    assert code == 2 and "--analytics-scope" in err


def test_indexnow_stops_at_the_first_failed_chunk(env, capsys, tmp_path):
    urls = tmp_path / "urls.txt"
    urls.write_text("\n".join(f"https://example.com/p{i}" for i in range(10_001)))
    route = env["rx"].post(INDEXNOW_ENDPOINT).mock(return_value=httpx.Response(422))
    code, _, err = run(capsys, "connect", "indexnow", "submit", "--host", "example.com",
                       "--key", IX_KEY, "--urls-file", str(urls), "--all-confirmed",
                       "--send", "--yes")
    assert code == 2 and route.call_count == 1 and "host" in err
    assert [e["outcome"] for e in log_lines(env["root"])] == ["approved", "failed"]


def test_ga4_client_from_the_cli_only_sends_the_token_to_analytics_hosts(env, token):
    from omnirank.connect import runner_more
    from omnirank.connect.http import ApiError
    route = env["rx"].route().mock(return_value=httpx.Response(200, json={}))
    with pytest.raises(ApiError, match="not an allowed host"):
        runner_more._ga4_client(env["root"]).api.request("GET", "https://www.googleapis.com/x")
    assert not route.called
