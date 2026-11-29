"""Security review round 1: truthful journal on partial failures, late (just-before-POST)
preconditions, unexpected read-backs, validated plan links, safe prompts."""
# ruff: noqa: F811  (the shared fixtures are imported, then requested by name)
from __future__ import annotations

import io
import json

import httpx
import pytest
from omnirank.cms import wordpress as wp
from omnirank.cms import wordpress_apply as wpa
from omnirank.cms import wordpress_plan as wpp

from tests._wp_fake import SITE, FakeWP
from tests.test_cms_wordpress import (  # noqa: F401  (fixtures are used by name)
    Tty,
    client,
    env,
    make_plan,
    run_apply,
    run_undo,
    rx,
)

POST1 = ("POST", "/wp-json/wp/v2/posts/1")
GET1 = ("GET", "/wp-json/wp/v2/posts/1")
KEY = "_yoast_wpseo_canonical"
LINK = f"{SITE}/post-1/"


def journal(tmp_path) -> dict:
    return json.loads(next((tmp_path / ".omnirank/journal/cms-wordpress").glob("*.json"))
                      .read_text())


def commit_then(fake, response):
    """The server applies the write (PHP committed), then answers ``response``."""
    def handler(request):
        fake.hostile.pop(POST1)
        fake(request)
        fake.requests.pop()
        if isinstance(response, Exception):
            raise response
        return response
    fake.hostile[POST1] = handler


def get_failing_after_post(fake):
    """GET works until a POST has been sent; then the read-back fails."""
    def handler(request):
        if fake.writes():
            return httpx.Response(500, json={"message": "read-back broke"})
        fake.hostile.pop(GET1)
        try:
            return fake(request)
        finally:
            fake.hostile[GET1] = handler
    fake.hostile[GET1] = handler


# --- I1: an uncertain POST is `unknown`, then decided by a read-back ---------------------------

@pytest.mark.parametrize("answer", [
    httpx.Response(502, json={"message": "bad gateway"}),
    httpx.Response(504, text="gateway timeout"),
    httpx.Response(200, headers={"Content-Type": "text/html"},
                   content=b"<b>Notice</b>: undefined index"),
])
def test_committed_write_with_a_bad_answer_is_journaled_applied(rx, tmp_path, answer):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    commit_then(fake, answer)
    run_apply(plan, tmp_path)
    assert len(fake.writes()) == 1                                        # never retried
    assert fake.item("posts", 1)["meta"][KEY] == LINK
    data = journal(tmp_path)
    assert data["changes"][0]["status"] == "applied" and data["status"] == "applied"
    assert run_undo(tmp_path)[0] == 0
    assert fake.item("posts", 1)["meta"][KEY] == ""


def test_timeout_after_commit_is_applied_after_read_back(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    commit_then(fake, httpx.ReadTimeout("timed out"))
    run_apply(plan, tmp_path)
    assert journal(tmp_path)["changes"][0]["status"] == "applied"


def test_uncommitted_5xx_is_not_applied_after_read_back(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    fake.hostile[POST1] = httpx.Response(503, json={"message": "down"})
    assert run_apply(plan, tmp_path)[0] == 2
    data = journal(tmp_path)
    assert data["changes"][0]["status"] == "not-applied"
    assert data["status"] == "nothing-applied"


def test_failed_read_back_after_a_2xx_stays_unknown_and_undo_verifies(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    get_failing_after_post(fake)
    code, _, _ = run_apply(plan, tmp_path)
    assert code == 2 and len(fake.writes()) == 1
    data = journal(tmp_path)
    assert data["changes"][0]["status"] == "unknown" and data["status"] == "applied"
    fake.hostile.clear()
    assert run_undo(tmp_path)[0] == 0
    assert fake.item("posts", 1)["meta"][KEY] == ""
    assert journal(tmp_path)["status"] == "undone"


def test_failed_read_back_after_a_5xx_stays_unknown(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    fake.hostile[POST1] = httpx.Response(502, json={})
    get_failing_after_post(fake)
    assert run_apply(plan, tmp_path)[0] == 2
    data = journal(tmp_path)
    assert data["changes"][0]["status"] == "unknown" and data["status"] == "applied"


def test_unknown_entry_still_at_before_is_closed_without_a_write(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    fake.hostile[POST1] = httpx.Response(502, json={})          # not committed
    get_failing_after_post(fake)
    assert run_apply(plan, tmp_path)[0] == 2
    assert journal(tmp_path)["changes"][0]["status"] == "unknown"
    fake.hostile.clear()
    code, _, err = run_undo(tmp_path)
    assert code == 0, err
    assert len(fake.writes()) == 1                               # only the original attempt
    data = journal(tmp_path)
    assert data["changes"][0]["status"] == "undone" and data["status"] == "undone"
    assert run_undo(tmp_path)[0] == 2                            # --last no longer picks it


# --- I2: a read-back that is neither before nor after -------------------------------------------

def normalising(fake, field_key, stored):
    def handler(request):
        fake.hostile.pop(POST1)
        fake(request)
        fake.requests.pop()
        fake.item("posts", 1)["meta"][field_key] = stored
        fake.hostile[POST1] = handler
        return httpx.Response(200, json={})
    fake.hostile[POST1] = handler


def test_normalised_value_is_recorded_warned_and_undoable(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path, finding=None, edits={"edits": [
        {"type": "posts", "id": 1, "field": "title", "value": "Tom & Jerry"}]})
    normalising(fake, "_yoast_wpseo_title", "Tom &amp; Jerry")
    _, out, err = run_apply(plan, tmp_path)
    assert "&amp;" in out + err and "differs" in (out + err)
    entry = journal(tmp_path)["changes"][0]
    assert entry["status"] == "modified-unexpected" and entry["actual"] == "Tom &amp; Jerry"
    assert journal(tmp_path)["status"] == "applied"
    fake.hostile.clear()
    assert run_undo(tmp_path)[0] == 0
    assert fake.item("posts", 1)["meta"]["_yoast_wpseo_title"] == ""


def test_actual_value_in_journal_is_validated_by_undo(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path, finding=None, edits={"edits": [
        {"type": "posts", "id": 1, "field": "title", "value": "A & B"}]})
    normalising(fake, "_yoast_wpseo_title", "A &amp; B")
    run_apply(plan, tmp_path)
    jfile = next((tmp_path / ".omnirank/journal/cms-wordpress").glob("*.json"))
    data = json.loads(jfile.read_text())
    data["changes"][0]["actual"] = 5
    jfile.write_text(json.dumps(data))
    fake.hostile.clear()
    assert run_undo(tmp_path)[0] == 2 and len(fake.writes()) == 1


# --- I3: the precondition is re-checked immediately before each POST -------------------------

class Hook(Tty):
    """An interactive terminal whose answer arrives after someone edited the site."""

    def __init__(self, on_read, answer="y\n"):
        super().__init__(answer, tty=True)
        self.on_read = on_read

    def readline(self, *a):
        self.on_read()
        return super().readline(*a)


def test_edit_between_prompt_and_send_is_refused(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)

    def human():
        fake.item("posts", 1)["meta"][KEY] = f"{SITE}/human/"
    out, err = io.StringIO(), io.StringIO()
    code = wpa.apply_plan(client(), plan, root=tmp_path, send=True, yes=False, out=out,
                          err=err, stdin=Hook(human), max_changes=50)
    assert code != 0 and fake.writes() == []
    assert "changed" in err.getvalue()
    assert fake.item("posts", 1)["meta"][KEY] == f"{SITE}/human/"
    assert journal(tmp_path)["changes"][0]["status"] == "refused"


def test_undo_edit_between_prompt_and_send_is_refused(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    assert run_apply(plan, tmp_path)[0] == 0

    def human():
        fake.item("posts", 1)["meta"][KEY] = f"{SITE}/human/"
    out, err = io.StringIO(), io.StringIO()
    code = wpa.undo(client(), root=tmp_path, journal_id=None, last=True, send=True,
                    yes=False, out=out, err=err, stdin=Hook(human))
    assert code != 0 and len(fake.writes()) == 1
    assert fake.item("posts", 1)["meta"][KEY] == f"{SITE}/human/"
    assert journal(tmp_path)["status"] == "applied"


# --- I4 / M1 / M2: validated links, safe prompts ----------------------------------------------

@pytest.mark.parametrize("link", ["https://evil.example.net/x/", f"{SITE}/\u202eabc/",
                                  f"{SITE}/" + "a" * 3000, 7, "http://example.com/post-1/",
                                  "https://u@example.com/post-1/", f"{SITE}/a\x85b/"])
def test_plan_link_is_validated(rx, tmp_path, link):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    plan["changes"][0]["link"] = link
    with pytest.raises(wp.WpError, match="link"):
        wpa.validate_plan(plan, wp.parse_site(SITE))
    assert run_apply(plan, tmp_path)[0] == 2 and fake.writes() == []


@pytest.mark.parametrize("ch", ["\u202e", "\u200e", "\u200f", "\u061c", "\ufeff", "\u2066",
                                "\x9b", "\x1b", "\x85"])
def test_safe_strips_bidi_format_and_control_characters(ch):
    assert ch not in wp.safe(f"a{ch}b")


def test_bengali_joiners_survive_display_and_validation():
    text = "র\u200d্যাব \u200cক"                     # ZWJ/ZWNJ are part of Bengali writing
    assert wp.safe(text) == text
    assert wpp.validate_value("title", text, wp.parse_site(SITE)) is None
    for bad in ("a\u200fb", "a\u061cb", "a\ufeffb"):
        assert wpp.validate_value("title", bad, wp.parse_site(SITE)) is not None


def test_server_before_value_with_bidi_is_not_printed_raw(rx, tmp_path):
    fake = FakeWP("yoast")
    fake.item("posts", 1)["meta"]["_yoast_wpseo_title"] = "evil\u202eetirw\u200f"
    plan = make_plan(rx, fake, tmp_path, finding=None, edits={"edits": [
        {"type": "posts", "id": 1, "field": "title", "value": "Clean"}]})
    _, out, _ = run_apply(plan, tmp_path, send=False, yes=False)
    assert "\u202e" not in out and "\u200f" not in out
    assert run_apply(plan, tmp_path)[0] == 0
    _, out, _ = run_undo(tmp_path, send=False)
    assert "\u202e" not in out and "\u200f" not in out and "Dry run" in out
    assert "\\u202e" in out                                  # shown escaped, not hidden


# --- M3, M8 ---------------------------------------------------------------------------------

def test_register_hint_matches_the_docs_snippet():
    assert "current_user_can('edit_post', $post_id)" in wp.REGISTER_HINT


def test_unverified_key_status_is_printed_in_plan_and_apply(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    assert "UNVERIFIED" in wpp.format_plan(plan)
    _, out, _ = run_apply(plan, tmp_path, send=False, yes=False)
    assert "UNVERIFIED" in out


def test_ip_literal_sites_are_accepted_and_documented():
    assert wp.parse_site("https://192.0.2.10").host == "192.0.2.10"
    from pathlib import Path
    doc = (Path(__file__).resolve().parents[1] / "docs/cms/wordpress.md").read_text()
    assert "IP" in doc and "MCP" in doc and "SSRF" in doc


def test_a_failed_restore_of_an_unknown_change_keeps_the_journal_open(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    get_failing_after_post(fake)
    assert run_apply(plan, tmp_path)[0] == 2
    assert journal(tmp_path)["changes"][0]["status"] == "unknown"
    fake.hostile.clear()
    fake.hostile[POST1] = httpx.Response(500, json={"message": "down"})
    assert run_undo(tmp_path)[0] == 2
    data = journal(tmp_path)
    assert data["changes"][0]["status"] == "unknown" and data["status"] == "applied"
    assert fake.item("posts", 1)["meta"][KEY] == LINK
