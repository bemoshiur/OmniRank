"""WordPress connector: site/credential safety, READ, PLAN, APPLY and UNDO against a mock
WordPress REST server (respx). No network, no real site, no real credentials."""
from __future__ import annotations

import base64
import io
import json
import os

import httpx
import pytest
import respx
from omnirank.cms import wordpress as wp
from omnirank.cms import wordpress_apply as wpa
from omnirank.cms import wordpress_plan as wpp
from omnirank.connect import secrets

from tests._wp_fake import PASSWORD, SITE, USER, FakeWP


@pytest.fixture(autouse=True)
def env(monkeypatch):
    secrets.forget_secrets()
    monkeypatch.setenv(wp.ENV_USER, USER)
    monkeypatch.setenv(wp.ENV_APP_PASSWORD, PASSWORD)
    monkeypatch.setattr(wp, "_sleep", lambda s: None)
    yield
    secrets.forget_secrets()


@pytest.fixture
def rx():
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        yield router


def serve(rx, fake: FakeWP, host: str = "example.com"):
    other = []
    rx.route(host=host).mock(side_effect=fake)
    rx.route().mock(side_effect=lambda r: other.append(r) or httpx.Response(200, json={}))
    return other


def client(**kw) -> wp.WpClient:
    return wp.WpClient(wp.parse_site(SITE), **kw)


def report_with(*findings) -> dict:
    return {"site": SITE, "kind": "audit", "findings": [
        {"id": fid, "url": url, "severity": "error", "layer": "seo", "gate": "g",
         "observed": "", "expected": "", "fix": ""} for fid, url in findings]}


# --- site URL and credentials ------------------------------------------------------------------

@pytest.mark.parametrize("bad", [
    "http://example.com", "https://user:pw@example.com", "https://example.com:8443",
    "https://example.com/?x=1", "https://example.com/#a", "https://exa mple.com",
    "https://example.com/\x1b[31m", "ftp://example.com", "https://", "example.com",
    "https://@example.com", "https://example.com/../x",
])
def test_bad_site_urls_are_refused(bad):
    with pytest.raises(wp.WpError):
        wp.parse_site(bad)


def test_site_url_forms():
    s = wp.parse_site("https://Example.COM/blog/")
    assert s.host == "example.com"
    assert s.base == "https://example.com/blog"
    assert s.rest == "https://example.com/blog/wp-json"
    assert wp.parse_site("https://example.com").rest == "https://example.com/wp-json"


def test_missing_credentials_name_the_env_vars_and_send_nothing(monkeypatch, rx):
    fake = FakeWP()
    serve(rx, fake)
    monkeypatch.delenv(wp.ENV_APP_PASSWORD)
    with pytest.raises(wp.WpError, match=wp.ENV_APP_PASSWORD):
        client().index()
    assert fake.requests == []


def test_password_and_basic_token_are_registered_secrets(rx):
    fake = FakeWP()
    serve(rx, fake)
    client().index()
    token = base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
    assert secrets.redact(f"x {PASSWORD} y {token}") == "x [REDACTED] y [REDACTED]"


def test_credentials_never_reach_another_host(rx):
    fake = FakeWP()
    other = serve(rx, fake)
    c = client()
    with pytest.raises(Exception, match="not an allowed host"):
        c.api.request("GET", "https://evil.example.net/wp-json/")
    assert other == [] and fake.requests == []


def test_a_redirect_is_not_followed(rx):
    fake = FakeWP()
    other = serve(rx, fake)
    fake.hostile[("GET", "/wp-json/")] = httpx.Response(
        301, headers={"Location": "https://evil.example.net/wp-json/"})
    with pytest.raises(wp.WpError, match="301"):
        client().index()
    assert other == [] and len(fake.requests) == 1


def test_server_echo_of_the_password_is_redacted(rx):
    fake = FakeWP()
    serve(rx, fake)
    fake.hostile[("GET", "/wp-json/")] = httpx.Response(
        400, json={"code": "x", "message": f"bad password {PASSWORD}"})
    with pytest.raises(wp.WpError) as exc:
        client().index()
    assert PASSWORD not in str(exc.value)
    assert "bad password" in str(exc.value)


@pytest.mark.parametrize("status", [401, 403])
def test_auth_failures_explain_application_passwords(rx, status):
    fake = FakeWP()
    serve(rx, fake)
    fake.hostile[("GET", "/wp-json/")] = httpx.Response(
        status, json={"code": "rest_forbidden", "message": "Sorry, you are not allowed."})
    with pytest.raises(wp.WpError, match="Application Password") as exc:
        client().index()
    assert exc.value.status == status


def test_html_login_page_is_an_error_and_not_echoed(rx):
    fake = FakeWP()
    serve(rx, fake)
    fake.hostile[("GET", "/wp-json/")] = httpx.Response(
        200, headers={"Content-Type": "text/html"}, content=b"<html>secret page</html>")
    with pytest.raises(wp.WpError) as exc:
        client().index()
    assert "secret page" not in str(exc.value)


def test_reads_are_retried_on_503(rx):
    fake = FakeWP()
    serve(rx, fake)
    calls = []

    def flaky(request):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(503, json={"message": "busy"})
        fake.hostile.pop(("GET", "/wp-json/"))
        return fake(request)
    fake.hostile[("GET", "/wp-json/")] = flaky
    assert "wp/v2" in client().index()["namespaces"]


def test_huge_retry_after_stops_instead_of_waiting(rx):
    fake = FakeWP()
    serve(rx, fake)
    fake.hostile[("GET", "/wp-json/")] = httpx.Response(429, headers={"Retry-After": "86400"},
                                                         json={"message": "slow down"})
    with pytest.raises(wp.WpError, match="Retry-After"):
        client().index()


# --- READ --------------------------------------------------------------------------------------

def test_read_yoast_site(rx):
    fake = FakeWP("yoast")
    serve(rx, fake)
    data = wp.read_site(client(), ("posts", "pages"), max_items=50)
    assert data["plugins"] == ["yoast"]
    assert len(data["items"]) == 4
    first = data["items"][0]
    assert first["type"] == "posts" and first["id"] == 1
    assert first["seo"]["canonical"] == f"{SITE}/post-1/"
    assert first["seo"]["robots"] == {"index": "index", "follow": "follow"}
    assert first["seo"]["schema"]["@context"] == "https://schema.org"
    assert first["writable"] == ["canonical", "description", "title"]
    assert "UNVERIFIED" in json.dumps(data["verification"])


def test_read_reports_unregistered_meta_as_not_writable(rx):
    serve(rx, FakeWP("rankmath", registered=False))
    data = wp.read_site(client(), ("posts",), max_items=50)
    assert data["plugins"] == ["rankmath"]
    assert data["items"][0]["writable"] == []
    assert any("register_post_meta" in n for n in data["notes"])


def test_pagination_and_cap(rx):
    fake = FakeWP("yoast", posts=250, pages=0)
    serve(rx, fake)
    data = wp.read_site(client(), ("posts",), max_items=1000)
    assert len(data["items"]) == 250
    pages = [r.url.params["page"] for r in fake.requests if r.url.path.endswith("/posts")]
    assert pages == ["1", "2", "3"]
    fake.requests.clear()
    data = wp.read_site(client(), ("posts",), max_items=150)
    assert len(data["items"]) == 150
    assert any("cap" in n for n in data["notes"])


def test_hostile_list_shapes(rx):
    fake = FakeWP("yoast", posts=1, pages=0)
    serve(rx, fake)
    fake.hostile[("GET", "/wp-json/wp/v2/posts")] = httpx.Response(200, json={"not": "a list"})
    with pytest.raises(wp.WpError, match="list"):
        wp.read_site(client(), ("posts",), max_items=10)
    rows = [{"id": True, "link": f"{SITE}/a/"}, {"id": "7", "link": f"{SITE}/b/"},
            {"id": 8, "link": "https://evil.example.net/c/"}, "junk",
            {"id": 9, "link": f"{SITE}/d/", "yoast_head_json": {"title": "x" * 20_000}},
            {"id": 10, "link": f"{SITE}/e/", "yoast_head_json": {"title": "T\x1b[2Jok"}}]
    fake.hostile[("GET", "/wp-json/wp/v2/posts")] = httpx.Response(200, json=rows)
    data = wp.read_site(client(), ("posts",), max_items=10)
    assert [i["id"] for i in data["items"]] == [9, 10]
    assert data["items"][0]["seo"]["title"] is None          # too long: not shown
    assert sum("skipped" in n for n in data["notes"]) >= 3
    text = wp.format_read(data)
    assert "\x1b" not in text and "[2Jok" in text


def test_bengali_values_survive(rx):
    fake = FakeWP("yoast", posts=1, pages=0)
    fake.item("posts", 1)["meta"]["_yoast_wpseo_title"] = "বাংলা শিরোনাম"
    serve(rx, fake)
    data = wp.read_site(client(), ("posts",), max_items=10)
    assert data["items"][0]["seo"]["title"] == "বাংলা শিরোনাম"
    assert "বাংলা শিরোনাম" in wp.format_read(data)


def test_two_plugins_are_reported_as_ambiguous(rx):
    fake = FakeWP("yoast", posts=1, pages=0)
    serve(rx, fake)
    orig = fake.__call__

    def both(request):
        resp = orig(request)
        if request.url.path == "/wp-json/":
            data = json.loads(resp.content)
            data["namespaces"].append("rankmath/v1")
            return httpx.Response(200, json=data)
        return resp
    rx.routes.clear()
    rx.route(host="example.com").mock(side_effect=both)
    data = wp.read_site(client(), ("posts",), max_items=10)
    assert data["plugins"] == ["rankmath", "yoast"]
    assert data["items"][0]["writable"] == []


# --- PLAN --------------------------------------------------------------------------------------

def test_plan_maps_a_mechanical_canonical_finding_to_its_post(rx):
    serve(rx, FakeWP("yoast"))
    plan = wpp.build_plan(client(), report_with(("seo.canonical.missing", f"{SITE}/post-1/")),
                          types=("posts", "pages"), max_items=100)
    assert plan["plugin"] == "yoast" and plan["site"] == SITE
    [change] = plan["changes"]
    assert change == {**change, "type": "posts", "id": 1, "field": "canonical",
                      "transport": "meta", "key": "_yoast_wpseo_canonical", "before": "",
                      "after": f"{SITE}/post-1/", "source": "seo.canonical.missing"}
    assert change["beforeSha256"] == wp.value_hash("")
    text = wpp.format_plan(plan)
    assert f'+ "{SITE}/post-1/"' in text and '- ""' in text


@pytest.mark.parametrize("fid,why", [
    ("seo.title.missing", "drafted"), ("seo.og.missing", "templated"),
    ("seo.canonical.chained", "not mapped"), ("seo.schema.no-context", "not mapped"),
    ("seo.noindex.in-sitemap", "advisory"), ("made.up.id", "unknown"),
])
def test_plan_skips_what_it_may_not_write(rx, fid, why):
    serve(rx, FakeWP("yoast"))
    plan = wpp.build_plan(client(), report_with((fid, f"{SITE}/post-1/")),
                          types=("posts",), max_items=100)
    assert plan["changes"] == []
    assert why in plan["skipped"][0]["reason"]


def test_plan_skips_unmatched_and_duplicate_urls(rx):
    fake = FakeWP("yoast")
    fake.item("posts", 2)["link"] = f"{SITE}/post-1/"
    serve(rx, fake)
    plan = wpp.build_plan(client(), report_with(
        ("seo.canonical.missing", f"{SITE}/nope/"),
        ("seo.canonical.missing", f"{SITE}/post-1/")), types=("posts",), max_items=100)
    assert plan["changes"] == []
    reasons = " ".join(s["reason"] for s in plan["skipped"])
    assert "no published post or page" in reasons and "2 items" in reasons


def test_plan_canonical_missing_requires_an_empty_field(rx):
    fake = FakeWP("yoast")
    fake.item("posts", 1)["meta"]["_yoast_wpseo_canonical"] = f"{SITE}/elsewhere/"
    serve(rx, fake)
    plan = wpp.build_plan(client(), report_with(("seo.canonical.missing", f"{SITE}/post-1/")),
                          types=("posts",), max_items=100)
    assert plan["changes"] == [] and "not empty" in plan["skipped"][0]["reason"]


def test_plan_canonical_relative(rx):
    fake = FakeWP("rankmath")
    fake.item("posts", 1)["meta"]["rank_math_canonical_url"] = "/post-1/"
    fake.item("posts", 2)["meta"]["rank_math_canonical_url"] = "/other/"
    serve(rx, fake)
    plan = wpp.build_plan(client(), report_with(
        ("seo.canonical.relative", f"{SITE}/post-1/"),
        ("seo.canonical.relative", f"{SITE}/post-2/")), types=("posts",), max_items=100)
    [change] = plan["changes"]
    assert change["before"] == "/post-1/" and change["after"] == f"{SITE}/post-1/"
    assert "not a self-reference" in plan["skipped"][0]["reason"]


def test_plan_refuses_unregistered_meta_with_instructions(rx):
    serve(rx, FakeWP("yoast", registered=False))
    plan = wpp.build_plan(client(), report_with(("seo.canonical.missing", f"{SITE}/post-1/")),
                          types=("posts",), max_items=100)
    assert plan["changes"] == []
    assert "register_post_meta" in plan["skipped"][0]["reason"]


@pytest.mark.parametrize("plugin", [None, "both"])
def test_plan_needs_exactly_one_plugin(rx, plugin):
    fake = FakeWP("yoast" if plugin == "both" else None)
    serve(rx, fake)
    if plugin == "both":
        orig = fake.__call__

        def both(request):
            resp = orig(request)
            if request.url.path == "/wp-json/":
                data = json.loads(resp.content)
                data["namespaces"].append("aioseo/v1")
                return httpx.Response(200, json=data)
            return resp
        rx.routes.clear()
        rx.route(host="example.com").mock(side_effect=both)
    plan = wpp.build_plan(client(), report_with(("seo.canonical.missing", f"{SITE}/post-1/")),
                          types=("posts",), max_items=100)
    assert plan["changes"] == []
    assert "exactly one SEO plugin" in plan["skipped"][0]["reason"]


def test_human_edits(rx):
    serve(rx, FakeWP("aioseo"))
    edits = {"edits": [
        {"url": f"{SITE}/post-1/", "field": "title", "value": "নতুন শিরোনাম | Site"},
        {"type": "posts", "id": 2, "field": "description", "value": "A description."},
        {"url": f"{SITE}/post-3/", "field": "canonical", "value": f"{SITE}/post-3/"},
        {"url": f"{SITE}/post-1/", "field": "robots", "value": "noindex"},
        {"url": f"{SITE}/post-1/", "field": "title", "value": "bad\x07bell"},
        {"url": f"{SITE}/post-1/", "field": "description", "value": "x" * 5000},
        {"url": f"{SITE}/missing/", "field": "title", "value": "x"},
    ]}
    plan = wpp.build_plan(client(), report_with(), edits=edits, types=("posts",),
                          max_items=100)
    got = [(c["id"], c["field"], c["transport"], c["key"], c["source"])
           for c in plan["changes"]]
    assert got == [(1, "title", "aioseo_meta_data", "title", "human-edit"),
                   (2, "description", "aioseo_meta_data", "description", "human-edit")]
    reasons = [s["reason"] for s in plan["skipped"]]
    assert any("AIOSEO" in r and "canonical" in r for r in reasons)
    assert any("robots" in r for r in reasons)
    assert any("control character" in r for r in reasons)
    assert any("longer than" in r for r in reasons)
    assert any("no published post or page" in r for r in reasons)


def test_human_canonical_must_stay_on_the_site(rx):
    serve(rx, FakeWP("yoast"))
    edits = {"edits": [{"url": f"{SITE}/post-1/", "field": "canonical",
                        "value": "https://evil.example.net/post-1/"},
                       {"url": f"{SITE}/post-2/", "field": "canonical",
                        "value": "http://example.com/post-2/"}]}
    plan = wpp.build_plan(client(), report_with(), edits=edits, types=("posts",),
                          max_items=100)
    assert plan["changes"] == [] and len(plan["skipped"]) == 2


def test_plan_writes_nothing_to_wordpress(rx):
    fake = FakeWP("yoast")
    serve(rx, fake)
    wpp.build_plan(client(), report_with(("seo.canonical.missing", f"{SITE}/post-1/")),
                   types=("posts", "pages"), max_items=100)
    assert fake.writes() == []


# --- APPLY -------------------------------------------------------------------------------------

def make_plan(rx, fake, tmp_path, finding=("seo.canonical.missing", f"{SITE}/post-1/"),
              edits=None):
    serve(rx, fake)
    plan = wpp.build_plan(client(), report_with(finding) if finding else report_with(),
                          edits=edits, types=("posts",), max_items=100)
    return plan


class Tty(io.StringIO):
    def __init__(self, text="", tty=True):
        super().__init__(text)
        self._tty = tty

    def isatty(self):
        return self._tty


def run_apply(plan, tmp_path, *, send=True, yes=True, stdin=None, c=None, max_changes=50):
    out, err = io.StringIO(), io.StringIO()
    code = wpa.apply_plan(c or client(), plan, root=tmp_path, send=send, yes=yes,
                          out=out, err=err, stdin=stdin or Tty(tty=False),
                          max_changes=max_changes)
    return code, out.getvalue(), err.getvalue()


def test_dry_run_sends_nothing_and_writes_no_journal(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    code, out, _ = run_apply(plan, tmp_path, send=False, yes=False)
    assert code == 0 and fake.writes() == []
    assert "POST https://example.com/wp-json/wp/v2/posts/1" in out
    assert "_yoast_wpseo_canonical" in out and "Dry run" in out
    assert "staging" in out.lower()
    assert not (tmp_path / ".omnirank").exists()


def test_send_yes_writes_only_the_seo_meta_and_journals_it(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    code, out, err = run_apply(plan, tmp_path)
    assert code == 0, err
    [post] = fake.writes()
    assert post.url.path == "/wp-json/wp/v2/posts/1"
    assert json.loads(post.content) == {"meta": {"_yoast_wpseo_canonical": f"{SITE}/post-1/"}}
    assert fake.item("posts", 1)["meta"]["_yoast_wpseo_canonical"] == f"{SITE}/post-1/"
    assert "_yoast_wpseo_canonical" in out                       # --yes still prints it
    [jfile] = list((tmp_path / ".omnirank/journal/cms-wordpress").glob("*.json"))
    data = json.loads(jfile.read_text())
    assert data["kind"] == wpa.JOURNAL_KIND and data["site"] == SITE
    assert data["changes"][0]["before"] == "" and data["changes"][0]["status"] == "applied"
    log = [json.loads(x)["outcome"]
           for x in (tmp_path / ".omnirank/connect-log.jsonl").read_text().splitlines()]
    assert log == ["approved", "sent"]
    assert PASSWORD not in (tmp_path / ".omnirank/connect-log.jsonl").read_text()


def test_non_tty_without_yes_is_refused(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    code, _, err = run_apply(plan, tmp_path, yes=False, stdin=Tty(tty=False))
    assert code == 2 and fake.writes() == [] and "refusing" in err


def test_interactive_no_is_declined(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    code, out, _ = run_apply(plan, tmp_path, yes=False, stdin=Tty("n\n"))
    assert code == 1 and fake.writes() == [] and "Not sent" in out


def test_concurrent_edit_fails_the_precondition(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    fake.item("posts", 1)["meta"]["_yoast_wpseo_canonical"] = f"{SITE}/someone-else/"
    code, _, err = run_apply(plan, tmp_path)
    assert code == 1 and fake.writes() == []
    assert "changed since the plan" in err
    assert fake.item("posts", 1)["meta"]["_yoast_wpseo_canonical"] == f"{SITE}/someone-else/"


def test_key_unregistered_after_planning_is_refused_before_sending(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    fake.item("posts", 1)["meta"] = {}
    code, _, err = run_apply(plan, tmp_path)
    assert code == 1 and fake.writes() == [] and "not writable" in err


def test_a_silently_discarded_write_is_reported_not_applied(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    fake.hostile[("POST", "/wp-json/wp/v2/posts/1")] = lambda r: httpx.Response(200, json={})
    code, _, err = run_apply(plan, tmp_path)
    assert code == 2 and len(fake.writes()) == 1
    assert "still the old one" in err
    data = json.loads(next((tmp_path / ".omnirank/journal/cms-wordpress").glob("*.json"))
                      .read_text())
    # re-review N4: a 2xx followed by the old value may be a cache; verify later
    assert data["changes"][0]["status"] == "unknown"


@pytest.mark.parametrize("status", [429, 500, 503])
def test_a_write_is_never_retried(rx, tmp_path, status):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    fake.hostile[("POST", "/wp-json/wp/v2/posts/1")] = httpx.Response(
        status, headers={"Retry-After": "1"}, json={"message": "nope"})
    code, _, _ = run_apply(plan, tmp_path)
    assert code == 2 and len(fake.writes()) == 1


def test_write_403_is_reported(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    fake.hostile[("POST", "/wp-json/wp/v2/posts/1")] = httpx.Response(
        403, json={"code": "rest_cannot_update", "message": "Sorry, you are not allowed to "
                                                            "edit the custom field."})
    code, _, err = run_apply(plan, tmp_path)
    assert code == 2 and "not allowed" in err


@pytest.mark.parametrize("tamper", [
    lambda p: p["changes"][0].update(key="_wp_page_template"),
    lambda p: p["changes"][0].update(transport="status"),
    lambda p: p["changes"][0].update(field="robots"),
    lambda p: p["changes"][0].update(type="users"),
    lambda p: p["changes"][0].update(id=True),
    lambda p: p["changes"][0].update(id=-1),
    lambda p: p["changes"][0].update(after="x\x00y"),
    lambda p: p["changes"][0].update(after="https://evil.example.net/"),
    lambda p: p.update(plugin="other"),
    lambda p: p.update(kind="something"),
    lambda p: p.update(site="https://evil.example.net"),
])
def test_tampered_plans_are_refused(rx, tmp_path, tamper):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    tamper(plan)
    with pytest.raises(wp.WpError):
        wpa.validate_plan(plan, wp.parse_site(SITE))
    code, _, _ = run_apply(plan, tmp_path)
    assert code == 2 and fake.writes() == []


def test_body_never_carries_anything_but_seo_meta():
    for change in ({"transport": "meta", "key": "rank_math_title", "after": "x"},
                   {"transport": "aioseo_meta_data", "key": "title", "after": "x"}):
        body = wpa.body_for(change, change["after"])
        assert set(body) <= {"meta", "aioseo_meta_data"}
        assert next(iter(body.values())) == {change["key"]: "x"}
    with pytest.raises(wp.WpError):
        wpa.body_for({"transport": "status", "key": "status", "after": "draft"}, "draft")


def test_rate_limit_between_writes(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path, finding=None, edits={"edits": [
        {"type": "posts", "id": 1, "field": "title", "value": "One"},
        {"type": "posts", "id": 2, "field": "title", "value": "Two"}]})
    sleeps = []
    clock = iter(float(x) for x in range(1000))
    c = client(sleep=sleeps.append, monotonic=lambda: next(clock) * 0.01)
    code, _, err = run_apply(plan, tmp_path, c=c)
    assert code == 0, err
    assert len(fake.writes()) == 2
    assert any(s > 0.5 for s in sleeps)


def test_max_changes_cap(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path, finding=None, edits={"edits": [
        {"type": "posts", "id": i, "field": "title", "value": f"T{i}"} for i in (1, 2, 3)]})
    code, _, err = run_apply(plan, tmp_path, max_changes=2)
    assert code == 2 and fake.writes() == [] and "--max" in err


def test_journal_through_a_symlink_is_refused(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / ".omnirank").mkdir()
    (tmp_path / ".omnirank" / "journal").symlink_to(elsewhere)
    code, _, err = run_apply(plan, tmp_path)
    assert code == 2 and fake.writes() == [] and "symlink" in err


# --- UNDO --------------------------------------------------------------------------------------

def applied(rx, tmp_path, plugin="yoast"):
    fake = FakeWP(plugin)
    plan = make_plan(rx, fake, tmp_path)
    assert run_apply(plan, tmp_path)[0] == 0
    return fake


def run_undo(tmp_path, journal_id=None, *, last=True, send=True, yes=True):
    out, err = io.StringIO(), io.StringIO()
    code = wpa.undo(client(), root=tmp_path, journal_id=journal_id, last=last, send=send,
                    yes=yes, out=out, err=err, stdin=Tty(tty=False))
    return code, out.getvalue(), err.getvalue()


def test_undo_restores_the_before_value(rx, tmp_path):
    fake = applied(rx, tmp_path)
    code, _, err = run_undo(tmp_path)
    assert code == 0, err
    assert fake.item("posts", 1)["meta"]["_yoast_wpseo_canonical"] == ""
    assert json.loads(fake.writes()[-1].content) == {"meta": {"_yoast_wpseo_canonical": ""}}
    data = json.loads(next((tmp_path / ".omnirank/journal/cms-wordpress").glob("*.json"))
                      .read_text())
    assert data["status"] == "undone"
    code, _, err = run_undo(tmp_path)
    assert code == 2 and "nothing to undo" in err


def test_undo_dry_run_sends_nothing(rx, tmp_path):
    fake = applied(rx, tmp_path)
    code, out, _ = run_undo(tmp_path, send=False)
    assert code == 0 and len(fake.writes()) == 1 and "Dry run" in out


def test_undo_refuses_when_the_value_was_edited_since(rx, tmp_path):
    fake = applied(rx, tmp_path)
    fake.item("posts", 1)["meta"]["_yoast_wpseo_canonical"] = f"{SITE}/human/"
    code, _, err = run_undo(tmp_path)
    assert code == 1 and len(fake.writes()) == 1
    assert "edited since" in err
    assert fake.item("posts", 1)["meta"]["_yoast_wpseo_canonical"] == f"{SITE}/human/"


def test_undo_by_id_and_bad_ids(rx, tmp_path):
    applied(rx, tmp_path)
    jid = next((tmp_path / ".omnirank/journal/cms-wordpress").glob("*.json")).stem
    assert run_undo(tmp_path, "../../etc/passwd", last=False)[0] == 2
    assert run_undo(tmp_path, jid, last=False)[0] == 0


def test_undo_refuses_a_journal_for_another_site(rx, tmp_path):
    applied(rx, tmp_path)
    out, err = io.StringIO(), io.StringIO()
    other = wp.WpClient(wp.parse_site("https://other.example.org"))
    code = wpa.undo(other, root=tmp_path, journal_id=None, last=True, send=True, yes=True,
                    out=out, err=err, stdin=Tty(tty=False))
    assert code == 2 and "another site" in err.getvalue()


def test_apply_engine_undo_ignores_wordpress_journals(rx, tmp_path):
    from omnirank.apply import engine
    applied(rx, tmp_path)
    with pytest.raises(engine.UndoRefused, match="nothing to undo"):
        engine.undo(tmp_path, last=True)


# --- CLI ---------------------------------------------------------------------------------------

def test_cli_read_plan_apply_undo(rx, tmp_path, capsys, monkeypatch):
    from omnirank.cli import main
    fake = FakeWP("yoast")
    serve(rx, fake)
    assert main(["cms", "wordpress", "read", "--site", SITE, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["plugins"] == ["yoast"]
    rep = tmp_path / "sweep.json"
    rep.write_text(json.dumps(report_with(("seo.canonical.missing", f"{SITE}/post-1/"))))
    plan_path = tmp_path / "plan.json"
    assert main(["cms", "wordpress", "plan", "--site", SITE, "--report", str(rep),
                 "--out", str(plan_path)]) == 0
    assert "_yoast_wpseo_canonical" in capsys.readouterr().out
    monkeypatch.setattr("sys.stdin", Tty(tty=False))
    assert main(["cms", "wordpress", "apply", "--site", SITE, "--plan", str(plan_path),
                 "--root", str(tmp_path)]) == 0
    assert fake.writes() == []
    assert main(["cms", "wordpress", "apply", "--site", "https://other.example.org",
                 "--plan", str(plan_path), "--root", str(tmp_path), "--send", "--yes"]) == 2
    assert main(["cms", "wordpress", "apply", "--site", SITE, "--plan", str(plan_path),
                 "--root", str(tmp_path), "--send", "--yes"]) == 0
    assert len(fake.writes()) == 1
    assert main(["cms", "wordpress", "undo", "--last", "--site", SITE,
                 "--root", str(tmp_path), "--send", "--yes"]) == 0
    assert fake.item("posts", 1)["meta"]["_yoast_wpseo_canonical"] == ""
    out = capsys.readouterr()
    assert PASSWORD not in out.out + out.err


def test_cli_missing_credentials_exit_2(rx, capsys, monkeypatch):
    from omnirank.cli import main
    serve(rx, FakeWP())
    monkeypatch.delenv(wp.ENV_USER)
    assert main(["cms", "wordpress", "read", "--site", SITE]) == 2
    assert wp.ENV_USER in capsys.readouterr().err


def test_cli_plan_refuses_an_existing_out_file(rx, tmp_path, capsys):
    from omnirank.cli import main
    fake = FakeWP()
    serve(rx, fake)
    rep = tmp_path / "sweep.json"
    rep.write_text(json.dumps(report_with()))
    out = tmp_path / "plan.json"
    out.write_text("keep me")
    assert main(["cms", "wordpress", "plan", "--site", SITE, "--report", str(rep),
                 "--out", str(out)]) == 2
    assert out.read_text() == "keep me"
    assert fake.requests == []                       # refused before any request


def test_no_credentials_in_environment_of_child_output(rx, tmp_path):
    # the password must not be written anywhere under the project root
    applied(rx, tmp_path)
    for dirpath, _, files in os.walk(tmp_path):
        for name in files:
            with open(os.path.join(dirpath, name), encoding="utf-8") as handle:
                assert PASSWORD not in handle.read()


def test_bidi_overrides_never_reach_the_terminal(rx):
    fake = FakeWP("yoast", posts=1, pages=0)
    serve(rx, fake)
    edits = {"edits": [{"type": "posts", "id": 1, "field": "title",
                        "value": "safe\u202eevil"}]}
    plan = wpp.build_plan(client(), report_with(), edits=edits, types=("posts",),
                          max_items=10)
    assert plan["changes"] == [] and "bidi" in plan["skipped"][0]["reason"]
    assert "\u202e" not in wp.safe("a\u202eb\u2066c") and wp.safe("বাংলা") == "বাংলা"


def test_site_in_a_subdirectory(rx):
    base = "https://example.com/blog"
    fake = FakeWP("yoast", base=base, posts=1, pages=0)
    serve(rx, fake)
    c = wp.WpClient(wp.parse_site(base + "/"))
    data = wp.read_site(c, ("posts",), max_items=10)
    assert data["items"][0]["link"] == f"{base}/post-1/"
    assert all(r.url.path.startswith("/blog/wp-json/") for r in fake.requests)


def test_aioseo_apply_and_undo_use_aioseo_meta_data(rx, tmp_path):
    fake = FakeWP("aioseo")
    plan = make_plan(rx, fake, tmp_path, finding=None, edits={"edits": [
        {"type": "posts", "id": 1, "field": "description", "value": "নতুন বর্ণনা"}]})
    assert run_apply(plan, tmp_path)[0] == 0
    assert json.loads(fake.writes()[0].content) == {
        "aioseo_meta_data": {"description": "নতুন বর্ণনা"}}
    assert fake.item("posts", 1)["aioseo_meta_data"]["description"] == "নতুন বর্ণনা"
    assert run_undo(tmp_path)[0] == 0
    assert fake.item("posts", 1)["aioseo_meta_data"]["description"] == ""


def test_a_tampered_journal_key_is_refused_by_undo(rx, tmp_path):
    fake = applied(rx, tmp_path)
    jfile = next((tmp_path / ".omnirank/journal/cms-wordpress").glob("*.json"))
    data = json.loads(jfile.read_text())
    data["changes"][0]["key"] = "_wp_page_template"
    jfile.write_text(json.dumps(data))
    code, _, err = run_undo(tmp_path)
    assert code == 2 and len(fake.writes()) == 1 and "edited" in err


def test_an_edit_equal_to_the_current_value_is_not_planned(rx):
    fake = FakeWP("yoast", posts=1, pages=0)
    fake.item("posts", 1)["meta"]["_yoast_wpseo_title"] = "Same"
    serve(rx, fake)
    plan = wpp.build_plan(client(), report_with(), edits={"edits": [
        {"type": "posts", "id": 1, "field": "title", "value": "Same"}]}, types=("posts",),
        max_items=10)
    assert plan["changes"] == [] and "already" in plan["skipped"][0]["reason"]


def _journal(tmp_path):
    return json.loads(next((tmp_path / ".omnirank/journal/cms-wordpress").glob("*.json"))
                      .read_text())


def test_failed_write_is_journaled_from_the_read_back(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    fake.hostile[("POST", "/wp-json/wp/v2/posts/1")] = httpx.Response(500, json={})
    assert run_apply(plan, tmp_path)[0] == 2
    data = _journal(tmp_path)
    # superseded by the security review: an uncertain POST is decided by reading it back
    assert data["changes"][0]["status"] == "not-applied"
    assert data["status"] == "nothing-applied"


def test_a_timeout_after_the_server_applied_is_read_back_and_undoable(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)

    def applied_then_timeout(request):
        fake.hostile.pop(("POST", "/wp-json/wp/v2/posts/1"))
        fake(request)
        fake.requests.pop()                     # the same request, recorded once already
        raise httpx.ReadTimeout("timed out", request=request)
    fake.hostile[("POST", "/wp-json/wp/v2/posts/1")] = applied_then_timeout
    assert run_apply(plan, tmp_path)[0] == 0                         # committed + verified
    assert len(fake.writes()) == 1                                   # not retried
    data = _journal(tmp_path)
    assert data["changes"][0]["status"] == "applied" and data["status"] == "applied"
    assert fake.item("posts", 1)["meta"]["_yoast_wpseo_canonical"] == f"{SITE}/post-1/"
    assert run_undo(tmp_path)[0] == 0
    assert fake.item("posts", 1)["meta"]["_yoast_wpseo_canonical"] == ""
