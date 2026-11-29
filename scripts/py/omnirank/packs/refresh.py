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

from .blog import _pick, parse_iso_date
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
        if args and args[0] == "show":     # a blob as stored: no textconv driver runs
            args = ("show", "--no-textconv", *args[1:])
        res = subprocess.run(["git", "-c", "core.quotepath=false", "-c", "core.fsmonitor=false",
                              "-c", "log.showSignature=false", *args], cwd=top,
                             stdin=subprocess.DEVNULL, capture_output=True, timeout=TIMEOUT,
                             env=env, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise _GitFailed(str(exc)) from exc
    if res.returncode != 0:
        raise _GitFailed(res.stderr.decode("utf-8", "replace").strip()[:200])
    return res.stdout.decode("utf-8", "replace")


def _updated_of(text: str):
    """(updated date or None, date-published or None, body) for one version of a post."""
    fm = split(text)
    if not fm.present or any(i.code in ("fm-unterminated", "fm-binary", "fm-too-large")
                             for i in fm.issues):
        return None, None, None
    return (parse_iso_date(_pick(fm.data, "updated")[1]),
            parse_iso_date(_pick(fm.data, "date")[1]), fm.body)


def _history(top: Path, rel: str) -> list[tuple[str, str]]:
    """(sha, path at that commit) newest first, following renames."""
    out = _git(top, "log", "--follow", f"-n{HISTORY}", "--name-only", "--format=%x00%H",
               "--", rel)
    entries = []
    for chunk in out.split("\x00")[1:]:
        lines = [ln for ln in chunk.splitlines() if ln.strip()]
        if lines:
            entries.append((lines[0], lines[1] if len(lines) > 1 else rel))
    return entries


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
    try:
        shallow = _git(top, "rev-parse", "--is-shallow-repository").strip() == "true"
    except _GitFailed:
        shallow = False
    if shallow:
        run.note("refresh check: this is a shallow clone, so older versions are missing and "
                 "some bumps cannot be compared")
    candidates = [p for p in posts if _pick(p.fm.data, "updated")[1] is not None]
    if len(candidates) > MAX_POSTS:
        run.note(f"refresh check limited to the first {MAX_POSTS} posts with an updated field")
        candidates = candidates[:MAX_POSTS]
    too_short = 0
    for p in candidates:
        try:
            rel = p.abs.resolve().relative_to(top).as_posix()
        except ValueError:
            continue
        try:
            current_text = p.abs.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        cur_updated, cur_date, cur_body = _updated_of(current_text)
        if cur_updated is None or cur_body is None:
            continue
        versions = [("the working tree", current_text)]
        try:
            for sha, path_then in _history(top, rel):
                try:
                    versions.append((sha[:7], _git(top, "show", f"{sha}:{path_then}")))
                except _GitFailed:
                    break
        except _GitFailed:
            continue
        dedup = [versions[0]]
        for label, text in versions[1:]:
            if text != dedup[-1][1]:
                dedup.append((label, text))
            elif dedup[-1][0] == "the working tree":
                dedup[-1] = (label, text)       # clean tree: name the commit, not the tree
        baseline = None
        bump_label = dedup[0][0]
        for idx in range(1, len(dedup)):
            upd, _d, body = _updated_of(dedup[idx][1])
            if upd != cur_updated:
                baseline = (upd, body)
                bump_label = dedup[idx - 1][0]
                break
        if baseline is None or baseline[1] is None:
            if len(dedup) < 2:
                too_short += 1
            continue                       # updated never changed in the window
        old_updated, old_body = baseline
        # only a LATER date than both the previous updated and the publish date is a bump
        if (old_updated is not None and cur_updated <= old_updated) or (
                cur_date is not None and cur_updated <= cur_date):
            continue
        shown_old = old_updated.isoformat() if old_updated else "(none)"
        cur_tokens, old_tokens = normalise_body(cur_body), normalise_body(old_body)
        if cur_tokens == old_tokens:
            run.add("blog.refresh.no-content-change", WARNING,
                    f"updated changed from {shown_old} to {cur_updated.isoformat()} "
                    f"(in {bump_label}) but the body text is unchanged; a new date without a "
                    "real change is fake freshness. Revert the date or make the update real",
                    "[guideline]", p.path)
        else:
            diff = sum(((Counter(cur_tokens) - Counter(old_tokens))
                        + (Counter(old_tokens) - Counter(cur_tokens))).values())
            if diff <= TRIVIAL_TOKENS:
                run.add("blog.refresh.trivial-change", ADVICE,
                        f"updated changed from {shown_old} to {cur_updated.isoformat()} "
                        f"(in {bump_label}) but only {diff} word-level change(s) were made to "
                        "the body; bump the date only if the fix matters to readers",
                        "[guideline]", p.path)
    if too_short:
        run.note(f"refresh check: history too short to compare for {too_short} post(s) "
                 f"({'1 post' if too_short == 1 else str(too_short) + ' posts'} with a single "
                 "version in git)")
