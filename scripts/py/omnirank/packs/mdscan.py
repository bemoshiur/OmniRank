"""Linear-time markdown scanning shared by the blog and product packs.

Not a markdown renderer: it finds the handful of things the packs check (headings, links,
images, code fences, comments, words) while skipping code and comments, and every loop is
bounded so hostile input cannot trigger catastrophic backtracking. Regexes are used only
on strings whose length is capped first.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

MAX_REFS_PER_LINE = 2000
LINK_TEXT_MAX = 500
URL_MAX = 800
TAG_MAX = 2000
HIDDEN_CLASSES = {"sr-only", "visually-hidden", "d-none", "hidden", "screen-reader-text",
                  "u-hidden"}
_ATTR = re.compile(r"""([A-Za-z_:][-A-Za-z0-9_:.]{0,60})\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


@dataclass(frozen=True)
class Line:
    no: int          # 1-based line number in the file
    text: str


def prose_lines(body: str, first_line: int = 1) -> tuple[list[Line], bool]:
    """Lines outside fenced code blocks and HTML comments, plus "a fence was never closed".

    Per CommonMark an unclosed fence runs to the end of the document, so everything after
    it is code and is excluded.
    """
    out: list[Line] = []
    fence_char = ""
    fence_len = 0
    in_comment = False
    for idx, raw in enumerate(body.split("\n")):
        no = first_line + idx
        line = raw.rstrip("\r")
        if fence_char:
            m = _FENCE.match(line)
            if m and m.group(1)[0] == fence_char and len(m.group(1)) >= fence_len \
                    and not m.group(2).strip():
                fence_char = ""
            continue
        m = _FENCE.match(line)
        if m and not in_comment:
            marks = m.group(1)
            if marks[0] != "`" or "`" not in m.group(2):
                fence_char, fence_len = marks[0], len(marks)
                continue
        # strip HTML comments (they may span lines)
        text = line
        kept: list[str] = []
        pos = 0
        while pos <= len(text):
            if in_comment:
                end = text.find("-->", pos)
                if end == -1:
                    pos = len(text) + 1
                else:
                    in_comment = False
                    pos = end + 3
            else:
                start = text.find("<!--", pos)
                if start == -1:
                    kept.append(text[pos:])
                    pos = len(text) + 1
                else:
                    kept.append(text[pos:start])
                    in_comment = True
                    pos = start + 4
        out.append(Line(no, "".join(kept)))
    return out, bool(fence_char)


def strip_inline_code(text: str) -> str:
    """Remove `code spans`, replacing them with spaces. One pass over backtick runs."""
    runs: list[tuple[int, int]] = []
    i, n = 0, len(text)
    while i < n:
        if text[i] == "`":
            j = i
            while j < n and text[j] == "`":
                j += 1
            runs.append((i, j - i))
            i = j
        else:
            i += 1
    if not runs:
        return text
    by_len: dict[int, list[int]] = {}
    for k, (_, ln) in enumerate(runs):
        by_len.setdefault(ln, []).append(k)
    cursor = {ln: 0 for ln in by_len}
    chars = list(text)
    used: set[int] = set()
    for k, (start, ln) in enumerate(runs):
        if k in used:
            continue
        lst = by_len[ln]
        c = cursor[ln]
        while c < len(lst) and lst[c] <= k:
            c += 1
        cursor[ln] = c
        if c < len(lst):
            close = lst[c]
            used.add(close)
            cursor[ln] = c + 1
            end = runs[close][0] + ln
            for pos in range(start, end):
                chars[pos] = " "
    return "".join(chars)


def parse_attrs(tag_text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in _ATTR.finditer(tag_text[:TAG_MAX]):
        out.setdefault(m.group(1).lower(), m.group(2) or m.group(3) or m.group(4) or "")
    return out


def html_tags(text: str, name: str) -> list[tuple[int, dict[str, str], str]]:
    """(offset, attributes, raw tag text) for each ``<name ...>`` in ``text``; bounded."""
    out = []
    low = text.lower()
    needle = "<" + name
    pos = low.find(needle)
    while pos != -1:
        after = low[pos + len(needle): pos + len(needle) + 1]
        if after and (after.isspace() or after in "/>"):
            end = text.find(">", pos, pos + TAG_MAX)
            if end != -1:
                raw = text[pos:end + 1]
                out.append((pos, parse_attrs(raw), raw))
        pos = low.find(needle, pos + len(needle))
    return out


def _matching_open(text: str, close_idx: int) -> int:
    depth = 0
    lower = max(0, close_idx - LINK_TEXT_MAX)
    for i in range(close_idx - 1, lower - 1, -1):
        ch = text[i]
        if ch == "]":
            depth += 1
        elif ch == "[":
            if depth == 0:
                return i
            depth -= 1
    return -1


@dataclass(frozen=True)
class Ref:
    kind: str        # "link" | "image"
    text: str        # link text / image alt
    target: str
    offset: int


def inline_refs(text: str) -> list[Ref]:
    """Markdown ``[t](u)`` links and ``![alt](u)`` images, plus ``<a href>`` links."""
    refs: list[Ref] = []
    text = strip_inline_code(text)
    pos = text.find("](")
    seen = 0
    while pos != -1 and seen < MAX_REFS_PER_LINE:
        seen += 1
        end = text.find(")", pos + 2, pos + 2 + URL_MAX)
        if end != -1:
            open_idx = _matching_open(text, pos)
            if open_idx != -1:
                dest = text[pos + 2:end].strip()
                if dest.startswith("<") and ">" in dest:
                    dest = dest[1:dest.index(">")]
                else:
                    dest = dest.split(None, 1)[0] if dest else ""
                is_image = open_idx > 0 and text[open_idx - 1] == "!"
                refs.append(Ref("image" if is_image else "link", text[open_idx + 1:pos],
                                dest, open_idx))
        pos = text.find("](", pos + 2)
    for off, attrs, _ in html_tags(text, "a"):
        if attrs.get("href"):
            refs.append(Ref("link", "", attrs["href"], off))
    return [r for r in refs if r.target]


def is_hidden_attrs(attrs: dict[str, str]) -> bool:
    style = attrs.get("style", "").replace(" ", "").lower()
    classes = set(attrs.get("class", "").lower().split())
    return ("hidden" in attrs or attrs.get("aria-hidden", "").lower() == "true"
            or "display:none" in style or "visibility:hidden" in style
            or bool(classes & HIDDEN_CLASSES))


def hidden_line_numbers(lines: list[Line]) -> set[int]:
    """Line numbers inside an HTML element that is hidden from readers."""
    hidden: set[int] = set()
    stack: list[str] = []          # tag names whose element is hidden and still open
    depth_of: dict[str, int] = {}
    for ln in lines:
        text = ln.text
        low = text.lower()
        if stack:
            hidden.add(ln.no)
        for name in ("div", "span", "p", "section", "aside", "details", "li", "ul"):
            for _, attrs, _raw in html_tags(text, name):
                if is_hidden_attrs(attrs):
                    stack.append(name)
                    depth_of[name] = depth_of.get(name, 0) + 1
                    hidden.add(ln.no)
            if stack and stack[-1] == name:
                closes = low.count("</" + name)
                while closes and stack and stack[-1] == name:
                    stack.pop()
                    depth_of[name] -= 1
                    closes -= 1
    return hidden


def slugify(text: str) -> str:
    """GitHub-style heading anchor; keeps Unicode letters and combining marks (Bengali)."""
    out = []
    for ch in text.lower():
        if ch.isalnum() or ch in "-_" or unicodedata.category(ch).startswith("M"):
            out.append(ch)
        elif ch.isspace():
            out.append("-")
    return "".join(out)


def _plain_heading(text: str) -> str:
    # [label](url) -> label ; drop emphasis and code marks
    t = strip_inline_code(text)
    out = []
    i = 0
    while i < len(t):
        if t[i] == "[":
            close = t.find("](", i, i + LINK_TEXT_MAX)
            end = t.find(")", close, close + URL_MAX) if close != -1 else -1
            if close != -1 and end != -1:
                out.append(t[i + 1:close])
                i = end + 1
                continue
        out.append(t[i])
        i += 1
    return "".join(out).replace("*", "").replace("`", "")


@dataclass(frozen=True)
class Heading:
    level: int
    text: str
    anchor: str          # final anchor, de-duplicated GitHub style
    base: str            # slug before the -1/-2 suffix
    custom: bool
    line: int


def headings(lines: list[Line]) -> list[Heading]:
    seen: dict[str, int] = {}
    out: list[Heading] = []
    for ln in lines:
        raw = ln.text.lstrip(" ")
        if len(ln.text) - len(raw) > 3 or not raw.startswith("#"):
            hs = html_tags(ln.text, "h1") + html_tags(ln.text, "h2") + html_tags(ln.text, "h3") \
                + html_tags(ln.text, "h4")
            for _, attrs, tagraw in hs:
                if attrs.get("id"):
                    level = int(tagraw[2])
                    out.append(Heading(level, "", attrs["id"], attrs["id"], True, ln.no))
            continue
        level = len(raw) - len(raw.lstrip("#"))
        if level > 6 or (len(raw) > level and raw[level] not in " \t"):
            continue
        content = raw[level:].strip()
        content = content.rstrip()
        stripped = content.rstrip("#")
        if stripped != content and (not stripped or stripped.endswith((" ", "\t"))):
            content = stripped.rstrip()
        custom = None
        if content.endswith("}") and "{#" in content:
            idx = content.rfind("{#")
            custom = content[idx + 2:-1].strip()
            content = content[:idx].rstrip()
            if not custom or any(c.isspace() for c in custom):
                custom = None
        plain = _plain_heading(content)
        if custom:
            anchor, base = custom, custom
        else:
            base = slugify(plain)
            n = seen.get(base, 0)
            seen[base] = n + 1
            anchor = base if n == 0 else f"{base}-{n}"
        out.append(Heading(level, plain.strip(), anchor, base, bool(custom), ln.no))
    return out


def explicit_anchor_ids(text: str) -> set[str]:
    ids: set[str] = set()
    for name in ("a", "div", "span", "section", "h1", "h2", "h3", "h4", "h5", "h6", "p"):
        for _, attrs, _raw in html_tags(text, name):
            for key in ("id", "name"):
                if attrs.get(key):
                    ids.add(attrs[key])
    return ids


def word_count(lines: list[Line]) -> int:
    n = 0
    for ln in lines:
        text = strip_inline_code(ln.text)
        for token in text.split():
            if any(c.isalnum() for c in token):
                n += 1
    return n


def normalise_body(text: str) -> list[str]:
    """Whitespace-insensitive, Unicode-normalised tokens of a body (for change detection)."""
    return unicodedata.normalize("NFC", text).split()
