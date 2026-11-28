"""A deliberately small, safe YAML-subset reader (stdlib only; never evaluates anything).

Supported: block maps, block lists (also at the parent key's indent), lists of maps,
plain / single-quoted / double-quoted scalars, inline lists of scalars (quote aware),
``|`` and ``>`` block scalars, comments, booleans, small integers and null. Dates are
left as text on purpose: a pack must see exactly what the author wrote.

Not supported, and reported rather than guessed: flow maps, anchors/aliases, tags
(``!!python/...`` is never interpreted), multi-document streams, tabs in indentation.

Every scan is a single left-to-right pass with hard limits on lines, depth and line
length, so hostile input costs time proportional to its size and nothing more.
"""
from __future__ import annotations

from dataclasses import dataclass

MAX_LINES = 50_000
MAX_DEPTH = 12
MAX_LINE = 20_000
MAX_LIST_ITEMS = 5_000


@dataclass(frozen=True)
class Issue:
    code: str
    line: int
    message: str


class _Stop(Exception):
    pass


def _strip_comment(text: str) -> str:
    quote = ""
    prev = " "
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote:
            if quote == '"' and ch == "\\":
                i += 2
                prev = "x"
                continue
            if ch == quote:
                quote = ""
        elif ch in "\"'" and prev in " \t[,:-":
            quote = ch
        elif ch == "#" and prev in " \t":
            return text[:i].rstrip()
        prev = ch
        i += 1
    return text.rstrip()


_ESC = {"n": "\n", "t": "\t", '"': '"', "\\": "\\", "/": "/", "r": "\r", "0": "\0"}


def _read_quoted(text: str, start: int) -> tuple[str, int] | None:
    """(value, index after the closing quote) or None if never closed."""
    quote = text[start]
    out: list[str] = []
    i = start + 1
    n = len(text)
    while i < n:
        ch = text[i]
        if quote == '"' and ch == "\\":
            if i + 1 >= n:
                return None
            nxt = text[i + 1]
            out.append(_ESC.get(nxt, "\\" + nxt))
            i += 2
            continue
        if ch == quote:
            if quote == "'" and i + 1 < n and text[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            return "".join(out), i + 1
        out.append(ch)
        i += 1
    return None


def _split_inline(text: str) -> list[str] | None:
    """Split the inside of ``[...]`` on top-level commas. None when quotes are unbalanced."""
    parts: list[str] = []
    cur: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in "\"'" and not "".join(cur).strip():
            got = _read_quoted(text, i)
            if got is None:
                return None
            value, i = got
            cur = [_QUOTED_MARK + value]
            # swallow up to the next comma
            while i < n and text[i] != ",":
                if text[i] not in " \t":
                    return None
                i += 1
            continue
        if ch == ",":
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    last = "".join(cur)
    if last.strip() or parts:
        parts.append(last)
    return parts


_QUOTED_MARK = "\x01"


def _plain(text: str):
    t = text.strip()
    low = t.lower()
    if t in ("", "~") or low == "null":
        return None
    if low == "true":
        return True
    if low == "false":
        return False
    if t.isdigit() and t.isascii() and len(t) <= 15:
        return int(t)
    return t


def _scalar(text: str, line: int, issues: list[Issue], *, in_list: bool = False):
    t = text.strip()
    if not t:
        return None
    first = t[0]
    if first in "\"'":
        got = _read_quoted(t, 0)
        if got is None:
            issues.append(Issue("fm-bad-scalar", line, "quoted string is never closed"))
            return None
        value, end = got
        if t[end:].strip():
            issues.append(Issue("fm-bad-scalar", line,
                                "unexpected text after the closing quote"))
        return value
    if first == "[":
        if not t.endswith("]"):
            issues.append(Issue("fm-bad-scalar", line, "inline list is never closed"))
            return None
        parts = _split_inline(t[1:-1])
        if parts is None:
            issues.append(Issue("fm-bad-scalar", line, "inline list has unbalanced quotes"))
            return None
        if len(parts) > MAX_LIST_ITEMS:
            issues.append(Issue("fm-too-large", line, "inline list is too long"))
            return None
        out = []
        for part in parts:
            if part.startswith(_QUOTED_MARK):
                out.append(part[1:])
            elif part.strip().startswith(("[", "{", "&", "*", "!")):
                issues.append(Issue("fm-unsupported", line,
                                    "nested or tagged inline list items are not supported"))
                return None
            elif part.strip():
                out.append(_plain(part))
        return out
    if first in "{&*!":
        issues.append(Issue("fm-unsupported", line,
                            f"{first!r} (flow map, anchor, alias or tag) is outside the "
                            "supported YAML subset and is not interpreted"))
        return None
    if first in "|>":
        issues.append(Issue("fm-bad-scalar", line, "block scalar indicator in an unexpected place"))
        return None
    if ": " in t or t.endswith(":"):
        issues.append(Issue("fm-plain-colon", line,
                            "an unquoted value contains ': ' (YAML reads it as a nested map "
                            "and most site builders fail on it); quote the value"))
        return t
    return _plain(t)


def _split_key(content: str) -> tuple[str, str] | None:
    """(key, rest) for ``key: value`` / ``key:``; None when there is no key separator."""
    if content[:1] in "\"'":
        got = _read_quoted(content, 0)
        if got is None:
            return None
        key, end = got
        rest = content[end:]
        if not rest.startswith(":") or rest[1:2] not in ("", " "):
            return None
        return key, rest[1:].lstrip(" ")
    i = content.find(":")
    while i != -1:
        if i + 1 == len(content) or content[i + 1] == " ":
            return content[:i].strip(), content[i + 1:]
        i = content.find(":", i + 1)
    return None


@dataclass
class _Tok:
    indent: int
    text: str
    line: int      # 1-based, relative to the first line passed in
    raw_idx: int


def parse(lines: list[str], only_top_keys: set[str] | None = None,
          first_line: int = 1) -> tuple[dict, list[Issue]]:
    """Parse ``lines`` (no trailing newlines). Returns (mapping, issues); never raises."""
    issues: list[Issue] = []
    if len(lines) > MAX_LINES:
        issues.append(Issue("fm-too-large", first_line, f"more than {MAX_LINES} lines"))
        return {}, issues
    toks: list[_Tok] = []
    for idx, raw in enumerate(lines):
        lineno = first_line + idx
        if len(raw) > MAX_LINE:
            issues.append(Issue("fm-too-large", lineno, "line is longer than 20,000 characters"))
            raw = raw[:MAX_LINE]
        stripped = raw.lstrip(" ")
        if not stripped.strip() or stripped.lstrip().startswith("#"):
            continue
        if stripped[:1] == "\t":
            issues.append(Issue("fm-bad-indent", lineno, "tab used for indentation"))
            continue
        if raw.strip() in ("---", "..."):
            issues.append(Issue("fm-unsupported", lineno, "multi-document marker"))
            continue
        content = _strip_comment(stripped)
        if not content:
            continue
        toks.append(_Tok(len(raw) - len(stripped), content, lineno, idx))

    state = {"i": 0}

    def peek() -> _Tok | None:
        return toks[state["i"]] if state["i"] < len(toks) else None

    def block_scalar(indicator: str, parent_indent: int, raw_idx: int):
        """Collect the lines indented deeper than the parent as one string."""
        folded = indicator.startswith(">")
        chomp = "-" if "-" in indicator[1:] else ("+" if "+" in indicator[1:] else "")
        j = raw_idx + 1
        body: list[str] = []
        block_indent = None
        while j < len(lines):
            raw = lines[j][:MAX_LINE]
            if not raw.strip():
                body.append("")
                j += 1
                continue
            ind = len(raw) - len(raw.lstrip(" "))
            if ind <= parent_indent:
                break
            if block_indent is None:
                block_indent = ind
            body.append(raw[min(ind, block_indent):])
            j += 1
        while body and body[-1] == "" and chomp != "+":
            body.pop()
        # skip the tokens that were consumed
        while state["i"] < len(toks) and toks[state["i"]].raw_idx < j:
            state["i"] += 1
        return " ".join(body) if folded else "\n".join(body)

    def parse_block(indent: int, depth: int):
        if depth > MAX_DEPTH:
            tok = peek()
            issues.append(Issue("fm-too-deep", tok.line if tok else first_line,
                                f"nesting deeper than {MAX_DEPTH} levels"))
            raise _Stop
        tok = peek()
        if tok is None:
            return None
        if tok.text == "-" or tok.text.startswith("- "):
            return parse_list(tok.indent, depth)
        return parse_map(tok.indent, depth)

    def parse_value(rest: str, tok: _Tok, depth: int, parent_indent: int):
        rest = rest.strip()
        if rest[:1] in ("|", ">") and rest[1:2] in ("", "-", "+"):
            return block_scalar(rest, parent_indent, tok.raw_idx)
        if rest:
            return _scalar(rest, tok.line, issues)
        nxt = peek()
        if nxt is None:
            return None
        if nxt.indent > parent_indent:
            return parse_block(nxt.indent, depth + 1)
        if nxt.indent == parent_indent and (nxt.text == "-" or nxt.text.startswith("- ")):
            return parse_list(nxt.indent, depth + 1)
        return None

    def parse_map(indent: int, depth: int) -> dict:
        out: dict = {}
        while True:
            tok = peek()
            if tok is None or tok.indent < indent:
                return out
            if tok.indent > indent:
                issues.append(Issue("fm-bad-indent", tok.line, "unexpected indentation"))
                state["i"] += 1
                continue
            if tok.text == "-" or tok.text.startswith("- "):
                return out
            state["i"] += 1
            kv = _split_key(tok.text)
            if kv is None:
                if tok.text[:1] in "{&*!":
                    issues.append(Issue("fm-unsupported", tok.line,
                                        "flow maps, anchors, aliases and tags are outside the "
                                        "supported YAML subset and are not interpreted"))
                else:
                    issues.append(Issue("fm-bad-line", tok.line,
                                        "expected 'key: value'; this line is not a key"))
                continue
            key, rest = kv
            if only_top_keys is not None and depth == 0 and key not in only_top_keys:
                while True:
                    nxt = peek()
                    if nxt is None or nxt.indent <= 0 and not (
                            nxt.text == "-" or nxt.text.startswith("- ")):
                        break
                    state["i"] += 1
                continue
            if key in out:
                issues.append(Issue("fm-duplicate-key", tok.line, f"key {key!r} appears twice"))
                parse_value(rest, tok, depth, indent)     # consume, keep the first
                continue
            out[key] = parse_value(rest, tok, depth, indent)

    def parse_list(indent: int, depth: int) -> list:
        out: list = []
        while True:
            tok = peek()
            if tok is None or tok.indent != indent or not (
                    tok.text == "-" or tok.text.startswith("- ")):
                return out
            if len(out) >= MAX_LIST_ITEMS:
                issues.append(Issue("fm-too-large", tok.line, "list is too long"))
                raise _Stop
            state["i"] += 1
            rest = tok.text[1:].strip()
            kv = _split_key(rest) if rest and rest[:1] not in "\"'[" else None
            if kv is not None and not rest.startswith(("|", ">")):
                # a map whose first key sits on the dash line
                inner = indent + 2 + (len(tok.text[1:]) - len(tok.text[1:].lstrip()) - 1)
                synthetic = _Tok(inner, rest, tok.line, tok.raw_idx)
                toks.insert(state["i"], synthetic)
                out.append(parse_map(inner, depth + 1))
            elif rest:
                out.append(_scalar(rest, tok.line, issues, in_list=True))
            else:
                nxt = peek()
                out.append(parse_block(nxt.indent, depth + 1)
                           if nxt is not None and nxt.indent > indent else None)

    try:
        first = peek()
        if first is None:
            return {}, issues
        result = parse_block(first.indent, 0)
    except _Stop:
        return {}, issues
    if not isinstance(result, dict):
        issues.append(Issue("fm-not-a-mapping", first_line,
                            "the top level must be a 'key: value' mapping"))
        return {}, issues
    return result, issues
