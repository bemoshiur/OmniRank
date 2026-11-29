"""Write confirmation: print exactly what will be sent, y/N, --yes, non-TTY refusal, action log."""
import io
import json
import os

import pytest
import respx
from omnirank.connect.confirm import (
    ActionLog,
    ConfirmError,
    WriteAction,
    confirm_and_run,
)


@pytest.fixture(autouse=True)
def _no_network():
    """Every request must be mocked: an unmocked one raises instead of leaving the machine."""
    with respx.mock(assert_all_called=False):
        yield

TOKEN = "ya29.a0AfB_byC3kLmN0pQrStUvWxYz-1234567890_abcdefghijKLMNOPQRS"
REFRESH = "1//0gAbCdEfGhIjKlMnOpQrStUvWxYzAbCdEfGhIjKlMnOp-qrs_tuv"


def action(body=None):
    return WriteAction(
        connector="gsc", action="sitemaps.submit", method="PUT",
        url="https://www.googleapis.com/webmasters/v3/sites/https%3A%2F%2Fex.com%2F/sitemaps/"
            "https%3A%2F%2Fex.com%2Fsitemap.xml",
        body=body, scopes=("https://www.googleapis.com/auth/webmasters",),
        summary="Submit sitemap https://ex.com/sitemap.xml to property https://ex.com/")


class Run:
    def __init__(self, tmp_path, *, send=True, yes=False, tty=True, answer="", result=None,
                 fail=None):
        self.out, self.err = io.StringIO(), io.StringIO()
        self.executed = 0
        self.log = ActionLog(tmp_path)

        def execute():
            self.executed += 1
            if fail:
                raise fail
            return result if result is not None else {}

        self.code = confirm_and_run(
            action({"note": f"Bearer {TOKEN}"}), send=send, yes=yes, log=self.log,
            execute=execute, out=self.out, err=self.err, stdin=io.StringIO(answer),
            isatty=lambda: tty, now=lambda: "2026-11-29T00:00:00Z")

    def entries(self):
        path = self.log.path
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]


def test_dry_run_is_the_default_prints_and_sends_nothing(tmp_path):
    r = Run(tmp_path, send=False, tty=True, answer="y\n")
    assert r.code == 0 and r.executed == 0
    text = r.out.getvalue()
    assert "PUT https://www.googleapis.com/webmasters/v3/sites/" in text
    assert "Submit sitemap https://ex.com/sitemap.xml" in text
    assert "auth/webmasters" in text
    assert "Dry run: nothing was sent" in text and "--send" in text
    assert r.entries() == []


def test_prompt_y_sends_and_logs(tmp_path):
    r = Run(tmp_path, answer="y\n", result={"ok": 1})
    assert r.code == 0 and r.executed == 1
    assert "[y/N]" in r.out.getvalue()
    outcomes = [e["outcome"] for e in r.entries()]
    assert outcomes == ["approved", "sent"]
    e = r.entries()[-1]
    assert e["connector"] == "gsc" and e["action"] == "sitemaps.submit"
    assert e["method"] == "PUT" and e["url"].startswith("https://www.googleapis.com/")
    assert e["ts"] == "2026-11-29T00:00:00Z"


@pytest.mark.parametrize("answer", ["\n", "n\n", "N\n", "nope\n", "", "yess\n", " \n"])
def test_anything_but_y_or_yes_declines(tmp_path, answer):
    r = Run(tmp_path, answer=answer)
    assert r.executed == 0
    assert r.code == 1
    assert [e["outcome"] for e in r.entries()] == ["declined"]


@pytest.mark.parametrize("answer", ["y\n", "Y\n", "yes\n", " YES \n"])
def test_y_and_yes_are_accepted(tmp_path, answer):
    assert Run(tmp_path, answer=answer).executed == 1


def test_non_tty_without_yes_refuses_exit_2_and_never_sends(tmp_path):
    r = Run(tmp_path, tty=False, answer="y\n")
    assert r.code == 2 and r.executed == 0
    assert "not a terminal" in r.err.getvalue() and "--yes" in r.err.getvalue()
    assert "PUT https://www.googleapis.com" in r.out.getvalue()      # still printed first
    assert [e["outcome"] for e in r.entries()] == ["refused"]


def test_yes_skips_the_prompt_but_not_the_print(tmp_path):
    r = Run(tmp_path, tty=False, yes=True)
    assert r.code == 0 and r.executed == 1
    assert "PUT https://www.googleapis.com" in r.out.getvalue()
    assert "[y/N]" not in r.out.getvalue()


def test_failure_is_logged_and_exit_2(tmp_path):
    from omnirank.connect.http import ApiError
    r = Run(tmp_path, yes=True, fail=ApiError(f"HTTP 403 Bearer {TOKEN}", 403))
    assert r.code == 2
    entries = r.entries()
    assert [e["outcome"] for e in entries] == ["approved", "failed"]
    assert entries[-1]["status"] == 403
    assert TOKEN not in r.err.getvalue()


def test_no_secret_reaches_stdout_stderr_or_the_log(tmp_path):
    r = Run(tmp_path, yes=True, result={"refresh_token": REFRESH})
    everything = r.out.getvalue() + r.err.getvalue() + r.log.path.read_text()
    assert TOKEN not in everything and REFRESH not in everything


def test_log_is_inside_root_dot_omnirank_and_appends(tmp_path):
    Run(tmp_path, yes=True)
    Run(tmp_path, yes=True)
    log = tmp_path / ".omnirank" / "connect-log.jsonl"
    assert log.exists()
    assert len(log.read_text().splitlines()) == 4


def test_symlinked_dot_omnirank_is_refused_and_nothing_is_sent(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    root = tmp_path / "proj"
    root.mkdir()
    os.symlink(elsewhere, root / ".omnirank")
    log = ActionLog(root)
    sent = []
    with pytest.raises(ConfirmError, match="is a symlink; refusing"):
        confirm_and_run(action(), send=True, yes=True, log=log,
                        execute=lambda: sent.append(1) or {}, out=io.StringIO(),
                        err=io.StringIO(), stdin=io.StringIO(), isatty=lambda: True)
    assert sent == []
    assert not (elsewhere / "connect-log.jsonl").exists()


def test_symlinked_log_file_is_refused(tmp_path):
    (tmp_path / ".omnirank").mkdir()
    target = tmp_path / "target.txt"
    target.write_text("")
    os.symlink(target, tmp_path / ".omnirank" / "connect-log.jsonl")
    with pytest.raises(ConfirmError, match="is a symlink; refusing"):
        ActionLog(tmp_path).append({"outcome": "x"})
    assert target.read_text() == ""


def test_render_is_unicode_safe():
    a = WriteAction(connector="gsc", action="x", method="PUT", url="https://ex.com/বাংলা",
                    body={"q": "বাংলা"}, summary="বাংলা সাইট")
    text = a.render()
    assert "বাংলা সাইট" in text and "বাংলা" in text


UNSAFE = ["\x1b", "\x07", "\x85", "\x9b", "\u202e", "\u2066", "\u200e", "\u200f", "\u061c",
          "\ufeff"]


@pytest.mark.parametrize("ch", UNSAFE)
def test_render_strips_control_and_bidi_characters_from_every_field(ch):
    a = WriteAction(connector="wordpress", action="x", method="POST",
                    url=f"https://ex.com/a{ch}b", body={"title": f"x{ch}y"},
                    summary=f"Set {ch}title")
    text = a.render()
    assert ch not in text
    assert "Set ?title" in text and "https://ex.com/a?b" in text
    if ch not in ("\x1b", "\x07"):           # json.dumps already escapes C0
        assert f"x\\u{ord(ch):04x}y" in text  # body: escaped, still the exact JSON value


def test_render_keeps_bengali_joiners():
    text = "র\u200d্যাব \u200cক"
    a = WriteAction(connector="wordpress", action="x", method="POST", url="https://ex.com/",
                    body={"title": text}, summary=text)
    assert a.render().count(text) == 2


@pytest.mark.parametrize("ch", UNSAFE)
def test_action_log_has_no_raw_control_or_bidi_characters(tmp_path, ch):
    ActionLog(tmp_path).append({"summary": f"a{ch}b", "body": {"v": f"c{ch}d"}})
    raw = (tmp_path / ".omnirank" / "connect-log.jsonl").read_text(encoding="utf-8")
    assert ch not in raw
