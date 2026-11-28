"""Astro adapter: a page's `<head>`, or the props it passes to its layout.

Two page shapes are recognised; everything else is refused:

1. **The page has its own `<head>`.** Tags are edited exactly as in plain HTML
   (shared `Markup` machinery). A value written as `{name}` is followed to a
   `const name = "..."` in the frontmatter and that literal is edited -- only
   when `name` is used exactly once, so the edit cannot leak into another tag.
   Any other expression is refused.
2. **The page is wrapped in one layout component** (`<Base title="...">...
   </Base>`, imported from an `.astro` file). The layout is READ, never
   written: an edit is made only when the layout renders that tag from a prop
   (`<title>{title}</title>` with `title` from `Astro.props`), and then the
   page's prop is set. A layout that hard-codes the tag, or does not render it,
   is refused -- editing the layout would change every page that uses it.

JSON-LD is written as `<script type="application/ld+json" set:html={"..."} />`
(a JS string literal, so Astro never parses the JSON as an expression), in the
`<head>` for shape 1 and as the first child of the layout element for shape 2.
"""
from __future__ import annotations

import json
import re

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
from .html import Markup, Tag, _is_ldjson, _script_body, canonical_tags, edit_head, meta_tags

_FRONTMATTER = re.compile(r"\A(﻿?)---[ \t]*\r?\n(.*?)(?:\r?\n)?---[ \t]*(?:\r?\n|\Z)",
                          re.DOTALL)
_IMPORT = re.compile(r"""^\s*import\s+([A-Za-z_$][\w$]*)\s+from\s+(['"])([^'"]+\.astro)\2""",
                     re.MULTILINE)
_PROPS = re.compile(r"\bconst\s*\{([^{}]*)\}\s*=\s*Astro\.props\b")
_IDENT = re.compile(r"[A-Za-z_$][\w$]*")


def split(text: str) -> tuple[int, int, int]:
    """(frontmatter body start, frontmatter body end, template start)."""
    match = _FRONTMATTER.match(text)
    if match is None:
        if text.lstrip("﻿").startswith("---"):
            raise Refused("the frontmatter fence is not closed")
        return 0, 0, 0
    return match.start(2), match.end(2), match.end()


def _resolver(text: str, fm: tuple[int, int], template_start: int):
    def resolve(expr: str) -> tuple[int, int, str, str]:
        name = expr.strip()
        if not _IDENT.fullmatch(name):
            raise Refused(f"the value is an expression ({{{expr.strip()}}}), not text "
                          "OmniRank can read")
        front = text[fm[0]:fm[1]]
        decls = list(re.finditer(rf"\b(const|let|var)\s+{re.escape(name)}\b\s*=\s*", front))
        if len(decls) != 1 or decls[0].group(1) != "const":
            raise Refused(f"{{{name}}} is not a single `const {name} = \"...\"` in the "
                          "frontmatter")
        start = fm[0] + decls[0].end()
        quote = text[start:start + 1]
        if quote not in "'\"`":
            raise Refused(f"`const {name}` is not a string literal")
        end = start + 1
        while end < len(text) and text[end] != quote:
            end += 2 if text[end] == "\\" else 1
        value = parse_js_string(text[start:end + 1])
        if value is None or not re.match(r"[ \t]*(?:;|\r?\n|\Z)", text[end + 1:fm[1]] or ""):
            raise Refused(f"`const {name}` is not a plain string literal")
        uses = _uses(name, front) + sum(
            _uses(name, expr) for expr in re.findall(r"\{([^{}]*)\}", text[template_start:]))
        if uses != 2:
            raise Refused(f"`{name}` is used {uses - 1} times; editing it would change "
                          "more than this one tag")
        return start, end + 1, value, quote if quote in "'\"" else '"'
    return resolve


_STRINGS = re.compile(r"""'(?:\\.|[^'\\\n])*'|"(?:\\.|[^"\\\n])*"|`(?:\\.|[^`\\])*`"""
                      r"|//[^\n]*|/\*.*?\*/", re.DOTALL)


def _uses(name: str, code: str) -> int:
    """How often identifier `name` occurs in JS `code`, ignoring strings/comments."""
    bare = _STRINGS.sub("''", code)
    return len(re.findall(rf"(?<![\w$.]){re.escape(name)}(?![\w$])", bare))


def _ld_scripts(doc: Markup) -> list[tuple[Tag, str, int, int, object | None]]:
    """(tag, form, value start, value end, parsed JSON or None if computed)."""
    out = []
    for tag in doc.tags("script"):
        if not _is_ldjson(tag):
            continue
        html = tag.attr("set:html")
        if html is not None:
            if html.kind == "expr":
                raw = (html.value or "").strip()
                value = parse_js_string(raw)
                if value is None:
                    out.append((tag, "computed", 0, 0, None))
                    continue
                offset = html.value_start + 1 + (html.value or "").index(raw)
                out.append((tag, "literal", offset, offset + len(raw), _loads(value)))
            else:
                out.append((tag, "attr", html.value_start, html.value_end,
                            _loads(html.value or "")))
            continue
        if tag.self_closing:
            continue
        start, end = _script_body(doc, tag)
        out.append((tag, "body", start, end, _loads(doc.text[start:end])))
    return out


def _loads(raw: str):
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise Refused("an existing JSON-LD block does not parse; fix it first so a "
                      "duplicate node is never added beside it") from exc


def _jsonld(doc: Markup, edit: Edit, insert) -> str:
    wanted = edit.value
    matches = []
    for _tag, form, start, end, existing in _ld_scripts(doc):
        if form == "computed":
            raise Refused("an existing JSON-LD <script> is computed (set:html with an "
                          "expression), so it cannot be proven to be a different node; "
                          "refusing to add a second one")
        if jsonld_match(existing, wanted):
            matches.append((form, start, end, existing))
    if len(matches) > 1:
        raise Refused(f"{len(matches)} JSON-LD blocks hold {jsonld_type(wanted)}; "
                      "which one to replace is ambiguous")
    if matches:
        form, start, end, existing = matches[0]
        if existing == wanted:
            return doc.text
        if form == "literal":
            return doc.splice(start, end, js_string(compact_jsonld(wanted)))
        if form == "body":
            return doc.splice(start, end, compact_jsonld(wanted))
        raise Refused("the existing JSON-LD block is a quoted set:html attribute; "
                      "rewrite it as set:html={...} first")
    element = (f'<script type="application/ld+json" '
               f"set:html={{{js_string(compact_jsonld(wanted))}}} />")
    return insert(element)


# --- shape 2: a page wrapped in a layout component ----------------------------------------


def _wrapper(text: str, fm: tuple[int, int], template_start: int) -> tuple[str, str] | None:
    """(component name, import path) when the template is one imported
    `.astro` component wrapping everything, else None."""
    doc = Markup(text, start=template_start, astro=True)
    first = re.compile(r"<([A-Za-z][\w.]*)").search(text, template_start)
    while first is not None and not doc.live(first.start()):
        first = re.compile(r"<([A-Za-z][\w.]*)").search(text, first.end())
    if first is None or not first.group(1)[:1].isupper():
        return None
    name = first.group(1)
    imports = {m.group(1): m.group(3) for m in _IMPORT.finditer(text[fm[0]:fm[1]])}
    if name not in imports:
        return None
    if not text.rstrip().endswith(f"</{name}>") or len(doc.tags(name)) != 1:
        return None
    if re.sub(r"<!--.*?-->", "", text[template_start:first.start()], flags=re.DOTALL).strip():
        return None
    return name, imports[name]


def _layout_prop(layout: str, layout_rel: str, edit: Edit) -> str:
    """The prop name through which the layout renders `edit`'s tag."""
    fm0, fm1, tstart = split(layout)
    front = layout[fm0:fm1]
    local_to_prop: dict[str, str] = {}
    for match in _PROPS.finditer(front):
        for part in match.group(1).split(","):
            part = part.split("=")[0].strip()
            if not part or part.startswith("..."):
                continue
            prop, _, local = part.partition(":")
            prop, local = prop.strip(), (local.strip() or prop.strip())
            if _IDENT.fullmatch(prop) and _IDENT.fullmatch(local):
                local_to_prop[local] = prop

    def prop_of(expr: str | None) -> str | None:
        expr = (expr or "").strip()
        direct = re.fullmatch(r"Astro\.props\.([A-Za-z_$][\w$]*)", expr)
        if direct:
            return direct.group(1)
        return local_to_prop.get(expr)

    doc = Markup(layout, start=tstart, astro=True)
    what = {"title": "<title>", "description": "<meta name=description>",
            "robots": "<meta name=robots>", "canonical": "<link rel=canonical>",
            "og": f"<meta property={edit.name}>", "lang": "<html lang>"}[edit.kind]
    if edit.kind == "title":
        tags = doc.tags("title")
        if len(tags) == 1:
            close = re.compile(r"</title\s*>", re.IGNORECASE).search(layout, tags[0].end)
            body = layout[tags[0].end:close.start()] if close else ""
            expr = re.fullmatch(r"\s*\{([^{}]*)\}\s*", body)
            prop = prop_of(expr.group(1)) if expr else None
            if prop:
                return prop
    else:
        if edit.kind == "lang":
            tags, attr = doc.tags("html"), "lang"
        elif edit.kind == "canonical":
            tags, attr = canonical_tags(doc), "href"
        else:
            tags, attr = meta_tags(doc, edit)[0], "content"
        if len(tags) == 1:
            value = tags[0].attr(attr)
            prop = prop_of(value.value) if value is not None and value.kind == "expr" else None
            if prop:
                return prop
        elif len(tags) > 1:
            raise Refused(f"the layout {layout_rel} renders {len(tags)} {what} tags")
    raise Refused(f"the page's <head> comes from the layout {layout_rel}, which does not "
                  f"render {what} from a prop; editing the layout would change every "
                  "page that uses it, so set it there by hand")


class AstroAdapter(Adapter):
    name = "astro"
    frameworks = ("astro",)
    suffixes = (".astro",)

    def edit_one(self, ctx: Context, text: str, edit: Edit) -> str:
        fm0, fm1, tstart = split(text)
        doc = Markup(text, start=tstart, astro=True,
                     resolve=_resolver(text, (fm0, fm1), tstart))
        try:
            doc.head()
            has_head = True
        except Refused:
            has_head = bool(re.search(r"</head\s*>", text[tstart:], re.IGNORECASE))
            if has_head:
                raise
        if has_head:
            if edit.kind == "jsonld":
                return _jsonld(doc, edit, lambda element: doc.insert_in_head(
                    [element], element))
            return edit_head(doc, edit)
        return self._via_layout(ctx, text, doc, (fm0, fm1), tstart, edit)

    def _via_layout(self, ctx: Context, text: str, doc: Markup, fm, tstart, edit) -> str:
        wrapper = _wrapper(text, fm, tstart)
        if wrapper is None:
            raise Refused("the page has no <head> and is not one imported layout "
                          "component wrapping the whole template; where its head tags "
                          "come from cannot be proven")
        name, spec = wrapper
        tag = doc.tags(name)[0]
        if edit.kind == "jsonld":
            if tag.self_closing:
                raise Refused(f"<{name} /> has no children to add a JSON-LD <script> to")

            def insert(element: str) -> str:
                eol = newline_style(text)
                indent = line_indent(text, tag.start) + "  "
                return text[:tag.end] + f"{eol}{indent}{element}" + text[tag.end:]
            return _jsonld(doc, edit, insert)
        if not spec.startswith("."):
            raise Refused(f"the layout {spec} is not a relative import inside the project")
        root = ctx.root.resolve()
        layout_path = (ctx.path.parent / spec).resolve()
        if not layout_path.is_relative_to(root) or not layout_path.is_file():
            raise Refused(f"the layout {spec} is not a file inside the project")
        try:
            layout = layout_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise Refused(f"the layout {spec} cannot be read ({exc})") from exc
        layout_rel = layout_path.relative_to(root).as_posix()
        prop = _layout_prop(layout, layout_rel, edit)
        check_mode(edit, tag.attr(prop) is not None, f"a {prop} prop on <{name}>")
        compare = {"title": lambda a, b: " ".join(a.split()) == " ".join(b.split()),
                   "lang": lambda a, b: a.strip().lower() == b.lower()}.get(
                       edit.kind, lambda a, b: a.strip() == b.strip())
        return doc.set_attr(tag, prop, edit.text, compare=compare)

    def jsonld_health(self, text: str) -> tuple[int, int]:
        try:
            _, _, tstart = split(text)
            doc = Markup(text, start=tstart, astro=True)
            found = _ld_scripts_lenient(doc)
        except Refused:
            return (-1, -1)
        return len(found), sum(1 for ok in found if ok)


def _ld_scripts_lenient(doc: Markup) -> list[bool]:
    """Like `_ld_scripts`, but a block that does not parse counts as not-ok."""
    out = []
    for tag in doc.tags("script"):
        if not _is_ldjson(tag):
            continue
        html = tag.attr("set:html")
        if html is not None:
            raw = (html.value or "").strip()
            if html.kind == "expr":
                value = parse_js_string(raw)
                if value is None:
                    out.append(True)       # computed: counted, not evaluated
                    continue
                raw = value
            out.append(_parses(raw))
            continue
        if tag.self_closing:
            continue
        start, end = _script_body(doc, tag)
        out.append(_parses(doc.text[start:end]))
    return out


def _parses(raw: str) -> bool:
    try:
        json.loads(raw)
        return True
    except (json.JSONDecodeError, RecursionError):
        return False

