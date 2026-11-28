"""Plain HTML adapter: edit the `<head>` of an `.html`/`.htm` file in place.

The markup machinery here (`Markup`) is shared with the Astro adapter, whose
templates are HTML plus `{expression}` attribute values and a frontmatter
fence. It finds tags with an attribute-aware scanner that skips comments and
the bodies of raw-text elements (script, style, textarea, title), so a decoy
`<title>` inside a comment or a script string is never edited. In plain HTML
mode the count it finds is cross-checked against BeautifulSoup: if the parser
and the scanner disagree about how many such tags exist, the edit is refused.
"""
from __future__ import annotations

import html as htmllib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass

from bs4 import BeautifulSoup

from ..fixes.base import link_close, newline_style, quote_char
from ..html import find_ldjson_scripts
from .base import (
    Adapter,
    Context,
    Edit,
    Refused,
    check_mode,
    collapse,
    compact_jsonld,
    js_string,
    jsonld_match,
    jsonld_type,
    line_indent,
    line_start,
    parse_js_string,
    pretty_jsonld,
)

_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_RAW_TEXT = ("script", "style", "textarea", "title")
_HEAD_CLOSE = re.compile(r"</head\s*>", re.IGNORECASE)
_SPACE = re.compile(r"\s*")
_ATTR_NAME = re.compile(r"""[^\s"'>/=]+""")
_EQUALS = re.compile(r"\s*=\s*")
_UNQUOTED = re.compile(r"""[^\s"'=<>`]+""")


@dataclass(frozen=True)
class Attr:
    name: str
    value: str | None        # raw source text of the value (no quotes/braces)
    kind: str                # "quoted" | "unquoted" | "expr" | "bare"
    quote: str               # '"', "'" or ""
    start: int               # absolute span of the whole attribute
    end: int
    value_start: int         # absolute span of the value INCLUDING quotes/braces
    value_end: int


@dataclass(frozen=True)
class Tag:
    name: str
    start: int
    end: int                 # index just past ">"
    name_end: int            # index just past the tag name
    attrs: tuple[Attr, ...]
    self_closing: bool

    def attr(self, name: str) -> Attr | None:
        found = [a for a in self.attrs if a.name.lower() == name.lower()]
        if len(found) > 1:
            raise Refused(f"<{self.name}> declares {name} twice")
        return found[0] if found else None


def expr_end(text: str, i: int) -> int | None:
    """Index just past the `}` closing the `{` at `i`; JS strings are skipped."""
    depth = 0
    while i < len(text):
        ch = text[i]
        if ch in "'\"`":
            j = i + 1
            while j < len(text) and text[j] != ch:
                j += 2 if text[j] == "\\" else 1
            i = j + 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return None


def scan_tag(text: str, i: int, *, astro: bool) -> tuple[int, tuple[Attr, ...], bool] | None:
    """Read a start tag's attributes from `i` (just past its name).

    Returns (index just past `>`, attributes, ends with `/>`), or None when
    the tag cannot be read. `{...}` values (Astro expressions) are scanned
    with brace depth and JS strings, so JSON inside them is never cut short.
    """
    attrs: list[Attr] = []
    while i < len(text):
        i = _SPACE.match(text, i).end()
        if text.startswith("/>", i):
            return i + 2, tuple(attrs), True
        if text[i:i + 1] == ">":
            return i + 1, tuple(attrs), False
        if text[i:i + 1] == "/":
            i += 1
            continue
        if astro and text[i:i + 1] == "{":
            close = expr_end(text, i)
            if close is None:
                return None
            attrs.append(Attr("{...}", text[i + 1:close - 1], "spread", "", i, close,
                              i, close))
            i = close
            continue
        name = _ATTR_NAME.match(text, i)
        if name is None:
            return None
        start, i = i, name.end()
        equals = _EQUALS.match(text, i)
        if equals is None or not equals.group(0).strip():
            attrs.append(Attr(name.group(0), None, "bare", "", start, i, i, i))
            continue
        i = equals.end()
        ch = text[i:i + 1]
        if ch in ("'", '"'):
            close = text.find(ch, i + 1)
            if close == -1:
                return None
            attrs.append(Attr(name.group(0), text[i + 1:close], "quoted", ch, start,
                              close + 1, i, close + 1))
            i = close + 1
        elif ch == "{" and astro:
            close = expr_end(text, i)
            if close is None:
                return None
            attrs.append(Attr(name.group(0), text[i + 1:close - 1], "expr", "", start,
                              close, i, close))
            i = close
        else:
            value = _UNQUOTED.match(text, i)
            if value is None:
                return None
            attrs.append(Attr(name.group(0), value.group(0), "unquoted", "", start,
                              value.end(), i, value.end()))
            i = value.end()
    return None


# Resolve an `{expression}` value to the JS string literal that holds it:
# (literal start, literal end, current value, quote). Raises Refused.
Resolver = Callable[[str], tuple[int, int, str, str]]


def _no_expressions(expr: str) -> tuple[int, int, str, str]:
    raise Refused(f"the value is an expression ({{{expr}}}), not literal text")


class Markup:
    """Tag finding and splicing over `text[start:]` (the template region)."""

    def __init__(self, text: str, *, start: int = 0, astro: bool = False,
                 resolve: Resolver = _no_expressions):
        self.text = text
        self.start = start
        self.astro = astro
        self.resolve = resolve
        self.masked = self._mask()
        self.expressions = self._expressions() if astro else []
        self.noscript = self._noscript()

    # -- scanning -----------------------------------------------------------------

    def _mask(self) -> list[tuple[int, int]]:
        spans = [(m.start(), m.end()) for m in _COMMENT.finditer(self.text, self.start)]
        for name in _RAW_TEXT:
            for tag in self._scan(name, spans):
                if tag.self_closing:
                    continue
                close = re.compile(rf"</{name}\s*>", re.IGNORECASE).search(self.text, tag.end)
                end = close.start() if close else len(self.text)
                spans.append((tag.end, end))
        return spans

    def _expressions(self) -> list[tuple[int, int]]:
        """Astro template `{...}` regions (outside tags, comments and raw text).
        A tag inside one renders only if the expression says so."""
        text, out, i = self.text, [], self.start
        spans = sorted(self.masked)
        while i < len(text):
            inside = next((b for a, b in spans if a <= i < b), None)
            if inside is not None:
                i = inside
                continue
            ch = text[i]
            if ch == "<":
                name = re.compile(r"<([A-Za-z][\w.:-]*)").match(text, i)
                read = scan_tag(text, name.end(), astro=True) if name else None
                i = read[0] if read else i + 1
                continue
            if ch == "{":
                end = expr_end(text, i)
                if end is None:
                    raise Refused("an Astro template expression `{` is never closed")
                out.append((i, end))
                i = end
                continue
            i += 1
        return out

    def _noscript(self) -> list[tuple[int, int]]:
        out = []
        for match in re.finditer(r"<noscript\b[^>]*>", self.text[self.start:], re.IGNORECASE):
            at = self.start + match.start()
            if not self.live(at):
                continue
            close = re.compile(r"</noscript\s*>", re.IGNORECASE).search(self.text, at)
            out.append((at, close.end() if close else len(self.text)))
        return out

    def live(self, index: int, spans: list[tuple[int, int]] | None = None) -> bool:
        return not any(a <= index < b for a, b in (self.masked if spans is None else spans))

    def _scan(self, name: str, spans: list[tuple[int, int]]) -> list[Tag]:
        pattern = re.compile(rf"<({re.escape(name)})(?=[\s/>])", re.IGNORECASE)
        out = []
        for match in pattern.finditer(self.text, self.start):
            if not self.live(match.start(), spans):
                continue
            read = scan_tag(self.text, match.end(), astro=self.astro)
            if read is None:
                raise Refused(f"a <{name}> tag at offset {match.start()} cannot be read")
            end, attrs, closing = read
            # `<x ... />` only self-closes in Astro's JSX-like templates; in HTML
            # a `<script/>` still opens a raw-text body.
            out.append(Tag(match.group(1), match.start(), end, match.end(), attrs,
                           self.astro and closing))
        return out

    def tags(self, name: str) -> list[Tag]:
        found = self._scan(name, self.masked)
        for tag in found:
            if any(a <= tag.start < b for a, b in self.expressions):
                raise Refused(f"a <{name}> tag sits inside a template expression "
                              "({...}); whether it renders is decided at build time, so "
                              "it is not edited")
        return found

    def head(self) -> tuple[int, int]:
        """(index just past `<head ...>` or region start, index of `</head>`)."""
        opens = self.tags("head")
        closes = [m for m in _HEAD_CLOSE.finditer(self.text, self.start) if self.live(m.start())]
        if len(closes) != 1 or len(opens) > 1:
            raise Refused(f"the file has {len(closes)} </head> tags; exactly one is "
                          "needed to place a head tag")
        open_end = opens[0].end if opens else self.start
        if open_end > closes[0].start():
            raise Refused("<head> and </head> are out of order")
        return open_end, closes[0].start()

    def in_head(self, tag: Tag) -> bool:
        open_end, close = self.head()
        return open_end <= tag.start < close

    # -- splicing ----------------------------------------------------------------

    def splice(self, start: int, end: int, new: str) -> str:
        return self.text[:start] + new + self.text[end:]

    def insert_in_head(self, lines: list[str], inline: str) -> str:
        """Insert `lines` as new lines just before `</head>`, indented like the
        line above it; or `inline` right before `</head>` when `</head>` shares
        its line with other content (a minified or one-line head)."""
        _, close = self.head()
        text = self.text
        begin = line_start(text, close)
        if text[begin:close].strip():
            return text[:close] + inline + text[close:]
        before = [ln for ln in text[self.start:close].splitlines() if ln.strip()]
        indent_source = before[-1] if before else ""
        indent = indent_source[:len(indent_source) - len(indent_source.lstrip(" \t"))]
        if before and re.match(r"\s*<head\b", indent_source, re.IGNORECASE):
            indent += "  "
        eol = newline_style(text)
        block = "".join(f"{indent}{line}{eol}" for line in lines)
        return text[:begin] + block + text[begin:]

    def quote(self) -> str:
        return quote_char(self.text[self.start:])

    def void_close(self) -> str:
        """` />` when the file self-closes its <link>/<meta> tags, else `>`."""
        region = self.text[self.start:]
        if re.search(r"<meta\b[^>]*/>", region, re.IGNORECASE):
            return " />"
        return link_close(region)

    # -- value handling ----------------------------------------------------------

    def attr_value(self, value: str, quote: str) -> str:
        """`value` written as an attribute value (with quotes)."""
        if self.astro and any(c in value for c in "&<>\"'{}"):
            return "{" + json.dumps(value, ensure_ascii=False) + "}"
        escaped = (value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
        escaped = escaped.replace(quote, "&quot;" if quote == '"' else "&#39;")
        return f"{quote}{escaped}{quote}"

    def text_value(self, value: str) -> str:
        if self.astro and any(c in value for c in "&<>{}"):
            return "{" + json.dumps(value, ensure_ascii=False) + "}"
        return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def set_attr(self, tag: Tag, name: str, value: str, *, compare=None) -> str:
        """Set attribute `name` on `tag` to `value`; insert it when absent."""
        compare = compare or (lambda a, b: a == b)
        if any(a.kind == "spread" for a in tag.attrs):
            raise Refused(f"<{tag.name}> has a spread attribute ({{...}}); a value set "
                          "beside it may be overridden or override it, so it is not edited")
        attr = tag.attr(name)
        quote = self.quote()
        if attr is None:
            return self.splice(tag.name_end, tag.name_end,
                               f" {name}={self.attr_value(value, quote)}")
        if attr.kind == "expr":
            literal = parse_js_string((attr.value or "").strip())
            if literal is not None:          # {"..."}: a literal written as an expression
                if compare(literal, value):
                    return self.text
                return self.splice(attr.value_start, attr.value_end,
                                   self.attr_value(value, quote))
            lit_start, lit_end, current, lit_quote = self.resolve(attr.value or "")
            if compare(current, value):
                return self.text
            return self.splice(lit_start, lit_end, js_string(value, lit_quote))
        current = htmllib.unescape(attr.value or "")
        if attr.kind != "bare" and compare(current, value):
            return self.text
        return self.splice(attr.value_start, attr.value_end,
                           self.attr_value(value, attr.quote or quote))


def _rel_tokens(tag: Tag) -> list[str]:
    attr = tag.attr("rel")
    if attr is None or attr.kind == "expr":
        return []
    return (attr.value or "").lower().split()


def _matches(tag: Tag, key: str, value: str) -> bool:
    attr = tag.attr(key)
    return (attr is not None and attr.kind in ("quoted", "unquoted")
            and (attr.value or "").strip().lower() == value.lower())


# --- the edits, shared by HTML and Astro ----------------------------------------------


def find_one(doc: Markup, tags: list[Tag], label: str) -> Tag | None:
    if len(tags) > 1:
        raise Refused(f"the file declares {len(tags)} {label} tags; which one to edit "
                      "is ambiguous")
    if tags and not doc.in_head(tags[0]):
        raise Refused(f"the file's {label} tag is outside <head>")
    if tags and any(a <= tags[0].start < b for a, b in doc.noscript):
        raise Refused(f"the file's {label} tag is inside <noscript>; whether it counts is "
                      "unclear, so it is neither edited nor duplicated")
    return tags[0] if tags else None


def meta_tags(doc: Markup, edit: Edit) -> tuple[list[Tag], str, str]:
    """The matching <meta> tags, the key attribute and its value for `edit`."""
    if edit.kind == "og":
        key, value = "property", edit.name or ""
        tags = [t for t in doc.tags("meta")
                if _matches(t, "property", value) or _matches(t, "name", value)]
    else:
        key, value = "name", "description" if edit.kind == "description" else "robots"
        tags = [t for t in doc.tags("meta") if _matches(t, "name", value)]
    return tags, key, value


def canonical_tags(doc: Markup) -> list[Tag]:
    return [t for t in doc.tags("link") if "canonical" in _rel_tokens(t)]


def edit_head(doc: Markup, edit: Edit) -> str:
    """Title, description, canonical, og:*, robots and lang -- not JSON-LD."""
    q = doc.quote()
    if edit.kind == "title":
        tag = find_one(doc, doc.tags("title"), "<title>")
        check_mode(edit, tag is not None, "a <title>")
        if tag is None:
            body = doc.text_value(edit.text)
            return doc.insert_in_head([f"<title>{body}</title>"], f"<title>{body}</title>")
        close = re.compile(r"</title\s*>", re.IGNORECASE).search(doc.text, tag.end)
        if close is None:
            raise Refused("the <title> tag is never closed")
        body = doc.text[tag.end:close.start()]
        expr = re.fullmatch(r"\s*\{(.*)\}\s*", body, re.DOTALL) if doc.astro else None
        literal = parse_js_string(expr.group(1).strip()) if expr is not None else None
        if literal is not None:
            if collapse(literal) == collapse(edit.text):
                return doc.text
            return doc.splice(tag.end, close.start(), doc.text_value(edit.text))
        if expr is not None:
            lit_start, lit_end, current, lit_quote = doc.resolve(expr.group(1))
            if collapse(current) == collapse(edit.text):
                return doc.text
            return doc.splice(lit_start, lit_end, js_string(edit.text, lit_quote))
        if doc.astro and "{" in body:
            raise Refused("the <title> text is computed by an expression")
        if collapse(htmllib.unescape(body)) == collapse(edit.text):
            return doc.text
        return doc.splice(tag.end, close.start(), doc.text_value(edit.text))

    if edit.kind in ("description", "robots", "og"):
        tags, key, value = meta_tags(doc, edit)
        tag = find_one(doc, tags, f"<meta {key}={value}>")
        check_mode(edit, tag is not None, f"a <meta {key}={value}>")
        if tag is None:
            line = (f"<meta {key}={q}{value}{q} "
                    f"content={doc.attr_value(edit.text, q)}{doc.void_close()}")
            return doc.insert_in_head([line], line)
        return doc.set_attr(tag, "content", edit.text,
                            compare=lambda a, b: collapse(a) == collapse(b))

    if edit.kind == "canonical":
        tag = find_one(doc, canonical_tags(doc), "<link rel=canonical>")
        check_mode(edit, tag is not None, "a rel=canonical")
        if tag is None:
            line = (f"<link rel={q}canonical{q} "
                    f"href={doc.attr_value(edit.text, q)}{doc.void_close()}")
            return doc.insert_in_head([line], line)
        return doc.set_attr(tag, "href", edit.text,
                            compare=lambda a, b: a.strip() == b)

    if edit.kind == "lang":
        tags = doc.tags("html")
        if len(tags) != 1:
            raise Refused(f"the file has {len(tags)} <html> tags; exactly one is needed "
                          "to set lang")
        return doc.set_attr(tags[0], "lang", edit.text,
                            compare=lambda a, b: a.strip().lower() == b.lower())

    raise Refused(f"unsupported edit {edit.kind}")


# --- JSON-LD in plain HTML ------------------------------------------------------------


def _is_ldjson(tag: Tag) -> bool:
    attr = tag.attr("type")
    return (attr is not None and attr.kind in ("quoted", "unquoted")
            and (attr.value or "").strip().lower() == "application/ld+json")


def _script_body(doc: Markup, tag: Tag) -> tuple[int, int]:
    close = re.compile(r"</script\s*>", re.IGNORECASE).search(doc.text, tag.end)
    if close is None:
        raise Refused("a JSON-LD <script> is never closed")
    return tag.end, close.start()


def _json_lines(node, indent: str, eol: str) -> str:
    return eol.join(f"{indent}  {line}" if line else line
                    for line in pretty_jsonld(node).split("\n"))


def html_jsonld(doc: Markup, edit: Edit) -> str:
    wanted = edit.value
    match: list[tuple[int, int, object]] = []
    for tag in doc.tags("script"):
        if not _is_ldjson(tag):
            continue
        start, end = _script_body(doc, tag)
        try:
            existing = json.loads(doc.text[start:end])
        except (json.JSONDecodeError, RecursionError) as exc:
            raise Refused("an existing JSON-LD block does not parse; fix it first so "
                          "a duplicate node is never added beside it") from exc
        if jsonld_match(existing, wanted):
            match.append((start, end, existing))
    if len(match) > 1:
        raise Refused(f"{len(match)} JSON-LD blocks hold {jsonld_type(wanted)}; "
                      "which one to replace is ambiguous")
    eol = newline_style(doc.text)
    if match:
        start, end, existing = match[0]
        if existing == wanted:
            return doc.text
        indent = line_indent(doc.text, start)
        body = doc.text[start:end]
        if "\n" not in body:
            return doc.splice(start, end, compact_jsonld(wanted))
        return doc.splice(start, end, eol + _json_lines(wanted, indent, eol) + eol + indent)
    q = doc.quote()
    open_tag = f"<script type={q}application/ld+json{q}>"
    lines = [open_tag, *[f"  {ln}" for ln in pretty_jsonld(wanted).split("\n")], "</script>"]
    return doc.insert_in_head(lines, f"{open_tag}{compact_jsonld(wanted)}</script>")


def soup_count(text: str, edit: Edit) -> int:
    """How many tags BeautifulSoup sees for `edit` -- the cross-check."""
    soup = BeautifulSoup(text, "lxml")

    def attr(tag, name):
        value = tag.get(name)
        return (" ".join(value) if isinstance(value, list) else value or "").strip().lower()

    if edit.kind == "title":
        return len([t for t in soup.find_all("title") if t.find_parent("svg") is None])
    if edit.kind == "lang":
        return len(soup.find_all("html"))
    if edit.kind == "canonical":
        return len([t for t in soup.find_all("link") if "canonical" in attr(t, "rel").split()])
    if edit.kind == "og":
        return len([t for t in soup.find_all("meta")
                    if edit.name in (attr(t, "property"), attr(t, "name"))])
    if edit.kind in ("description", "robots"):
        key = "description" if edit.kind == "description" else "robots"
        return len([t for t in soup.find_all("meta") if attr(t, "name") == key])
    return 0


class HtmlAdapter(Adapter):
    name = "html"
    frameworks = ("static", "jekyll", "hugo")
    suffixes = (".html", ".htm")

    def edit_one(self, ctx: Context, text: str, edit: Edit) -> str:
        doc = Markup(text)
        if edit.kind == "jsonld":
            return html_jsonld(doc, edit)
        ours = {"title": lambda: doc.tags("title"),
                "lang": lambda: doc.tags("html"),
                "canonical": lambda: canonical_tags(doc)}.get(
                    edit.kind, lambda: meta_tags(doc, edit)[0])()
        theirs = soup_count(text, edit)
        if edit.kind != "lang" and len(ours) != theirs:
            raise Refused(f"the parser sees {theirs} such tag(s) but {len(ours)} were "
                          "found in the source text; refusing a splice that may edit "
                          "the wrong one")
        return edit_head(doc, edit)

    def jsonld_health(self, text: str) -> tuple[int, int]:
        blocks = find_ldjson_scripts(BeautifulSoup(text, "lxml"))
        ok = 0
        for block in blocks:
            try:
                json.loads(block.string or "")
                ok += 1
            except (json.JSONDecodeError, RecursionError):
                pass
        return len(blocks), ok
