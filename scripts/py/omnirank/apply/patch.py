"""Strict unified-diff application: exact context, exact position, no fuzz.

`git apply` and GNU `patch` both tolerate drift -- an offset search, fuzz
factors -- because a human is watching. Nobody is watching here, so a hunk
applies only when every context and removed line matches the file BYTE FOR
BYTE at exactly the line number the hunk names. Anything else raises
`PatchError` and the caller writes nothing.

Lines are split on "\\n" only, the way git and `fixes.base.unified_diff` split
them, so a "\\r" stays part of its line: a CRLF file is patched as CRLF and a
lone-CR file as a single line, never silently normalised.
"""
from __future__ import annotations

import itertools
import re
from dataclasses import dataclass

from ..fixes.base import _diff_lines

NO_NEWLINE = "\\ No newline at end of file"
_HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


class PatchError(ValueError):
    """The patch is malformed, or does not match the text it is applied to."""


@dataclass(frozen=True)
class Hunk:
    old_start: int
    old_len: int
    new_start: int
    new_len: int
    # (tag, text): tag is " ", "-" or "+"; text carries its own line ending,
    # or none at all when it is the file's unterminated last line.
    lines: tuple[tuple[str, str], ...]

    @property
    def old_lines(self) -> list[str]:
        return [text for tag, text in self.lines if tag in " -"]

    @property
    def new_lines(self) -> list[str]:
        return [text for tag, text in self.lines if tag in " +"]

    @property
    def old_index(self) -> int:
        """0-based index of the first old line this hunk covers.

        For a pure insertion (`old_len == 0`) the unified format names the line
        AFTER which the insertion goes, so the index is `old_start` itself.
        """
        return self.old_start if self.old_len == 0 else self.old_start - 1

    @property
    def old_end(self) -> int:
        return self.old_index + self.old_len


@dataclass(frozen=True)
class FilePatch:
    path: str
    hunks: tuple[Hunk, ...]


def parse(diff: str) -> FilePatch:
    """Parse ONE file's unified diff, as `fixes.base.unified_diff` emits it."""
    if not diff:
        raise PatchError("empty patch")
    raw = diff.split("\n")
    if raw[-1] != "":
        raise PatchError("patch does not end with a newline")
    raw = raw[:-1]
    if len(raw) < 3 or not raw[0].startswith("--- a/") or not raw[1].startswith("+++ b/"):
        raise PatchError("patch is missing its --- a/ +++ b/ header")
    path = raw[0][len("--- a/"):]
    if raw[1][len("+++ b/"):] != path:
        raise PatchError("patch renames a file; refusing")

    hunks: list[Hunk] = []
    index = 2
    while index < len(raw):
        header = _HUNK_HEADER.match(raw[index])
        if header is None:
            raise PatchError(f"expected a hunk header, got {raw[index]!r}")
        old_start, old_len, new_start, new_len = (
            int(header.group(1)), int(header.group(2) or 1),
            int(header.group(3)), int(header.group(4) or 1))
        index += 1
        lines: list[tuple[str, str]] = []
        old_seen = new_seen = 0
        while index < len(raw) and (old_seen < old_len or new_seen < new_len):
            line = raw[index]
            if not line or line[0] not in " -+":
                raise PatchError(f"malformed hunk line {line!r}")
            text = line[1:] + "\n"
            index += 1
            if index < len(raw) and raw[index] == NO_NEWLINE:
                text = text[:-1]
                index += 1
            lines.append((line[0], text))
            if line[0] in " -":
                old_seen += 1
            if line[0] in " +":
                new_seen += 1
        if old_seen != old_len or new_seen != new_len:
            raise PatchError("hunk line counts do not match its header")
        hunks.append(Hunk(old_start, old_len, new_start, new_len, tuple(lines)))

    if not hunks:
        raise PatchError("patch has no hunks")
    for previous, current in itertools.pairwise(hunks):
        if current.old_index < previous.old_end:
            raise PatchError("hunks overlap or are out of order")
    return FilePatch(path=path, hunks=tuple(hunks))


def apply_hunks(text: str, hunks: list[Hunk] | tuple[Hunk, ...]) -> str:
    """Apply sorted, non-overlapping hunks to `text`, all against the ORIGINAL
    line numbers. Raises PatchError on the first byte that does not match."""
    lines = _diff_lines(text)
    out: list[str] = []
    cursor = 0
    for hunk in sorted(hunks, key=lambda h: h.old_index):
        start = hunk.old_index
        if start < cursor:
            raise PatchError("hunks overlap")
        if hunk.old_end > len(lines):
            raise PatchError(
                f"hunk at line {hunk.old_start} runs past the end of the file")
        if lines[start:hunk.old_end] != hunk.old_lines:
            raise PatchError(
                f"hunk at line {hunk.old_start} does not match the file's current "
                "content")
        out.extend(lines[cursor:start])
        out.extend(hunk.new_lines)
        cursor = hunk.old_end
    out.extend(lines[cursor:])
    return "".join(out)


def apply(text: str, file_patch: FilePatch) -> str:
    return apply_hunks(text, file_patch.hunks)
