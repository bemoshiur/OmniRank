"""IndexNow: key generation, the root-confined key file, payloads and 10,000-URL chunking,
the mass-resubmit cap, git-diff changed URLs mapped through the locator, and the POST.
No network: every request is mocked."""
import json
import os
import re
import subprocess

import httpx
import pytest
import respx
from omnirank.connect import indexnow, secrets
from omnirank.connect.constants import INDEXNOW_ENDPOINT
from omnirank.connect.http import ApiError

HOST = "example.com"
KEY = "0123456789abcdef0123456789abcdef"


@pytest.fixture(autouse=True)
def rx():
    secrets.forget_secrets()
    with respx.mock(assert_all_called=False) as router:
        yield router
    secrets.forget_secrets()


# --- key ----------------------------------------------------------------------------------------

def test_generated_key_is_random_hex_within_protocol_limits():
    keys = {indexnow.generate_key() for _ in range(50)}
    assert len(keys) == 50
    for k in keys:
        assert re.fullmatch(r"[0-9a-f]{32}", k)
        assert indexnow.validate_key(k) == k


@pytest.mark.parametrize("bad", ["short7!", "a" * 7, "a" * 129, "abc def12", "ab/cd/ef/gh",
                                 "../../etc", "abcdefgh.txt", "ключключключ", ""])
def test_bad_keys_are_refused(bad):
    with pytest.raises(indexnow.IndexNowError):
        indexnow.validate_key(bad)


@pytest.mark.parametrize("good", ["abcdefgh", "A-b-C-d-1234", "a" * 128])
def test_protocol_shaped_keys_are_accepted(good):
    assert indexnow.validate_key(good) == good


# --- key file (root-confined, never through a symlink, never overwriting) -------------------------

def test_key_file_action_prints_exact_path_and_content(tmp_path):
    (tmp_path / "public").mkdir()
    action, state = indexnow.key_file_action(tmp_path, "public", KEY)
    assert state == "create"
    assert action.url == f"public/{KEY}.txt"
    assert action.body == {"content": KEY}
    assert "public/" in action.render() and KEY in action.render()


def test_key_file_is_written_with_exactly_the_key(tmp_path):
    action, _ = indexnow.key_file_action(tmp_path, "", KEY)
    indexnow.write_key_file(tmp_path, action.url, KEY)
    path = tmp_path / f"{KEY}.txt"
    assert path.read_bytes() == KEY.encode()
    assert oct(path.stat().st_mode & 0o777) == "0o644"


def test_an_identical_existing_key_file_needs_no_write(tmp_path):
    (tmp_path / f"{KEY}.txt").write_text(KEY)
    _, state = indexnow.key_file_action(tmp_path, "", KEY)
    assert state == "present"


def test_a_different_existing_file_is_never_overwritten(tmp_path):
    (tmp_path / f"{KEY}.txt").write_text("something else")
    with pytest.raises(indexnow.IndexNowError, match="different"):
        indexnow.key_file_action(tmp_path, "", KEY)
    assert (tmp_path / f"{KEY}.txt").read_text() == "something else"


@pytest.mark.parametrize("directory", ["../outside", "/tmp", "public/../..", "a/./b",
                                       ".git", "node_modules/x", ".omnirank"])
def test_directories_outside_or_protected_are_refused(tmp_path, directory):
    with pytest.raises(indexnow.IndexNowError):
        indexnow.key_file_action(tmp_path, directory, KEY)


def test_a_missing_directory_is_refused_not_created(tmp_path):
    with pytest.raises(indexnow.IndexNowError, match="does not exist"):
        indexnow.key_file_action(tmp_path, "public", KEY)
    assert not (tmp_path / "public").exists()


def test_a_symlinked_directory_is_refused(tmp_path):
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (tmp_path / "public").symlink_to(outside, target_is_directory=True)
    with pytest.raises(indexnow.IndexNowError, match="symlink"):
        indexnow.key_file_action(tmp_path, "public", KEY)


def test_a_symlinked_key_file_is_refused_even_with_the_right_content(tmp_path):
    real = tmp_path.parent / f"{tmp_path.name}-real.txt"
    real.write_text(KEY)
    (tmp_path / f"{KEY}.txt").symlink_to(real)
    with pytest.raises(indexnow.IndexNowError, match="symlink"):
        indexnow.key_file_action(tmp_path, "", KEY)


def test_write_never_follows_a_symlink_planted_after_the_check(tmp_path):
    action, _ = indexnow.key_file_action(tmp_path, "", KEY)
    target = tmp_path.parent / f"{tmp_path.name}-victim.txt"
    target.write_text("victim")
    (tmp_path / f"{KEY}.txt").symlink_to(target)
    with pytest.raises(indexnow.IndexNowError):
        indexnow.write_key_file(tmp_path, action.url, KEY)
    assert target.read_text() == "victim"


def test_write_refuses_a_file_created_after_the_check(tmp_path):
    action, _ = indexnow.key_file_action(tmp_path, "", KEY)
    (tmp_path / f"{KEY}.txt").write_text("raced")
    with pytest.raises(indexnow.IndexNowError):
        indexnow.write_key_file(tmp_path, action.url, KEY)
    assert (tmp_path / f"{KEY}.txt").read_text() == "raced"


# --- URLs, payloads, chunking, cap --------------------------------------------------------------

@pytest.mark.parametrize("bad", ["https://example.com", "example.com/x", "", "exa mple.com",
                                 "user@example.com", "example.com:443"])
def test_host_must_be_a_bare_host_name(bad):
    with pytest.raises(indexnow.IndexNowError):
        indexnow.validate_host(bad)


def test_urls_must_be_on_the_key_host():
    ok, rejected = indexnow.check_urls(HOST, [
        "https://example.com/a", "http://example.com/b", "https://EXAMPLE.com/c",
        "https://example.com/a", "https://www.example.com/x", "https://example.com.evil.test/",
        "https://evil.test/example.com", "ftp://example.com/f", "https://u:p@example.com/z",
        "/relative", "https://example.com:8443/p"])
    assert ok == ["https://example.com/a", "http://example.com/b", "https://EXAMPLE.com/c"]
    assert len(rejected) == 7


def test_unicode_host_and_paths_are_handled():
    host = "বাংলা.example"
    ok, rejected = indexnow.check_urls(host, ["https://বাংলা.example/পাতা",
                                              "https://xn--54b7fta0cc.example/x"])
    assert len(ok) == 2 and rejected == []


def test_payload_has_exactly_the_protocol_fields():
    [p] = indexnow.payloads(HOST, KEY, None, ["https://example.com/a"])
    assert p == {"host": HOST, "key": KEY, "keyLocation": f"https://{HOST}/{KEY}.txt",
                 "urlList": ["https://example.com/a"]}


def test_key_location_must_be_on_the_host():
    with pytest.raises(indexnow.IndexNowError):
        indexnow.payloads(HOST, KEY, f"https://evil.test/{KEY}.txt", ["https://example.com/a"])
    [p] = indexnow.payloads(HOST, KEY, f"https://example.com/keys/{KEY}.txt",
                            ["https://example.com/keys/a"])
    assert p["keyLocation"] == f"https://example.com/keys/{KEY}.txt"


def test_payloads_are_chunked_at_10000():
    urls = [f"https://example.com/p{i}" for i in range(25_001)]
    chunks = indexnow.payloads(HOST, KEY, None, urls)
    assert [len(c["urlList"]) for c in chunks] == [10_000, 10_000, 5_001]
    assert [u for c in chunks for u in c["urlList"]] == urls


def test_exactly_10000_is_one_request():
    urls = [f"https://example.com/p{i}" for i in range(10_000)]
    assert len(indexnow.payloads(HOST, KEY, None, urls)) == 1


def test_off_host_urls_never_reach_a_payload():
    with pytest.raises(indexnow.IndexNowError, match="not on"):
        indexnow.payloads(HOST, KEY, None, ["https://example.com/a", "https://evil.test/"])


def test_mass_resubmit_is_refused_without_all_confirmed():
    indexnow.enforce_cap(100, 100, all_confirmed=False)
    with pytest.raises(indexnow.IndexNowError, match="--all-confirmed"):
        indexnow.enforce_cap(101, 100, all_confirmed=False)
    indexnow.enforce_cap(50_000, 100, all_confirmed=True)


def test_submit_actions_one_per_chunk_and_say_google_does_not_use_it():
    urls = [f"https://example.com/p{i}" for i in range(10_001)]
    actions = indexnow.submit_actions(HOST, KEY, None, urls)
    assert len(actions) == 2
    assert all(a.method == "POST" and a.url == INDEXNOW_ENDPOINT for a in actions)
    assert "Google does not use IndexNow" in indexnow.GOOGLE_NOTE


# --- POST ---------------------------------------------------------------------------------------

def test_post_sends_the_payload_without_credentials(rx):
    route = rx.post(INDEXNOW_ENDPOINT).mock(return_value=httpx.Response(202))
    [action] = indexnow.submit_actions(HOST, KEY, None, ["https://example.com/a"])
    got = indexnow.execute(indexnow.make_client(sleep=lambda s: None), action)
    req = route.calls[0].request
    assert json.loads(req.content) == action.body
    assert "Authorization" not in req.headers
    assert req.headers["Content-Type"].startswith("application/json")
    assert got["httpStatus"] == 202 and "Accepted" in got["meaning"]


@pytest.mark.parametrize("status,word", [(403, "key"), (422, "host"), (400, "format")])
def test_rejections_explain_the_protocol_meaning(rx, status, word):
    rx.post(INDEXNOW_ENDPOINT).mock(return_value=httpx.Response(status, text="<html>x</html>"))
    [action] = indexnow.submit_actions(HOST, KEY, None, ["https://example.com/a"])
    with pytest.raises(indexnow.IndexNowError, match=word):
        indexnow.execute(indexnow.make_client(sleep=lambda s: None), action)


def test_the_client_only_talks_to_the_indexnow_endpoint(rx):
    route = rx.route().mock(return_value=httpx.Response(200))
    with pytest.raises(ApiError, match="not an allowed host"):
        indexnow.make_client().request("POST", "https://www.bing.com/indexnow", raw=True)
    assert not route.called


# --- changed files from git, mapped through the locator ------------------------------------------

def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
                        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull})


SITEMAP = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://example.com/</loc></url>
<url><loc>https://example.com/about/</loc></url>
<url><loc>https://example.com/blog/post</loc></url>
<url><loc>https://example.com/বাংলা/</loc></url>
<url><loc>https://evil.test/x</loc></url>
</urlset>"""


@pytest.fixture
def site(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    for rel, text in {"index.html": "<h1>home</h1>", "about/index.html": "<h1>about</h1>",
                      "blog/post.html": "<h1>post</h1>", "css/style.css": "a{}",
                      "old.html": "<h1>old</h1>", "বাংলা/index.html": "<h1>নমস্কার</h1>",
                      "sitemap.xml": SITEMAP}.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "one")
    (root / "about/index.html").write_text("<h1>about v2</h1>", encoding="utf-8")
    (root / "css/style.css").write_text("a{color:red}", encoding="utf-8")
    (root / "বাংলা/index.html").write_text("<h1>নমস্কার ২</h1>", encoding="utf-8")
    (root / "old.html").unlink()
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "two")
    return root


def test_changed_files_come_from_git_diff_base_to_head(site):
    res = indexnow.changed_files(site, "HEAD~1")
    assert sorted(res["changed"]) == sorted(["about/index.html", "css/style.css",
                                             "বাংলা/index.html"])
    assert res["deleted"] == ["old.html"]


@pytest.mark.parametrize("bad", ["--output=/tmp/x", "-p", "HEAD;rm -rf /", "a b", "", "x" * 300,
                                 "HEAD..evil"])
def test_hostile_base_refs_are_refused_before_git_runs(site, bad):
    calls = []
    with pytest.raises(indexnow.IndexNowError):
        indexnow.changed_files(site, bad, runner=lambda *a, **k: calls.append(a))
    assert calls == []


def test_an_unknown_base_ref_is_an_error(site):
    with pytest.raises(indexnow.IndexNowError, match="git"):
        indexnow.changed_files(site, "no-such-branch")


def test_changed_urls_are_mapped_through_the_locator_and_never_guessed(site):
    res = indexnow.changed_urls(site, "HEAD~1", site / "sitemap.xml", HOST)
    assert res["urls"] == ["https://example.com/about/", "https://example.com/বাংলা/"]
    unmapped = {u["path"]: u["reason"] for u in res["unmapped"]}
    assert "css/style.css" in unmapped
    assert "old.html" in unmapped and "deleted" in unmapped["old.html"]
    assert res["off_host_sitemap_urls"] == 1


def test_unchanged_pages_are_never_submitted(site):
    res = indexnow.changed_urls(site, "HEAD~1", site / "sitemap.xml", HOST)
    assert "https://example.com/" not in res["urls"]
    assert "https://example.com/blog/post" not in res["urls"]


def test_a_sitemap_index_or_broken_sitemap_is_an_error(site):
    (site / "idx.xml").write_text('<sitemapindex xmlns="http://www.sitemaps.org/schemas/'
                                  'sitemap/0.9"><sitemap><loc>https://example.com/s.xml</loc>'
                                  '</sitemap></sitemapindex>')
    with pytest.raises(indexnow.IndexNowError, match="index"):
        indexnow.changed_urls(site, "HEAD~1", site / "idx.xml", HOST)
    (site / "bad.xml").write_text("<urlset><url>")
    with pytest.raises(indexnow.IndexNowError):
        indexnow.changed_urls(site, "HEAD~1", site / "bad.xml", HOST)


def test_a_file_serving_several_sitemap_urls_is_skipped_not_mass_submitted(site, monkeypatch):
    from omnirank.locator import Location

    def fake_locate(url, *, detection, root):
        return Location(path="about/index.html", line=1, confidence="exact")

    monkeypatch.setattr(indexnow, "locate", fake_locate)
    res = indexnow.changed_urls(site, "HEAD~1", site / "sitemap.xml", HOST)
    assert res["urls"] == []
    reasons = {u["path"]: u["reason"] for u in res["unmapped"]}
    assert "serves" in reasons["about/index.html"]


def test_inferred_locations_are_not_used(site, monkeypatch):
    from omnirank.locator import Location

    real = indexnow.locate

    def fake(url, *, detection, root):
        if url.endswith("/about/"):
            return Location(path="about/index.html", line=1, confidence="inferred")
        return real(url, detection=detection, root=root)

    monkeypatch.setattr(indexnow, "locate", fake)
    urls = indexnow.changed_urls(site, "HEAD~1", site / "sitemap.xml", HOST)["urls"]
    assert "https://example.com/about/" not in urls
    assert urls == ["https://example.com/বাংলা/"]


def test_write_itself_refuses_existing_paths_even_if_the_check_was_raced(tmp_path, monkeypatch):
    """O_EXCL | O_NOFOLLOW is the last line of defence when the check passed earlier."""
    monkeypatch.setattr(indexnow, "_check_path", lambda root, rel, key: "create")
    victim = tmp_path.parent / f"{tmp_path.name}-victim2.txt"
    victim.write_text("victim")
    (tmp_path / f"{KEY}.txt").symlink_to(victim)
    with pytest.raises(indexnow.IndexNowError):
        indexnow.write_key_file(tmp_path, f"{KEY}.txt", KEY)
    assert victim.read_text() == "victim"
