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
    parse_js_string,
)

LAYOUT_FILES = ("layout.tsx", "layout.jsx", "layout.ts", "layout.js")
MERGE_HAZARD = ("alternates", "openGraph", "robots", "twitter")

_METADATA = re.compile(
    r"^[ \t]*export\s+const\s+metadata\b\s*(?::\s*[A-Za-z_$][\w$.]*\s*)?=\s*", re.MULTILINE)
_GENERATE = re.compile(
    r"\bexport\s+(?:async\s+)?function\s+generateMetadata\b"
    r"|\bexport\s+(?:const|let|var)\s+generateMetadata\b")
_REEXPORT = re.compile(r"\bexport\s*\{[^}]*\b(?:metadata|generateMetadata)\b[^}]*\}")
_USE_CLIENT = re.compile(r"""^(?:\s|//[^\n]*\n|/\*.*?\*/)*(['"])use client\1""", re.DOTALL)
_DEFAULT_FN = re.compile(
    r"^[ \t]*export\s+default\s+(?:async\s+)?function\b[^\n]*$", re.MULTILINE)
_EXPORT_DEFAULT = re.compile(r"^[ \t]*export\s+default\b", re.MULTILINE)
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


def _generate_refusal(text: str) -> str | None:
    if _GENERATE.search(text):
        return ("refused: this file exports generateMetadata, which computes the "
                "metadata at request time; OmniRank never rewrites a function body. "
                "Edit the object it returns by hand")
    if _REEXPORT.search(text):
        return ("refused: metadata is re-exported from another module; the object "
                "that renders is not in this file")
    return None


def find_metadata(text: str) -> Obj | None:
    """The page's metadata object literal, or None when it has none."""
    comments = [(m.start(), m.end()) for m in re.finditer(r"/\*.*?\*/", text, re.DOTALL)]
    matches = [m for m in _METADATA.finditer(text)
               if not any(a <= m.start() < b for a, b in comments)]
    if len(matches) > 1:
        raise Refused("the file declares `export const metadata` more than once")
    if not matches:
        bare = re.sub(r"/\*.*?\*/|//[^\n]*", "", text, flags=re.DOTALL)
        if re.search(r"\bexport\b[^\n]*\bmetadata\b", bare):
            raise Refused("metadata is exported in a form this adapter does not "
                          "recognise (expected `export const metadata = { ... }`)")
        return None
    try:
        node = parse_object(text, matches[0].end())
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
    defaults = list(_EXPORT_DEFAULT.finditer(text))
    if len(defaults) != 1:
        raise Refused("the page has no metadata export and no single `export default` "
                      "to place one before")
    nested: object = value
    for key in reversed(edit_path[1:]):
        nested = {key: nested}
    eol = newline_style(text)
    block = (f"export const metadata = {{{eol}  {edit_path[0]}: {_render_value(nested)},"
             f"{eol}}};{eol}{eol}")
    at = defaults[0].start()
    return text[:at] + block + text[at:]


# --- JSON-LD in the page component -----------------------------------------------------


def _scan_braces(text: str, start: int) -> int:
    """Index just past the `}` matching the `{` at `start`, skipping strings."""
    depth, i = 0, start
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
    raise Refused("an unbalanced { } in a JSX attribute")


@dataclass
class _Script:
    start: int
    end: int
    literal: Str | None          # the __html string literal, when it is one


def _jsx_ld_scripts(text: str) -> list[_Script]:
    out = []
    for match in re.finditer(r"<script\b", text):
        i, attrs, closed = match.end(), {}, None
        while i < len(text):
            while i < len(text) and text[i] in " \t\r\n":
                i += 1
            if text.startswith("/>", i):
                closed, i = True, i + 2
                break
            if text[i:i + 1] == ">":
                closed, i = False, i + 1
                break
            name = _IDENT.match(text, i) or re.compile(r"[\w:-]+").match(text, i)
            if name is None:
                raise Refused("a <script> element this adapter cannot read")
            i = name.end()
            if text[i:i + 1] != "=":
                attrs[name.group(0)] = ""
                continue
            i += 1
            if text[i:i + 1] in "'\"":
                end = text.index(text[i], i + 1)
                attrs[name.group(0)] = text[i:end + 1]
                i = end + 1
            elif text[i:i + 1] == "{":
                end = _scan_braces(text, i)
                attrs[name.group(0)] = text[i:end]
                i = end
            else:
                raise Refused("a <script> attribute this adapter cannot read")
        kind = attrs.get("type", "").strip("{}").strip()
        if parse_js_string(kind) != "application/ld+json":
            continue
        if closed is not True:
            raise Refused("a JSON-LD <script> with children; only "
                          "dangerouslySetInnerHTML={{ __html: ... }} is recognised")
        html = attrs.get("dangerouslySetInnerHTML", "")
        lit = re.fullmatch(r"\{\{\s*__html\s*:\s*(.*?)\s*,?\s*\}\}", html, re.DOTALL)
        literal = None
        if lit is not None:
            parser = _Parser(text, match.start() + text[match.start():i].index(lit.group(1)))
            if parser.peek() in "'\"`":
                try:
                    node = parser.string()
                    if text[node.start:node.end] == lit.group(1):
                        literal = node
                except Dynamic:
                    literal = None
        out.append(_Script(match.start(), i, literal))
    return out


def _place_script(text: str) -> tuple[int, str]:
    """(insert index, indent) for a new child of the default export's returned
    JSX root. Refuses anything but the plain `export default function` shape."""
    defaults = list(_DEFAULT_FN.finditer(text))
    if len(defaults) != 1:
        raise Refused("the page does not have one `export default function` component "
                      "to place a JSON-LD <script> in")
    rest_start = defaults[0].start()
    returns = list(re.finditer(r"\breturn\s*\(", text[rest_start:]))
    if not returns:
        raise Refused("the default export does not `return (` a JSX element to place "
                      "a JSON-LD <script> in")
    if len(returns) > 1:
        raise Refused(f"the default export has {len(returns)} `return (` statements; "
                      "where the JSON-LD <script> belongs is ambiguous")
    i = rest_start + returns[0].end()
    while i < len(text) and text[i] in " \t\r\n":
        i += 1
    tag = re.compile(r"<([A-Za-z][\w.]*)?\b").match(text, i) if text[i:i + 1] == "<" else None
    if tag is None:
        raise Refused("the default export does not return a JSX element")
    j = tag.end()
    while j < len(text) and text[j] != ">":
        if text[j] == "{":
            j = _scan_braces(text, j)
            continue
        if text[j] in "'\"":
            j = text.index(text[j], j + 1) + 1
            continue
        j += 1
    if j >= len(text) or text[j - 1] == "/":
        raise Refused("the returned JSX element has no children to add a <script> to")
    return j + 1, line_indent(text, i) + "  "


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
        generated = _generate_refusal(text)
        if generated is not None:
            raise Refused(generated)
        if _USE_CLIENT.match(text):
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
        matches = []
        for script in _jsx_ld_scripts(text):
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
        at, indent = _place_script(text)
        eol = newline_style(text)
        element = (f'<script type="application/ld+json" '
                   f"dangerouslySetInnerHTML={{{{ __html: {literal} }}}} />")
        return text[:at] + f"{eol}{indent}{element}" + text[at:]

    def jsonld_health(self, text: str) -> tuple[int, int]:
        try:
            scripts = _jsx_ld_scripts(text)
        except Refused:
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
