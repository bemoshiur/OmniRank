"""A small, strict lexer for JavaScript/TypeScript page files with JSX.

It exists so the Next.js adapter never looks for code inside a string, a
template literal, a comment, a regular expression or JSX text. It records:

- every code token with the `{ }` depth it sits at (0 = module top level);
- every JSX element's opening tag (name, attributes with spans, `/>`);
- the spans it skipped (strings, templates, comments, regexes, JSX text).

It is not a parser. Anything it cannot follow -- an unterminated string or
comment, unbalanced brackets, a `<` that starts a JSX element it cannot read
(a TypeScript generic arrow `<T,>()` included) -- raises `Unreadable`, and the
adapter refuses the whole file rather than guess.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_IDENT = re.compile(r"[A-Za-z_$][\w$]*")
_NUMBER = re.compile(r"\d[\w.]*")
_JSX_NAME = re.compile(r"<\s*([A-Za-z_$][\w$.:-]*)?")
_JSX_CLOSE = re.compile(r"</\s*([A-Za-z_$][\w$.:-]*)?\s*>")
_JSX_ATTR = re.compile(r"[A-Za-z_$][\w$:.-]*")
# Tokens after which `/` starts a regex and `<` starts JSX (an expression is expected).
_EXPR_PUNCT = set("([{,;=:?!&|+-*%<>~^")
_EXPR_WORDS = {"return", "typeof", "case", "do", "else", "in", "of", "new", "delete",
               "void", "yield", "await", "throw", "export", "default"}
_PAIRS = {"(": ")", "[": "]", "{": "}"}


class Unreadable(Exception):
    """The file cannot be lexed with confidence."""


@dataclass(frozen=True)
class Token:
    kind: str        # "ident" | "punct" | "num" | "str"
    text: str
    start: int
    end: int
    depth: int       # `{}` depth; a `{` and its `}` share the depth outside them


@dataclass(frozen=True)
class JsxAttr:
    name: str        # "..." for a spread `{...x}`
    raw: str         # the value source including quotes/braces ("" when bare)
    start: int       # value span (0, 0 when bare)
    end: int


@dataclass(frozen=True)
class JsxTag:
    name: str        # "" for a fragment
    start: int
    end: int         # just past the opening tag's ">" or "/>"
    attrs: tuple[JsxAttr, ...]
    self_closing: bool

    def attr(self, name: str) -> JsxAttr | None:
        found = [a for a in self.attrs if a.name == name]
        return found[0] if len(found) == 1 else None


@dataclass
class Lexed:
    text: str
    tokens: list[Token] = field(default_factory=list)
    tags: list[JsxTag] = field(default_factory=list)
    skipped: list[tuple[int, int]] = field(default_factory=list)


class _Lexer:
    def __init__(self, text: str):
        self.t = text
        self.n = len(text)
        self.depth = 0
        self.out = Lexed(text)

    # -- helpers ---------------------------------------------------------------

    def fail(self, why: str, at: int):
        line = self.t.count("\n", 0, min(at, self.n)) + 1
        raise Unreadable(f"{why} at line {line}")

    def skip(self, a: int, b: int) -> None:
        self.out.skipped.append((a, b))

    def quoted(self, i: int) -> int:
        quote = self.t[i]
        j = i + 1
        while j < self.n:
            ch = self.t[j]
            if ch == "\\":
                j += 2
                continue
            if ch == quote:
                return j + 1
            if ch == "\n":
                break
            j += 1
        self.fail("an unterminated string", i)

    def template(self, i: int) -> int:
        j = i + 1
        while j < self.n:
            ch = self.t[j]
            if ch == "\\":
                j += 2
                continue
            if ch == "`":
                return j + 1
            if self.t.startswith("${", j):
                self.depth += 1
                end = self.js(j + 2, "}")
                self.depth -= 1
                j = end + 1
                continue
            j += 1
        self.fail("an unterminated template literal", i)

    def regex(self, i: int) -> int:
        j, in_class = i + 1, False
        while j < self.n:
            ch = self.t[j]
            if ch == "\\":
                j += 2
                continue
            if ch == "\n":
                break
            if ch == "[":
                in_class = True
            elif ch == "]":
                in_class = False
            elif ch == "/" and not in_class:
                flags = _IDENT.match(self.t, j + 1)
                return flags.end() if flags else j + 1
            j += 1
        self.fail("an unterminated regular expression", i)

    @staticmethod
    def expr_position(prev: Token | None, before: Token | None) -> bool | None:
        """True when an expression may start here (so `/` is a regex and `<`
        is JSX), False when it may not, None when only full parsing could tell:
        after `)` (`if (x) /re/`), `}` (a block, or an object literal), `!`
        (TypeScript non-null `x! / 2`) and `++`/`--` (postfix)."""
        if prev is None:
            return True
        if prev.kind == "punct":
            if prev.text in ")}!":
                return None
            if prev.text in "+-" and before is not None and before.text == prev.text \
                    and before.end == prev.start:
                return None
            return prev.text in _EXPR_PUNCT
        if prev.kind == "ident":
            if before is not None and before.text == ".":
                return False          # a property such as `.default` or `.in`
            return prev.text in _EXPR_WORDS
        return False

    def slash_is_regex(self, i: int, prev: Token | None, before: Token | None) -> bool:
        """Decide `/` at `i`. When the grammar context is ambiguous, a regex
        would have to close on the same line; if the rest of the line has
        another `/`, either reading is possible and the file is refused."""
        position = self.expr_position(prev, before)
        if position is not None:
            return position
        end = self.t.find("\n", i + 1)
        rest = self.t[i + 1:self.n if end == -1 else end]
        if "/" in rest:
            self.fail("a `/` that may be a regular expression or a division", i)
        return False

    # -- JavaScript ------------------------------------------------------------

    def js(self, i: int, closer: str | None) -> int:
        """Lex code from `i` until `closer` at this level (index returned) or EOF."""
        t, stack, prev, before = self.t, [], None, None
        while i < self.n:
            ch = t[i]
            if ch in " \t\r\n﻿ ":
                i += 1
                continue
            if t.startswith("//", i):
                end = t.find("\n", i)
                end = self.n if end == -1 else end
                self.skip(i, end)
                i = end
                continue
            if t.startswith("/*", i):
                end = t.find("*/", i + 2)
                if end == -1:
                    self.fail("an unterminated comment", i)
                self.skip(i, end + 2)
                i = end + 2
                continue
            if ch in "'\"":
                end = self.quoted(i)
            elif ch == "`":
                end = self.template(i)
            elif ch == "/" and self.slash_is_regex(i, prev, before):
                end = self.regex(i)
            elif ch == "<" and self.expr_position(prev, before) and \
                    re.match(r"<\s*(?:[A-Za-z_$]|>)", t[i:i + 3]):
                end = self.jsx(i)
                before, prev = prev, Token("str", "<jsx>", i, end, self.depth)
                i = end
                continue
            else:
                end = None
            if end is not None:
                self.skip(i, end)
                before, prev = prev, Token("str", t[i:end], i, end, self.depth)
                self.out.tokens.append(prev)
                i = end
                continue
            if ch in _PAIRS:
                stack.append(_PAIRS[ch])
                before, prev = prev, Token("punct", ch, i, i + 1, self.depth)
                self.out.tokens.append(prev)
                if ch == "{":
                    self.depth += 1
                i += 1
                continue
            if ch in ")]}":
                if not stack:
                    if ch == closer:
                        return i
                    self.fail(f"an unbalanced {ch!r}", i)
                if stack.pop() != ch:
                    self.fail(f"a mismatched {ch!r}", i)
                if ch == "}":
                    self.depth -= 1
                before, prev = prev, Token("punct", ch, i, i + 1, self.depth)
                self.out.tokens.append(prev)
                i += 1
                continue
            ident = _IDENT.match(t, i)
            before = prev
            if ident:
                prev = Token("ident", ident.group(0), i, ident.end(), self.depth)
            else:
                number = _NUMBER.match(t, i)
                prev = (Token("num", number.group(0), i, number.end(), self.depth) if number
                        else Token("punct", ch, i, i + 1, self.depth))
            self.out.tokens.append(prev)
            i = prev.end
        if closer is not None or stack:
            self.fail("an unclosed bracket", self.n)
        return self.n

    def expression(self, i: int) -> int:
        """`{ ... }` at `i` (in JSX); returns the index just past `}`."""
        self.depth += 1
        end = self.js(i + 1, "}")
        self.depth -= 1
        return end + 1

    # -- JSX -------------------------------------------------------------------

    def jsx(self, i: int) -> int:
        t = self.t
        head = _JSX_NAME.match(t, i)
        name = head.group(1) or ""
        j = head.end()
        attrs: list[JsxAttr] = []
        while True:
            while j < self.n and t[j] in " \t\r\n":
                j += 1
            if j >= self.n:
                self.fail("an unterminated JSX tag", i)
            if t.startswith("/>", j):
                self.out.tags.append(JsxTag(name, i, j + 2, tuple(attrs), True))
                return j + 2
            if t[j] == ">":
                j += 1
                break
            if t[j] == "{":
                end = self.expression(j)
                inner = t[j + 1:end - 1].strip()
                if not inner.startswith("..."):
                    self.fail("a JSX attribute this lexer cannot read", j)
                attrs.append(JsxAttr("...", t[j:end], j, end))
                j = end
                continue
            attr = _JSX_ATTR.match(t, j)
            if attr is None:
                self.fail("a JSX attribute this lexer cannot read", j)
            j = attr.end()
            k = j
            while k < self.n and t[k] in " \t\r\n":
                k += 1
            if t[k:k + 1] != "=":
                attrs.append(JsxAttr(attr.group(0), "", 0, 0))
                continue
            k += 1
            while k < self.n and t[k] in " \t\r\n":
                k += 1
            if t[k:k + 1] in ("'", '"'):
                end = t.find(t[k], k + 1)
                if end == -1:
                    self.fail("an unterminated JSX attribute string", k)
                end += 1
                self.skip(k, end)
            elif t[k:k + 1] == "{":
                end = self.expression(k)
            else:
                self.fail("a JSX attribute value this lexer cannot read", k)
            attrs.append(JsxAttr(attr.group(0), t[k:end], k, end))
            j = end
        self.out.tags.append(JsxTag(name, i, j, tuple(attrs), False))
        # children: text, {expressions}, elements, until the matching close tag
        while j < self.n:
            k = j
            while k < self.n and t[k] not in "<{":
                k += 1
            if k > j:
                self.skip(j, k)
            if k >= self.n:
                break
            if t[k] == "{":
                j = self.expression(k)
                continue
            close = _JSX_CLOSE.match(t, k)
            if close:
                if (close.group(1) or "") != name:
                    self.fail(f"</{close.group(1) or ''}> closes <{name}>", k)
                return close.end()
            j = self.jsx(k)
        self.fail(f"<{name}> is never closed", i)


def lex(text: str) -> Lexed:
    """Lex `text`; raises Unreadable when it cannot be followed with confidence."""
    lexer = _Lexer(text)
    lexer.js(0, None)
    lexer.out.tags.sort(key=lambda tag: tag.start)
    return lexer.out
