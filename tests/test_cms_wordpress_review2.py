"""Security re-review: conflicts after a failed POST, escaped result output, crash-safe journal,
no-cache read-backs, sanitised undo read-backs. Invisible characters are built with chr()."""
# ruff: noqa: F811  (the shared fixtures are imported, then requested by name)
from __future__ import annotations

import io
import json

import httpx
import pytest
from omnirank.cms import wordpress_apply as wpa
from omnirank.connect import confirm
from omnirank.connect.confirm import ActionLog, WriteAction, confirm_and_run

from tests._wp_fake import SITE, FakeWP
from tests.test_cms_wordpress import (  # noqa: F401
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
RLO, CSI, ESC = chr(0x202E), chr(0x9B), chr(0x1B)


def journal(tmp_path) -> dict:
    return json.loads(next((tmp_path / ".omnirank/journal/cms-wordpress").glob("*.json"))
                      .read_text())


def log_outcomes(tmp_path) -> list[str]:
    return [json.loads(x)["outcome"]
            for x in (tmp_path / ".omnirank/connect-log.jsonl").read_text().splitlines()]


def commit_then(fake, response, stored=None):
    def handler(request):
        fake.hostile.pop(POST1)
        fake(request)
        fake.requests.pop()
        if stored is not None:
            fake.item("posts", 1)["meta"][KEY] = stored
        if isinstance(response, BaseException):
            raise response
        return response
    fake.hostile[POST1] = handler


# --- N1: a failed POST with a third value is a conflict, never undoable ------------------------

def test_failed_post_and_a_human_edit_is_a_conflict_not_undoable(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    human = f"{SITE}/human-choice/"

    def handler(request):
        fake.item("posts", 1)["meta"][KEY] = human
        return httpx.Response(409, json={"code": "conflict", "message": "locked"})
    fake.hostile[POST1] = handler
    code, out, err = run_apply(plan, tmp_path)
    assert code != 0 and "Sent." not in out
    assert "human-choice" in err
    assert log_outcomes(tmp_path)[-1] == "failed"
    data = journal(tmp_path)
    assert data["changes"][0]["status"] == "conflict"
    assert data["status"] != "applied"
    fake.hostile.clear()
    run_undo(tmp_path)
    assert fake.item("posts", 1)["meta"][KEY] == human              # never clobbered


def test_committed_but_error_answer_exits_0_with_a_warning(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    commit_then(fake, httpx.Response(502, json={"message": "bad gateway"}))
    code, _, err = run_apply(plan, tmp_path)
    assert code == 0 and "WAS written" in err
    assert log_outcomes(tmp_path)[-1] == "sent"


def test_modified_unexpected_needs_explicit_confirmation_to_undo(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path, finding=None, edits={"edits": [
        {"type": "posts", "id": 1, "field": "title", "value": "Tom & Jerry"}]})

    def normalise(request):
        fake.hostile.pop(POST1)
        fake(request)
        fake.requests.pop()
        fake.item("posts", 1)["meta"]["_yoast_wpseo_title"] = "Tom &amp; Jerry"
        return httpx.Response(200, json={})
    fake.hostile[POST1] = normalise
    assert run_apply(plan, tmp_path)[0] == 0
    out, err = io.StringIO(), io.StringIO()
    code = wpa.undo(client(), root=tmp_path, journal_id=None, last=True, send=True,
                    yes=False, out=out, err=err, stdin=Tty(tty=False))
    assert code == 2 and len(fake.writes()) == 1                   # refused, nothing sent
    assert "Tom &amp; Jerry" in out.getvalue() and "stored" in out.getvalue()
    out = io.StringIO()
    code = wpa.undo(client(), root=tmp_path, journal_id=None, last=True, send=True,
                    yes=False, out=out, err=err, stdin=Tty("y\n", tty=True))
    assert code == 0 and fake.item("posts", 1)["meta"]["_yoast_wpseo_title"] == ""


# --- N2/N6: no raw unsafe characters on stdout, from any connector ------------------------------

def test_server_stored_value_with_bidi_and_c1_never_reaches_stdout_raw(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    commit_then(fake, httpx.Response(200, json={}), stored=LINK + RLO + CSI + "31m" + ESC + "[2J")
    _code, out, err = run_apply(plan, tmp_path)
    for ch in (RLO, CSI, ESC):
        assert ch not in out and ch not in err
    assert journal(tmp_path)["changes"][0]["status"] == "modified-unexpected"


def test_confirm_result_is_escaped(tmp_path):
    out = io.StringIO()
    action = WriteAction(connector="x", action="y", method="POST", url="https://e.com/",
                         summary="s", body={"a": 1})
    code = confirm_and_run(action, send=True, yes=True, log=ActionLog(tmp_path),
                           execute=lambda: {"stored": "a" + RLO + "b" + CSI + "c" + chr(0x2028)},
                           out=out, err=io.StringIO(), stdin=Tty(tty=False))
    text = out.getvalue()
    assert code == 0
    for ch in (RLO, CSI, chr(0x2028)):
        assert ch not in text
    assert "\\u202e" in text and "\\u009b" in text


@pytest.mark.parametrize("cp", [0x2028, 0x2029, 0x200B, 0x2060, 0x2064, 0xFFF9, 0xFFFB,
                                0xE0001, 0xE007F])
def test_extended_unsafe_set(cp, tmp_path):
    ch = chr(cp)
    a = WriteAction(connector="x", action="y", method="POST", url=f"https://e.com/{ch}",
                    summary=f"s{ch}", body={"v": f"a{ch}b"})
    text = a.render()
    assert ch not in text
    body_line = next(line for line in text.split("\n") if '"v"' in line)
    assert json.loads("{" + body_line.strip() + "}")["v"] == f"a{ch}b"   # exact JSON value
    ActionLog(tmp_path).append({"v": f"a{ch}b"})
    raw = (tmp_path / ".omnirank/connect-log.jsonl").read_text(encoding="utf-8")
    assert ch not in raw and json.loads(raw.splitlines()[-1])["v"] == f"a{ch}b"


@pytest.mark.parametrize("cp", [0x200C, 0x200D, 0xFE0F])
def test_joiners_and_emoji_selector_are_kept(cp):
    ch = chr(cp)
    assert confirm.strip_unsafe(f"a{ch}b") == f"a{ch}b"


# --- N3: a hard crash after the POST leaves an undoable journal --------------------------------

class Crash(BaseException):
    pass


def test_crash_after_the_post_leaves_an_undoable_journal(rx, tmp_path, monkeypatch):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    commit_then(fake, Crash())
    real = wpa.jmod.save
    dead = {"v": False}

    def save(path, data):
        if dead["v"]:
            return                                   # the process is gone: nothing reaches disk
        real(path, data)
        if any(c.get("status") == "unknown" for c in data["changes"]):
            dead["v"] = True
    monkeypatch.setattr(wpa.jmod, "save", save)
    with pytest.raises(Crash):
        run_apply(plan, tmp_path)
    monkeypatch.setattr(wpa.jmod, "save", real)
    data = journal(tmp_path)
    assert data["changes"][0]["status"] == "unknown" and data["status"] == "in-progress"
    fake.hostile.clear()
    assert run_undo(tmp_path)[0] == 0
    assert fake.item("posts", 1)["meta"][KEY] == ""
    assert journal(tmp_path)["status"] == "undone"


# --- N4: no-cache read-backs; a 2xx followed by the old value is unknown ------------------------

def test_reads_ask_for_no_cache(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    run_apply(plan, tmp_path)
    gets = [r for r in fake.requests if r.method == "GET" and r.url.path.endswith("/posts/1")]
    assert gets and all(r.headers.get("Cache-Control") == "no-cache" for r in gets)


def test_2xx_then_old_value_is_unknown_not_not_applied(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    fake.hostile[POST1] = lambda r: httpx.Response(200, json={})   # discarded or stale cache
    code, _, err = run_apply(plan, tmp_path)
    assert code == 2 and "UNKNOWN" in err
    data = journal(tmp_path)
    assert data["changes"][0]["status"] == "unknown" and data["status"] == "applied"
    fake.hostile.clear()
    assert run_undo(tmp_path)[0] == 0 and len(fake.writes()) == 1   # closed, no write
    assert journal(tmp_path)["status"] == "undone"


def test_unreadable_read_back_says_unverifiable(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)

    def handler(request):
        fake.hostile.pop(POST1)
        fake(request)
        fake.requests.pop()
        fake.item("posts", 1)["meta"][KEY] = 12345
        return httpx.Response(200, json={})
    fake.hostile[POST1] = handler
    code, _, err = run_apply(plan, tmp_path)
    assert code == 2 and "unverifiable" in err
    assert journal(tmp_path)["changes"][0]["status"] == "unknown"


# --- N5: undo meeting its own sanitised read-back stays restorable ------------------------------

def test_undo_sanitised_read_back_is_recorded_and_restorable(rx, tmp_path):
    fake = FakeWP("yoast")
    original = f"{SITE}/a?x=1&y=2"
    fake.item("posts", 1)["meta"][KEY] = original
    plan = make_plan(rx, fake, tmp_path, finding=None, edits={"edits": [
        {"type": "posts", "id": 1, "field": "canonical", "value": LINK}]})
    assert run_apply(plan, tmp_path)[0] == 0

    def sanitising(request):
        body = json.loads(request.content)
        fake.item("posts", 1)["meta"][KEY] = body["meta"][KEY].replace("&", "&amp;")
        return httpx.Response(200, json={})
    fake.hostile[POST1] = sanitising
    code, _out, err = run_undo(tmp_path)
    assert code != 0 and "&amp;" in err
    entry = journal(tmp_path)["changes"][0]
    assert entry["status"] == "modified-unexpected"
    assert entry["actual"] == f"{SITE}/a?x=1&amp;y=2"
    fake.hostile.clear()
    assert run_undo(tmp_path)[0] == 0                       # not stuck as a conflict
    assert fake.item("posts", 1)["meta"][KEY] == original


def test_failed_restore_with_a_human_edit_is_a_conflict(rx, tmp_path):
    fake = FakeWP("yoast")
    plan = make_plan(rx, fake, tmp_path)
    assert run_apply(plan, tmp_path)[0] == 0
    human = f"{SITE}/human-choice/"

    def handler(request):
        fake.item("posts", 1)["meta"][KEY] = human
        return httpx.Response(409, json={"code": "conflict", "message": "locked"})
    fake.hostile[POST1] = handler
    code, _, err = run_undo(tmp_path)
    assert code != 0 and "human-choice" in err
    assert journal(tmp_path)["changes"][0]["status"] == "conflict"
    fake.hostile.clear()
    run_undo(tmp_path)
    assert fake.item("posts", 1)["meta"][KEY] == human
