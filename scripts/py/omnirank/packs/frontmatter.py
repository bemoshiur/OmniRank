"""Split a markdown file into frontmatter and body without ever trusting either.

Unterminated, binary, oversized or hostile frontmatter becomes an issue; the pack that
called this reports it and carries on. Nothing is evaluated.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .miniyaml import Issue, parse

MAX_FM_LINES = 500
MAX_FM_CHARS = 64_000


@dataclass
class Frontmatter:
    present: bool = False
    data: dict = field(default_factory=dict)
    issues: list[Issue] = field(default_factory=list)
    body: str = ""
    body_line: int = 1          # 1-based line number of the first body line in the file


def split(text: str) -> Frontmatter:
    text = text.removeprefix("﻿")
    if "\x00" in text:
        return Frontmatter(present=text.startswith("---"), body="",
                           issues=[Issue("fm-binary", 1, "file contains NUL bytes; "
                                         "it is not text and was not parsed")])
    nl = text.find("\n")
    first = (text if nl == -1 else text[:nl]).rstrip()
    if first == "+++":
        return Frontmatter(present=True, body=text, issues=[Issue(
            "fm-toml-unsupported", 1, "TOML (+++) frontmatter is not read; nothing was parsed")])
    if first != "---" or nl == -1:
        return Frontmatter(present=False, body=text)

    lines = text.split("\n")
    end = None
    for idx in range(1, len(lines)):
        if lines[idx].rstrip() in ("---", "..."):
            end = idx
            break
    if end is None:
        return Frontmatter(present=True, body="", issues=[Issue(
            "fm-unterminated", 1, "frontmatter is unterminated (the closing '---' was not "
            "found); nothing in this file was parsed")])
    block = [ln.rstrip("\r") for ln in lines[1:end]]
    body = "\n".join(lines[end + 1:])
    fm = Frontmatter(present=True, body=body, body_line=end + 2)
    if sum(len(b) for b in block) > MAX_FM_CHARS or len(block) > MAX_FM_LINES:
        fm.issues.append(Issue("fm-too-large", 1, "frontmatter is larger than "
                               f"{MAX_FM_LINES} lines / {MAX_FM_CHARS} characters; not parsed"))
        return fm
    data, issues = parse(block, first_line=2)
    fm.data = data
    fm.issues = issues
    return fm
