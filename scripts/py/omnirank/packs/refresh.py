"""The "refresh" warning: ``updated`` was bumped but the body text did not really change.

For each post with an ``updated`` field the history is walked (working tree, then the last
few commits that touched the file) to find the version the current ``updated`` value
replaced. If the body now is identical to that version (whitespace aside) the date claims a
change that did not happen. A body that differs by only a few tokens is reported as
advice. Nothing is ever suggested as a substitute: the only remedies are "revert the date"
or "make the update real".

Skipped, with a note, when git is unavailable, the directory is not inside a work tree, or
git is switched off. Limit: any non-trivial body change passes; this check cannot judge
whether an edit was meaningful, only whether there was one.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from collections import Counter
from pathlib import Path

from .blog import _pick
from .frontmatter import split
from .mdscan import normalise_body
from .model import ADVICE, WARNING

HISTORY = 8
TRIVIAL_TOKENS = 5
MAX_POSTS = 500
TIMEOUT = 20


class _GitFailed(Exception):
    pass


def _git(top: Path, *args: str) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0",
           "LC_ALL": "C"}
    try:
        res = subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=top,
                             capture_output=True, timeout=TIMEOUT, env=env, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise _GitFailed(str(exc)) from exc
    if res.returncode != 0:
        raise _GitFailed(res.stderr.decode("utf-8", "replace").strip()[:200])
    return res.stdout.decode("utf-8", "replace")


def _updated_of(text: str):
    fm = split(text)
    if not fm.present or any(i.code in ("fm-unterminated", "fm-binary", "fm-too-large")
                             for i in fm.issues):
        return None, None
    val = _pick(fm.data, "updated")[1]
    return (str(val).strip() if val is not None else None), fm.body


def check_refresh(run, posts, use_git: bool) -> None:
    skip = "refresh check skipped"
    if not use_git:
        run.note(f"{skip}: git history was not consulted (disabled)")
        return
    if shutil.which("git") is None:
        run.note(f"{skip}: git is not available")
        return
    try:
        top = Path(_git(run.root, "rev-parse", "--show-toplevel").strip()).resolve()
    except _GitFailed:
        run.note(f"{skip}: {run.root} is not inside a git work tree")
        return
    candidates = [p for p in posts if _pick(p.fm.data, "updated")[1] is not None]
    if len(candidates) > MAX_POSTS:
        run.note(f"refresh check limited to the first {MAX_POSTS} posts with an updated field")
        candidates = candidates[:MAX_POSTS]
    for p in candidates:
        try:
            rel = p.abs.resolve().relative_to(top).as_posix()
        except ValueError:
            continue
        try:
            current_text = p.abs.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        cur_updated, cur_body = _updated_of(current_text)
        if cur_updated is None or cur_body is None:
            continue
        versions = [("the working tree", current_text)]
        try:
            shas = _git(top, "log", f"-n{HISTORY}", "--format=%H", "--", rel).split()
            for sha in shas:
                try:
                    versions.append((sha[:7], _git(top, "show", f"{sha}:{rel}")))
                except _GitFailed:
                    break
        except _GitFailed:
            continue
        # drop adjacent identical versions (working tree == HEAD)
        dedup = [versions[0]]
        for label, text in versions[1:]:
            if text != dedup[-1][1]:
                dedup.append((label, text))
            elif dedup[-1][0] == "the working tree":
                dedup[-1] = (label, text)       # clean tree: name the commit, not the tree
        baseline = None
        bump_label = dedup[0][0]
        for idx in range(1, len(dedup)):
            upd, body = _updated_of(dedup[idx][1])
            if upd != cur_updated:
                baseline = (upd, body)
                bump_label = dedup[idx - 1][0]
                break
        if baseline is None or baseline[1] is None:
            continue                       # updated never changed in the window (or new file)
        old_updated, old_body = baseline
        cur_tokens, old_tokens = normalise_body(cur_body), normalise_body(old_body)
        if cur_tokens == old_tokens:
            run.add("blog.refresh.no-content-change", WARNING,
                    f"updated changed from {old_updated or '(none)'} to {cur_updated} "
                    f"(in {bump_label}) but the body text is unchanged; a new date without a "
                    "real change is fake freshness. Revert the date or make the update real",
                    "[guideline]", p.path)
        else:
            diff = sum(((Counter(cur_tokens) - Counter(old_tokens))
                        + (Counter(old_tokens) - Counter(cur_tokens))).values())
            if diff <= TRIVIAL_TOKENS:
                run.add("blog.refresh.trivial-change", ADVICE,
                        f"updated changed from {old_updated or '(none)'} to {cur_updated} "
                        f"(in {bump_label}) but only {diff} word-level change(s) were made to "
                        "the body; bump the date only if the fix matters to readers",
                        "[guideline]", p.path)
