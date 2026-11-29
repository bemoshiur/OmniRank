"""Security-review findings for GA4 / Bing / IndexNow (second round). No network."""
import json
import os
import subprocess
import time

import httpx
import pytest
import respx
from omnirank.connect import bing, confirm, ga4, gsc, indexnow, secrets
from omnirank.connect.constants import BING_BASE, GA4_DATA_BASE, INDEXNOW_ENDPOINT
from omnirank.connect.http import ApiClient, ApiError

KEY = "0123456789abcdef0123456789abcdef"
HOST = "example.com"


@pytest.fixture(autouse=True)
def rx():
    secrets.forget_secrets()
    with respx.mock(assert_all_called=False) as router:
        yield router
    secrets.forget_secrets()


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
                        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull})


# --- 1. --root inside a git repository ---------------------------------------------------------

@pytest.fixture
def nested(tmp_path):
    repo = tmp_path / "repo"
    site = repo / "site"
    (site / "about").mkdir(parents=True)
    (site / "index.html").write_text("<h1>home</h1>")
    (site / "about" / "index.html").write_text("<h1>about</h1>")
    (site / "old.html").write_text("old")
    (site / "move-me.html").write_text("m")
    (repo / "README.md").write_text("x")
    (repo / "other").mkdir()
    (repo / "other" / "index.html").write_text("x")
    (site / "sitemap.xml").write_text(
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        "<url><loc>https://example.com/</loc></url>"
        "<url><loc>https://example.com/about/</loc></url></urlset>")
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "1")
    (site / "about" / "index.html").write_text("<h1>about 2</h1>")
    (site / "old.html").unlink()
    git(repo, "mv", "site/move-me.html", "site/moved.html")
    (repo / "README.md").write_text("y")
    (repo / "other" / "index.html").write_text("y")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "2")
    return repo, site


def test_changed_files_are_relative_to_a_subdirectory_root(nested):
    _, site = nested
    res = indexnow.changed_files(site, "HEAD~1")
    assert sorted(res["changed"]) == ["about/index.html", "moved.html"]
    assert sorted(res["deleted"]) == ["move-me.html", "old.html"]


def test_files_outside_the_root_are_ignored_not_listed(nested):
    _, site = nested
    res = indexnow.changed_urls(site, "HEAD~1", site / "sitemap.xml", HOST)
    assert res["urls"] == ["https://example.com/about/"]
    paths = {u["path"] for u in res["unmapped"]}
    assert "README.md" not in paths and not any("other" in p for p in paths)


def test_repo_configured_hooks_and_external_diff_never_run(nested, tmp_path):
    repo, site = nested
    marker = tmp_path / "PWNED"
    hook = tmp_path / "hook.sh"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
    hook.chmod(0o755)
    for key in ("core.fsmonitor", "diff.external", "core.pager"):
        git(repo, "config", key, str(hook))
    indexnow.changed_files(site, "HEAD~1")
    assert not marker.exists()


def test_git_call_is_hardened():
    seen = []

    class Done:
        returncode, stdout, stderr = 0, b"", b""

    indexnow.changed_files(".", "HEAD~1", runner=lambda cmd, **kw: seen.append(cmd) or Done())
    cmd = seen[0]
    assert "core.fsmonitor=false" in cmd and "--no-ext-diff" in cmd and "--relative" in cmd
    assert "--no-textconv" in cmd


# --- 2. tag analyzer CPU bounds ------------------------------------------------------------------

@pytest.mark.parametrize("html", [
    "<script>" + "gtag('" * 160_000 + "</script>",
    "<script>" + "dataLayer.push(" * 70_000 + "</script>",
    "<script>gtag('config', 'G-ABCDE12345', " + "(" * 900_000 + "</script>",
    "<script></script>" * 60_000,
    "<script>" + "gtag('config', 'G-ABCDE12345');" * 30_000 + "</script>",
])
def test_hostile_documents_finish_quickly(html):
    started = time.monotonic()
    ga4.analyze_tags(html)
    # Linear work takes about a second here and 2-3 s on a loaded shared CI runner; a
    # quadratic regression on these inputs takes minutes, so 10 s still catches it.
    assert time.monotonic() - started < 10.0


def test_too_many_calls_are_reported_as_a_truncated_scan():
    res = ga4.analyze_tags("<script>" + "gtag('event', 'x');" * (ga4.MAX_CALLS + 10)
                           + "</script>")
    assert "ga4.scan.truncated" in {f["id"] for f in res["findings"]}


def test_scan_has_a_per_run_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(ga4, "MAX_RUN_CHARS", 1_000)
    for i in range(5):
        (tmp_path / f"p{i}.html").write_text("<script>" + "x" * 600 + "</script>")
    res = ga4.scan_tags(tmp_path)
    assert res["files_scanned"] < 5
    assert any(f["id"] == "ga4.scan.truncated" for f in res["findings"])


def test_config_options_still_read_after_the_single_pass_paren_search():
    html = ("<script>gtag('consent','default',{});</script>"
            "<script>gtag('config', 'G-ABCDE12345', {nested: {a: (1)}, "
            "send_page_view: false});</script>")
    assert "ga4.page-view.disabled" in {f["id"] for f in ga4.analyze_tags(html)["findings"]}


def test_a_script_inside_noscript_is_not_a_tag():
    html = ("<noscript><script>gtag('config', 'UA-1-1');</script></noscript>"
            "<script>gtag('consent','default',{});gtag('config','G-ABCDE12345');</script>")
    res = ga4.analyze_tags(html)
    assert "ga4.id.not-ga4" not in {f["id"] for f in res["findings"]}


def test_ai_referral_sources_are_case_folded():
    rows = [{"dimensions": {"sessionSource": "ChatGPT.com"}, "metrics": {"sessions": 3}}]
    s = ga4.ai_referral_summary(rows, ga4.load_ai_referrers())
    assert s["total_sessions_at_least"] == 3


# --- 3. anchored validators ----------------------------------------------------------------------

@pytest.mark.parametrize("bad", ["abcdefgh\n", KEY + "\n"])
def test_trailing_newline_key_is_refused(bad, tmp_path):
    with pytest.raises(indexnow.IndexNowError):
        indexnow.validate_key(bad)
    with pytest.raises(indexnow.IndexNowError):
        indexnow.key_file_action(tmp_path, "", bad)
    with pytest.raises(indexnow.IndexNowError):
        indexnow.payloads(HOST, bad, None, ["https://example.com/a"])


@pytest.mark.parametrize("fn,bad", [
    (lambda v: indexnow.changed_files(".", v, runner=None), "HEAD\n"),
    (indexnow.validate_host, "example.com\n"),
    (ga4.validate_property_id, "123\n"),
])
def test_trailing_newline_is_refused_by_every_validator(fn, bad):
    with pytest.raises((indexnow.IndexNowError, ga4.Ga4Error)):
        fn(bad)


def test_ga4_dates_and_ids_refuse_trailing_newlines():
    assert ga4.GA4_ID.match("G-ABCDE12345\n") is None
    with pytest.raises(ValueError):
        ga4.analyze_tags("<p></p>", expect_id="G-ABCDE12345\n")
    with pytest.raises(ga4.Ga4Error):
        ga4._iso("2026-11-01\n", "--start")


def test_gsc_validators_refuse_trailing_newlines():
    assert gsc._VALUE_TOKEN.match("abc\n") is None
    assert gsc._FILE_TOKEN.match("abc.html\n") is None
    assert gsc._DOMAIN.match("example.com\n") is None


@pytest.mark.parametrize("url", [
    "https://example.com/a\n", "https://@example.com/x", "https://:@example.com/x",
    "https://example.com/a\rb", "https://example.com/\x00", "https://example.com/a b",
    "https://example.com/\x7f",
])
def test_urls_with_empty_userinfo_or_control_characters_are_rejected(url):
    ok, rejected = indexnow.check_urls(HOST, [url])
    assert ok == [] and rejected
    assert bing.in_site("https://example.com/", url) is False


# --- minor: printed == sent ----------------------------------------------------------------------

def test_indexnow_prompt_shows_the_public_key_and_flags_masked_url_values():
    [action] = indexnow.submit_actions(HOST, KEY, None, [
        "https://example.com/a", "https://example.com/b?token=abcdef123456"])
    text = action.render()
    assert f'"key": "{KEY}"' in text
    assert "1 value(s) are masked in this display" in text and "sent unmasked" in text


def test_a_registered_secret_is_still_masked_even_in_a_public_field():
    secrets.register_secret(KEY)
    [action] = indexnow.submit_actions(HOST, KEY, None, ["https://example.com/a"])
    assert KEY not in action.render()


def test_bing_prompt_flags_masked_url_values():
    action = bing.submit_urls_action("https://example.com/",
                                     ["https://example.com/p?access_token=zzzzzzzz"])
    assert "masked in this display" in action.render()


def test_no_note_when_nothing_is_masked():
    action = confirm.WriteAction(connector="x", action="y", method="POST",
                                 url="https://h/x", summary="s", body={"a": "plain"})
    assert "masked in this display" not in action.render()


# --- minor: GA4 pagination bounds ---------------------------------------------------------------

def _client():
    return ga4.Ga4Client(ApiClient(lambda: "ya29.x" + "a" * 40, sleep=lambda s: None,
                                   allowed_hosts=ga4.GA4_API_HOSTS))


def test_pagination_stops_when_a_page_adds_no_valid_rows(rx):
    bad_page = {"rows": [{"dimensionValues": "x"}] * 2, "rowCount": 1000}
    route = rx.post(f"{GA4_DATA_BASE}/properties/1:runReport").mock(
        return_value=httpx.Response(200, json=bad_page))
    res = _client().run_report("1", "2026-11-01", "2026-11-02", ["country"], ["sessions"],
                               page_size=2)
    assert route.call_count == 1 and res.truncated


def test_pagination_has_a_request_cap(rx, monkeypatch):
    monkeypatch.setattr(ga4, "MAX_REQUESTS", 3)
    page = {"rows": [{"dimensionValues": [{"value": "BD"}], "metricValues": [{"value": "1"}]}],
            "rowCount": 1000}
    route = rx.post(f"{GA4_DATA_BASE}/properties/1:runReport").mock(
        return_value=httpx.Response(200, json=page))
    res = _client().run_report("1", "2026-11-01", "2026-11-02", ["country"], ["sessions"],
                               page_size=1)
    assert route.call_count == 3 and res.truncated


# --- minor: key file write walks directories with dir_fd ----------------------------------------

def test_swapped_intermediate_directory_cannot_redirect_the_write(tmp_path, monkeypatch):
    root = tmp_path / "root"
    (root / "public").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setattr(indexnow, "_check_path", lambda r, rel, key: "create")
    (root / "public").rmdir()
    (root / "public").symlink_to(outside, target_is_directory=True)
    with pytest.raises(indexnow.IndexNowError):
        indexnow.write_key_file(root, f"public/{KEY}.txt", KEY)
    assert list(outside.iterdir()) == []


def test_write_never_truncates_an_existing_regular_file(tmp_path, monkeypatch):
    monkeypatch.setattr(indexnow, "_check_path", lambda r, rel, key: "create")
    (tmp_path / f"{KEY}.txt").write_text("keep me")
    with pytest.raises(indexnow.IndexNowError):
        indexnow.write_key_file(tmp_path, f"{KEY}.txt", KEY)
    assert (tmp_path / f"{KEY}.txt").read_text() == "keep me"


# --- minor: writes are not retried ----------------------------------------------------------------

@pytest.mark.parametrize("status", [429, 503])
def test_bing_writes_are_not_retried(rx, status):
    route = rx.post(f"{BING_BASE}/SubmitFeed").mock(return_value=httpx.Response(status))
    client = bing.make_client(KEY, sleep=lambda s: None, rng=lambda: 1.0)
    with pytest.raises(ApiError):
        client.execute(bing.submit_feed_action("https://example.com/",
                                               "https://example.com/sitemap.xml"))
    assert route.call_count == 1


def test_bing_reads_are_still_retried(rx):
    route = rx.get(f"{BING_BASE}/GetUserSites").mock(side_effect=[
        httpx.Response(503), httpx.Response(200, json={"d": []})])
    bing.make_client(KEY, sleep=lambda s: None, rng=lambda: 1.0).sites()
    assert route.call_count == 2


def test_indexnow_posts_are_not_retried(rx):
    route = rx.post(INDEXNOW_ENDPOINT).mock(return_value=httpx.Response(503))
    [action] = indexnow.submit_actions(HOST, KEY, None, ["https://example.com/a"])
    with pytest.raises(indexnow.IndexNowError):
        indexnow.execute(indexnow.make_client(sleep=lambda s: None), action)
    assert route.call_count == 1


# --- minor: wording ----------------------------------------------------------------------------

def test_google_note_cites_the_participant_list():
    note = indexnow.GOOGLE_NOTE
    assert "Google does not use IndexNow" in note and "indexnow.org" in note
    assert "Amazon" not in note or "searchengines.json" in note


def test_ga4_doc_has_the_ip_note():
    from pathlib import Path
    doc = (Path(__file__).resolve().parents[1] / "docs" / "connect" / "ga4.md").read_text()
    assert "IP addresses are not logged or stored" in doc


def test_log_body_round_trips(tmp_path):
    log = confirm.ActionLog(tmp_path)
    log.append({"body": {"key": KEY}})
    assert json.loads((tmp_path / ".omnirank" / "connect-log.jsonl").read_text())


def test_anchored_regexes_directly():
    assert indexnow._HOST.match("example.com\n") is None
    assert ga4._DATE.match("2026-11-01\n") is None


def test_unclosed_config_calls_read_a_bounded_amount_of_options():
    js = "gtag('config', 'G-ABCDE12345', {" * 2_000 + "x" * 1_900_000
    started = time.monotonic()
    ga4.analyze_tags(f"<script>{js}</script>")
    assert time.monotonic() - started < 2.0


def test_more_inline_script_than_the_document_budget_is_reported():
    html = "<script>" + "x" * (ga4.MAX_DOC_SCRIPT_CHARS + 10) + "</script>"
    assert "ga4.scan.truncated" in {f["id"] for f in ga4.analyze_tags(html)["findings"]}
