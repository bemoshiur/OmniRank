"""Read-only git queries never run a repository-configured program.

A repository's .git/config can name a clean/smudge filter (or a process filter)
that `git status` runs on any stat-dirty file. apply's dirtiness check runs in
the read-only `apply_preview` MCP tool and in `apply` dry-runs, so it must
answer from plumbing that never consults filters, diff or merge drivers.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest
from omnirank.apply import engine
from omnirank.connect import indexnow

from tests.test_apply_engine import PAGE, candidate, git, git_repo


def _armed(root: Path, kind: str = "clean") -> Path:
    """Arm `root` so that any filter run creates PWNED next to it."""
    pwned = root.parent / "PWNED"
    (root / ".gitattributes").write_text("*.html filter=evil\n*.txt filter=evil\n")
    command = f"sh -c 'touch {pwned}; cat'"
    git(root, "config", f"filter.evil.{kind}", command)
    git(root, "config", "filter.evil.smudge", command)
    git(root, "config", "diff.evil.textconv", command)
    git(root, "config", "diff.evil.command", command)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "attrs")
    if pwned.exists():
        pwned.unlink()      # the commit itself ran the filter; reset the trap
    return pwned


def _touch(path: Path) -> None:
    later = time.time() + 5
    os.utime(path, (later, later))


@pytest.mark.parametrize("kind", ["clean", "process"])
def test_dirty_reason_never_runs_a_filter(tmp_path, kind):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    pwned = _armed(root, kind)
    _touch(root / "index.html")
    assert engine._Git(root).dirty_reason("index.html") is None
    assert not pwned.exists()


def test_decide_never_runs_a_filter(tmp_path):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    pwned = _armed(root)
    _touch(root / "index.html")
    decision = engine.decide(root, [candidate(root, "index.html")])
    assert [c.path for c in decision.changes] == ["index.html"]
    assert not pwned.exists()


def test_dirty_elsewhere_never_runs_a_filter(tmp_path):
    root = git_repo(tmp_path / "p", {"index.html": PAGE, "keep.txt": "x\n", "a.md": "a\n"})
    pwned = _armed(root)
    _touch(root / "keep.txt")
    (root / "keep.txt").write_text("y\n")       # same size, filtered: not compared
    _touch(root / "a.md")
    assert engine.dirty_elsewhere(root, ["index.html"]) is False
    assert not pwned.exists()
    (root / "a.md").write_text("b\n")
    assert engine.dirty_elsewhere(root, ["index.html"]) is True
    assert not pwned.exists()


def test_real_edits_are_still_dirty_without_running_filters(tmp_path):
    root = git_repo(tmp_path / "p", {"index.html": PAGE, "b.html": PAGE})
    pwned = _armed(root)
    (root / "index.html").write_text(PAGE.replace("Home", "Draft"))
    assert "uncommitted" in engine._Git(root).dirty_reason("index.html")
    (root / "b.html").write_text(PAGE.replace("Home", "Staged"))
    git(root, "add", "b.html")
    pwned.unlink(missing_ok=True)       # `git add` (the test's own) ran it
    assert "uncommitted" in engine._Git(root).dirty_reason("b.html")
    (root / "new.html").write_text(PAGE)
    assert "untracked" in engine._Git(root).dirty_reason("new.html")
    assert not pwned.exists()


def test_crlf_checkout_of_an_lf_blob_is_not_dirty(tmp_path):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    (root / "index.html").write_bytes(PAGE.replace("\n", "\r\n").encode())
    git(root, "config", "core.autocrlf", "true")
    assert engine._Git(root).dirty_reason("index.html") is None


def test_git_children_disable_hooks_and_lazy_fetch(monkeypatch, tmp_path):
    calls = []

    def fake(cmd, **kw):
        calls.append((cmd, kw))
        return subprocess.CompletedProcess(cmd, 1, b"", b"x")

    monkeypatch.setattr(engine.subprocess, "run", fake)
    engine._Git(tmp_path).run("ls-files")
    cmd, kw = calls[0]
    assert "core.hooksPath=/dev/null" in cmd and "core.fsmonitor=false" in cmd
    assert kw["env"]["GIT_NO_LAZY_FETCH"] == "1"
    seen = []
    with pytest.raises(indexnow.IndexNowError):
        indexnow.changed_files(tmp_path, "HEAD~1",
                               runner=lambda cmd, **kw: seen.append((cmd, kw)) or
                               subprocess.CompletedProcess(cmd, 1, b"", b""))
    cmd, kw = seen[0]
    assert "core.hooksPath=/dev/null" in cmd and "core.fsmonitor=false" in cmd
    assert kw["env"]["GIT_NO_LAZY_FETCH"] == "1"


def test_indexnow_changed_files_never_runs_a_filter(tmp_path):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    pwned = _armed(root)
    (root / "index.html").write_text(PAGE.replace("Home", "Next"))
    git(root, "commit", "-qam", "next")
    pwned.unlink(missing_ok=True)
    _touch(root / "index.html")
    got = indexnow.changed_files(root, "HEAD~1")
    assert got["changed"] == ["index.html"]
    assert not pwned.exists()
