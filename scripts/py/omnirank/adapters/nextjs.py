"""Next.js App Router adapter: the page's `export const metadata` object, and a
JSON-LD `<script>` in the page component.

The metadata object is parsed by a deliberately small recogniser, not a
JavaScript parser: an object literal whose keys are identifiers or strings and
whose values are strings, numbers, booleans, null, arrays and nested objects of
the same. Anything else -- a spread, a variable, a function call, a template
literal with `${}`, a computed or shorthand key -- refuses the whole edit,
because what the page renders can no longer be read off the source.

`generateMetadata` computes metadata at request time; this adapter never
rewrites a function body and refuses with that reason.

Next.js merges metadata SHALLOWLY down the layout tree: a page that declares
`openGraph` (or `alternates`, `robots`, `twitter`) replaces the layout's whole
object, silently dropping fields the layout set. So adding one of those keys
to a page is refused when an ancestor layout declares it (or computes its
metadata, so it cannot be ruled out). A layout `title.template` would wrap a
plain page title; when one exists (or cannot be ruled out) the title is
written as `{ absolute: "..." }`, which renders exactly the requested text.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..fixes.base import newline_style
from .base import (
    Adapter,
    Context,
    Edit,
    Refused,
    check_mode,
    compact_jsonld,
    js_string,
    jsonld_match,
    jsonld_type,
    line_indent,
    line_start,
    parse_js_string,
)
from .jsx import JsxTag, Lexed, Unreadable, lex

LAYOUT_FILES = ("layout.tsx", "layout.jsx", "layout.ts", "layout.js")
MERGE_HAZARD = ("alternates", "openGraph", "robots", "twitter")

_GENERATE = re.compile(
    r"\bexport\s+(?:async\s+)?function\s+generateMetadata\b"
    r"|\bexport\s+(?:const|let|var)\s+generateMetadata\b")
_REEXPORT = re.compile(r"\bexport\s*\{[^}]*\b(?:metadata|generateMetadata)\b[^}]*\}"
                       r"|\bexport\s*\*")
_PROLOGUE_GAP = re.compile(r"(?:[\s\ufeff;]|//[^\n]*(?:\n|$)|/\*.*?\*/)*", re.DOTALL)
_DIRECTIVE = re.compile(r"'[^'\\\n]*'|\"[^\"\\\n]*\"")
_TEXT_EXPORT = re.compile(r"\bexport\s+const\s+metadata\b")
_METADATA_WORD = re.compile(r"(?<![\w$])metadata(?![\w$])")


def is_client_component(text: str) -> bool:
    """True when the directive prologue (string-literal statements before the
    first other statement, e.g. 'use strict' then 'use client') has 'use client'."""
    i = 0
    while True:
        i = _PROLOGUE_GAP.match(text, i).end()
        directive = _DIRECTIVE.match(text, i)
        if directive is None:
            return False
        if directive.group(0)[1:-1] == "use client":
            return True
        i = directive.end()
_IDENT = re.compile(r"[A-Za-z_$][\w$]*")
_NUMBER = re.compile(r"-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")

OG_KEYS = {"og:title": "title", "og:description": "description", "og:url": "url",
           "og:type": "type", "og:site_name": "siteName", "og:locale": "locale",
           "og:image": "images"}


class Dynamic(Exception):
    """The source is not a simple object literal."""


# --- a minimal object-literal recogniser -------------------------------------------------


@dataclass
class Node:
    start: int
    end: int


@dataclass
class Str(Node):
    value: str
    quote: str


@dataclass
class Prop:
    key: str
    start: int
    end: int
    value: Node


@dataclass
class Obj(Node):
    props: list[Prop] = field(default_factory=list)
    trailing_comma: int | None = None       # index of a comma after the last prop

    def get(self, key: str) -> Prop | None:
        found = [p for p in self.props if p.key == key]
        if len(found) > 1:
            raise Refused(f"the metadata object declares {key!r} twice")
        return found[0] if found else None


@dataclass
class Other(Node):
    pass


class _Parser:
    def __init__(self, text: str, pos: int):
        self.text = text
        self.pos = pos

    def skip(self) -> None:
        text = self.text
        while self.pos < len(text):
            ch = text[self.pos]
            if ch in " \t\r\n﻿":
                self.pos += 1
            elif text.startswith("//", self.pos):
                end = text.find("\n", self.pos)
                self.pos = len(text) if end == -1 else end
            elif text.startswith("/*", self.pos):
                end = text.find("*/", self.pos + 2)
                if end == -1:
                    raise Dynamic("an unterminated comment")
                self.pos = end + 2
            else:
                return

    def peek(self) -> str:
        self.skip()
        return self.text[self.pos:self.pos + 1]

    def string(self) -> Str:
        quote = self.text[self.pos]
        i = self.pos + 1
        while i < len(self.text):
            ch = self.text[i]
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                raw = self.text[self.pos:i + 1]
                value = parse_js_string(raw)
                if value is None:
                    raise Dynamic("a template literal with ${...} or a malformed string")
                node = Str(self.pos, i + 1, value, quote)
                self.pos = i + 1
                return node
            if ch == "\n" and quote != "`":
                break
            i += 1
        raise Dynamic("an unterminated string")

    def value(self) -> Node:
        ch = self.peek()
        start = self.pos
        if ch == "{":
            return self.obj()
        if ch == "[":
            self.pos += 1
            while self.peek() != "]":
                if self.peek() == "":
                    raise Dynamic("an unterminated array")
                self.value()
                if self.peek() == ",":
                    self.pos += 1
                elif self.peek() != "]":
                    raise Dynamic("an array that is not a plain list of literals")
            self.pos += 1
            return Other(start, self.pos)
        if ch in "'\"`":
            return self.string()
        number = _NUMBER.match(self.text, self.pos)
        if number:
            self.pos = number.end()
            return Other(start, self.pos)
        ident = _IDENT.match(self.text, self.pos)
        if ident and ident.group(0) in ("true", "false", "null"):
            self.pos = ident.end()
            return Other(start, self.pos)
        found = ident.group(0) if ident else self.text[self.pos:self.pos + 12]
        raise Dynamic(f"a computed value ({found.strip() or 'end of file'}...)")

    def obj(self) -> Obj:
        start = self.pos
        self.pos += 1
        node = Obj(start, start)
        while True:
            ch = self.peek()
            if ch == "}":
                self.pos += 1
                node.end = self.pos
                return node
            if ch == "":
                raise Dynamic("an unterminated object")
            if self.text.startswith("...", self.pos):
                raise Dynamic("a spread (...)")
            prop_start = self.pos
            if ch in "'\"":
                key = self.string().value
            else:
                ident = _IDENT.match(self.text, self.pos)
                if ident is None:
                    raise Dynamic("a computed key")
                key = ident.group(0)
                self.pos = ident.end()
            if self.peek() != ":":
                raise Dynamic(f"a shorthand or method property ({key})")
            self.pos += 1
            value = self.value()
            node.props.append(Prop(key, prop_start, value.end, value))
            node.trailing_comma = None
            if self.peek() == ",":
                node.trailing_comma = self.pos
                self.pos += 1
            elif self.peek() != "}":
                raise Dynamic(f"an expression after {key!r}")


def parse_object(text: str, start: int) -> Obj:
    parser = _Parser(text, start)
    if parser.peek() != "{":
        raise Dynamic("metadata is not an object literal")
    return parser.obj()


# --- the metadata export ------------------------------------------------------------------


def lexed(text: str) -> Lexed:
    try:
        return lex(text)
    except Unreadable as exc:
        raise Refused(f"the file cannot be read reliably ({exc}); OmniRank refuses "
                      "rather than guess where its code is") from exc


def _top_exports(lx: Lexed) -> list[list]:
    """For each module-level `export`, the tokens up to the next `;`/`=`/`(`/`{`
    at that level (enough to name what it exports)."""
    out, tokens = [], lx.tokens
    for index, token in enumerate(tokens):
        if token.kind != "ident" or token.text != "export" or token.depth != 0:
            continue
        head = []
        for nxt in tokens[index + 1:index + 8]:
            head.append(nxt)
            if nxt.kind == "punct" and nxt.text in ";=(":
                break
        out.append([token, *head])
    return out


def _generate_refusal(text: str) -> str | None:
    try:
        lx = lex(text)
    except Unreadable as exc:
        return f"refused: the file cannot be read reliably ({exc})"
    for export in _top_exports(lx):
        words = [t.text for t in export[1:]]
        if "generateMetadata" in words[:4] and words[:1] != ["{"]:
            return ("refused: this file exports generateMetadata, which computes the "
                    "metadata at request time; OmniRank never rewrites a function body. "
                    "Edit the object it returns by hand")
        if words[:1] == ["*"]:
            return ("refused: the file re-exports `*` from another module, which may "
                    "include metadata; the object that renders cannot be proven to be "
                    "in this file")
        if words[:1] == ["{"]:
            close = next((i for i, t in enumerate(lx.tokens)
                          if t.start > export[1].start and t.text == "}"), None)
            names = {t.text for t in lx.tokens[lx.tokens.index(export[1]):close]}
            if names & {"metadata", "generateMetadata"}:
                return ("refused: metadata is re-exported from another module; the "
                        "object that renders is not in this file")
    return None


def find_metadata(text: str) -> Obj | None:
    """The page's metadata object literal, or None when it has none.

    Exports are found with the lexer, so an `export const metadata` inside a
    string, a template literal or a comment is never seen.
    """
    lx = lexed(text)
    found = []
    for export in _top_exports(lx):
        words = [t.text for t in export[1:]]
        if "metadata" not in words[:3]:
            continue
        if words[:2] != ["const", "metadata"]:
            raise Refused("metadata is exported in a form this adapter does not "
                          "recognise (expected `export const metadata = { ... }`)")
        found.append(export)
    if len(found) > 1:
        raise Refused("the file declares `export const metadata` more than once")
    if not found:
        return None
    # Belt and braces: the raw text must agree with the lexer.
    textual = list(_TEXT_EXPORT.finditer(text))
    if len(textual) != 1 or textual[0].start() != found[0][0].start:
        raise Refused(f"the text holds {len(textual)} `export const metadata` "
                      "occurrence(s) and the code scan disagrees about which one is "
                      "real; refusing rather than guess")
    name = found[0][2]
    match = re.compile(r"\s*(?::\s*[A-Za-z_$][\w$.]*\s*)?=\s*").match(text, name.end)
    if match is None:
        raise Refused("the metadata export has a type annotation or initialiser this "
                      "adapter does not recognise")
    try:
        node = parse_object(text, match.end())
    except Dynamic as exc:
        raise Refused(f"the metadata export is not a simple object literal ({exc}); "
                      "OmniRank only edits literal values it can read") from exc
    tail = text[node.end:]
    if not re.match(r"[ \t]*(?:satisfies\s+[A-Za-z_$][\w$.]*\s*)?(?:;|\r?\n|$)", tail):
        raise Refused("the metadata object is followed by an expression OmniRank "
                      "does not recognise")
    return node


def _ancestor_layouts(ctx: Context) -> list[tuple[str, str]]:
    """(rel path, text) of every layout from the page's directory up to app/."""
    out = []
    page_dir = ctx.path.parent
    app_dirs = [ctx.root / "app", ctx.root / "src" / "app"]
    app_root = next((d for d in app_dirs if page_dir == d or d in page_dir.parents), None)
    if app_root is None:
        raise Refused(f"{ctx.rel} is not under app/ or src/app/")
    current = page_dir
    while True:
        for name in LAYOUT_FILES:
            path = current / name
            if path.is_file():
                try:
                    out.append((path.relative_to(ctx.root).as_posix(),
                                path.read_text(encoding="utf-8")))
                except (OSError, UnicodeDecodeError) as exc:
                    raise Refused(f"cannot read layout {path.name} ({exc})") from exc
        if current == app_root:
            return out
        current = current.parent


def _layout_declares(layouts, key: str) -> str | None:
    """The first layout that sets `key` (or might, via generateMetadata)."""
    for rel, text in layouts:
        if _GENERATE.search(text) or _REEXPORT.search(text):
            return f"{rel} (computes its metadata, so {key} cannot be ruled out)"
        if re.search(rf"\b{re.escape(key)}\s*:", text):
            return rel
    return None


def _render_value(value) -> str:
    if isinstance(value, str):
        return js_string(value)
    if isinstance(value, dict):
        inner = ", ".join(f"{k}: {_render_value(v)}" for k, v in value.items())
        return "{ " + inner + " }"
    raise TypeError(value)


def _insert_prop(text: str, obj: Obj, key: str, value) -> str:
    """Add `key: value` as the object's last property, matching its layout."""
    rendered = f"{key}: {_render_value(value)}"
    eol = newline_style(text)
    if not obj.props:
        inner = text[obj.start + 1:obj.end - 1]
        if "\n" in inner:
            indent = line_indent(text, obj.start) + "  "
            return text[:obj.start + 1] + f"{eol}{indent}{rendered},{eol}" + \
                line_indent(text, obj.start) + text[obj.end - 1:]
        return text[:obj.start + 1] + f" {rendered} " + text[obj.end - 1:]
    last = obj.props[-1]
    multiline = "\n" in text[obj.start:last.start]
    if multiline:
        indent = line_indent(text, last.start)
        if obj.trailing_comma is not None:
            at = obj.trailing_comma + 1
            return text[:at] + f"{eol}{indent}{rendered}," + text[at:]
        return text[:last.end] + f",{eol}{indent}{rendered}" + text[last.end:]
    if obj.trailing_comma is not None:
        at = obj.trailing_comma + 1
        return text[:at] + f" {rendered}," + text[at:]
    return text[:last.end] + f", {rendered}" + text[last.end:]


def _set_path(text: str, obj: Obj, path: list[str], value: str,
              hazard: str | None, edit: Edit | None = None) -> str:
    """Set the string at `path` inside `obj`, creating objects on the way."""
    node = obj
    what = f"metadata.{'.'.join(path)}"
    for depth, key in enumerate(path):
        prop = node.get(key)
        last = depth == len(path) - 1
        if prop is None:
            if edit is not None:
                check_mode(edit, False, what)
            if depth == 0 and hazard is not None:
                raise Refused(f"adding `{key}` to this page would replace the whole "
                              f"`{key}` object set by {hazard} (Next.js merges "
                              "metadata shallowly); add it there or by hand")
            nested: object = value
            for inner in reversed(path[depth + 1:]):
                nested = {inner: nested}
            return _insert_prop(text, node, key, nested)
        if last:
            if edit is not None:
                check_mode(edit, True, what)
            if not isinstance(prop.value, Str):
                raise Refused(f"metadata.{'.'.join(path)} is not a plain string")
            if prop.value.value == value:
                return text
            quote = prop.value.quote if prop.value.quote in "'\"" else '"'
            return text[:prop.value.start] + js_string(value, quote) + text[prop.value.end:]
        if not isinstance(prop.value, Obj):
            raise Refused(f"metadata.{'.'.join(path[:depth + 1])} is not a plain object")
        node = prop.value
    return text


def _edit_title(text: str, obj: Obj, value: str, layouts) -> str:
    template = None
    for rel, layout in layouts:
        if _GENERATE.search(layout) or re.search(r"\btemplate\s*:", layout):
            template = rel
            break
    prop = obj.get("title")
    if template is None:
        if prop is not None and isinstance(prop.value, Obj):
            keys = [p.key for p in prop.value.props]
            if keys == ["absolute"]:
                return _set_path(text, obj, ["title", "absolute"], value, None)
            raise Refused("metadata.title is an object with "
                          f"{', '.join(keys) or 'no keys'}; only a string or "
                          "{ absolute } title is edited")
        return _set_path(text, obj, ["title"], value, None)
    # A layout may wrap a plain title in its template: write { absolute }.
    if prop is None:
        return _insert_prop(text, obj, "title", {"absolute": value})
    if isinstance(prop.value, Str):
        return text[:prop.value.start] + _render_value({"absolute": value}) + \
            text[prop.value.end:]
    if isinstance(prop.value, Obj) and [p.key for p in prop.value.props] == ["absolute"]:
        return _set_path(text, obj, ["title", "absolute"], value, None)
    raise Refused("metadata.title is an object this adapter does not edit")


def _insert_metadata(text: str, edit_path: list[str], value) -> str:
    """A page with no metadata export: add one before `export default`."""
    mentions = len(_METADATA_WORD.findall(text))
    if mentions:
        raise Refused(f"the page has no recognised metadata export but mentions "
                      f"`metadata` {mentions} time(s) (in a comment, string or another "
                      "declaration); adding an export could duplicate or shadow it")
    tokens = lexed(text).tokens
    defaults = [t for i, t in enumerate(tokens[:-1])
                if t.depth == 0 and t.text == "export" and tokens[i + 1].text == "default"
                and not text[line_start(text, t.start):t.start].strip()]
    if len(defaults) != 1:
        raise Refused("the page has no metadata export and no single `export default` "
                      "starting a line to place one before")
    nested: object = value
    for key in reversed(edit_path[1:]):
        nested = {key: nested}
    eol = newline_style(text)
    block = (f"export const metadata = {{{eol}  {edit_path[0]}: {_render_value(nested)},"
             f"{eol}}};{eol}{eol}")
    at = line_start(text, defaults[0].start)
    return text[:at] + block + text[at:]


# --- JSON-LD in the page component -----------------------------------------------------


@dataclass
class _Script:
    start: int
    end: int
    literal: Str | None          # the __html string literal, when it is one


def _attr_string(tag: JsxTag, name: str) -> str | None:
    """A JSX attribute's value when it is a plain string ("x" or {"x"})."""
    attr = tag.attr(name)
    if attr is None or not attr.raw:
        return None
    raw = attr.raw[1:-1].strip() if attr.raw.startswith("{") else attr.raw
    return parse_js_string(raw)


def _jsx_ld_scripts(text: str, lx: Lexed) -> list[_Script]:
    """Every JSON-LD <script>/<Script>; refuses when the file mentions
    `application/ld+json` anywhere this could not account for."""
    out = []
    for tag in lx.tags:
        if tag.name not in ("script", "Script"):
            continue
        if _attr_string(tag, "type") != "application/ld+json":
            continue
        literal = None
        html = tag.attr("dangerouslySetInnerHTML")
        if tag.self_closing and html is not None:
            inner = re.fullmatch(r"\{\{\s*__html\s*:\s*(.*?)\s*,?\s*\}\}", html.raw,
                                 re.DOTALL)
            if inner is not None:
                at = html.start + html.raw.index(inner.group(1))
                parser = _Parser(text, at)
                try:
                    node = parser.string() if text[at:at + 1] in "'\"`" else None
                except Dynamic:
                    node = None
                if node is not None and text[node.start:node.end] == inner.group(1):
                    literal = node
        out.append(_Script(tag.start, tag.end, literal))
    mentions = text.count("application/ld+json")
    if mentions != len(out):
        raise Refused(f"the file mentions application/ld+json {mentions} time(s) but "
                      f"{len(out)} JSON-LD <script> element(s) were recognised; refusing "
                      "rather than risk adding a duplicate")
    return out


def _place_script(text: str, lx: Lexed) -> tuple[int, str]:
    """(insert index, indent) for a new first child of the JSX root that the
    default-exported function component returns at its own body level."""
    tokens = lx.tokens
    starts = [i for i, t in enumerate(tokens)
              if t.depth == 0 and t.text == "export" and i + 2 < len(tokens)
              and tokens[i + 1].text == "default"]
    shape = ("the page does not have one `export default function` component to place a "
             "JSON-LD <script> in")
    if len(starts) != 1:
        raise Refused(shape)
    i = starts[0] + 2
    if tokens[i].text == "async":
        i += 1
    if tokens[i].text != "function":
        raise Refused(shape)
    i += 1
    if tokens[i].kind == "ident":
        i += 1
    if tokens[i].text != "(":
        raise Refused(shape)
    level = 0
    while i < len(tokens):
        if tokens[i].text == "(":
            level += 1
        elif tokens[i].text == ")":
            level -= 1
            if level == 0:
                break
        i += 1
    body = next((k for k in range(i + 1, len(tokens))
                 if tokens[k].text == "{" and tokens[k].depth == 0), None)
    if body is None:
        raise Refused(shape)
    close = next((k for k in range(body + 1, len(tokens))
                  if tokens[k].text == "}" and tokens[k].depth == 0), len(tokens))
    returns = [k for k in range(body + 1, close)
               if tokens[k].text == "return" and tokens[k].depth == 1
               and k + 1 < len(tokens) and tokens[k + 1].text == "("]
    if not returns:
        raise Refused("the default export does not `return (` a JSX element at its own "
                      "body level to place a JSON-LD <script> in")
    if len(returns) > 1:
        raise Refused(f"the default export has {len(returns)} `return (` statements; "
                      "where the JSON-LD <script> belongs is ambiguous")
    paren = tokens[returns[0] + 1]
    root = next((tag for tag in lx.tags if tag.start > paren.start), None)
    if root is None or text[paren.end:root.start].strip():
        raise Refused("the default export does not return a JSX element")
    if root.self_closing:
        raise Refused("the returned JSX element has no children to add a <script> to")
    return root.end, line_indent(text, root.start) + "  "


class NextAdapter(Adapter):
    name = "nextjs"
    frameworks = ("next-app-router",)
    suffixes = (".tsx", ".jsx", ".ts", ".js")

    def describe(self, ctx: Context, text: str) -> str | None:
        return _generate_refusal(text)

    def edit_one(self, ctx: Context, text: str, edit: Edit) -> str:
        if edit.kind == "jsonld":
            return self._jsonld(ctx, text, edit)
        if edit.kind == "lang":
            raise Refused("in the App Router, <html lang> lives in the root layout and "
                          "applies to every route (and differs per locale on a "
                          "multilingual site); set it there by hand")
        lexed(text)
        generated = _generate_refusal(text)
        if generated is not None:
            raise Refused(generated)
        if is_client_component(text):
            raise Refused("the page is a Client Component ('use client'); Next.js only "
                          "reads metadata from Server Components")
        if edit.kind == "og" and edit.name == "og:image":
            path = ["openGraph", "images"]
        elif edit.kind == "og":
            path = ["openGraph", OG_KEYS[edit.name or ""]]
        else:
            path = {"title": ["title"], "description": ["description"],
                    "canonical": ["alternates", "canonical"],
                    "robots": ["robots"]}[edit.kind]
        layouts = _ancestor_layouts(ctx)
        obj = find_metadata(text)
        hazard = _layout_declares(layouts, path[0]) if path[0] in MERGE_HAZARD else None
        if obj is None:
            check_mode(edit, False, f"metadata.{'.'.join(path)}")
            if hazard is not None:
                raise Refused(f"adding `{path[0]}` to this page would replace the whole "
                              f"`{path[0]}` object set by {hazard} (Next.js merges "
                              "metadata shallowly); add it there or by hand")
            if edit.kind == "title" and any(
                    _GENERATE.search(t) or re.search(r"\btemplate\s*:", t)
                    for _, t in layouts):
                return _insert_metadata(text, ["title"], {"absolute": edit.text})
            return _insert_metadata(text, path, edit.text)
        if edit.kind == "title":
            return _edit_title(text, obj, edit.text, layouts)
        return _set_path(text, obj, path, edit.text, hazard, edit)

    def _jsonld(self, ctx: Context, text: str, edit: Edit) -> str:
        if not ctx.rel.lower().endswith((".tsx", ".jsx", ".js")):
            raise Refused(f"{Path(ctx.rel).name} cannot contain JSX")
        wanted = edit.value
        lx = lexed(text)
        matches = []
        for script in _jsx_ld_scripts(text, lx):
            if script.literal is None:
                raise Refused("an existing JSON-LD <script> is computed (not a string "
                              "literal), so it cannot be proven to be a different node; "
                              "refusing to add a second one")
            try:
                existing = json.loads(script.literal.value)
            except (json.JSONDecodeError, RecursionError) as exc:
                raise Refused("an existing JSON-LD block does not parse") from exc
            if jsonld_match(existing, wanted):
                matches.append((script, existing))
        if len(matches) > 1:
            raise Refused(f"{len(matches)} JSON-LD blocks hold {jsonld_type(wanted)}; "
                          "which one to replace is ambiguous")
        literal = js_string(compact_jsonld(wanted))
        if matches:
            script, existing = matches[0]
            if existing == wanted:
                return text
            node = script.literal
            return text[:node.start] + literal + text[node.end:]
        at, indent = _place_script(text, lx)
        eol = newline_style(text)
        element = (f'<script type="application/ld+json" '
                   f"dangerouslySetInnerHTML={{{{ __html: {literal} }}}} />")
        return text[:at] + f"{eol}{indent}{element}" + text[at:]

    def jsonld_health(self, text: str) -> tuple[int, int]:
        try:
            scripts = _jsx_ld_scripts(text, lex(text))
        except (Refused, Unreadable):
            return (-1, -1)
        ok = 0
        for script in scripts:
            if script.literal is None:
                ok += 1               # computed: cannot be evaluated, counted as is
                continue
            try:
                json.loads(script.literal.value)
                ok += 1
            except (json.JSONDecodeError, RecursionError):
                pass
        return len(scripts), ok
