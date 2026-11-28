"""Abstract edits and the adapter contract.

An `Edit` says WHAT a page should declare ("the title is X", "this JSON-LD
node exists"); an adapter says HOW that is expressed in one framework's source
file and returns the edited text. Adapters never write: the text they return
becomes a unified diff that `omnirank.apply.engine` hash-checks, journals and
writes like any other fix.

Every adapter follows the same three rules:

- **Refuse, never guess.** Anything the adapter cannot prove it understands
  (a computed value, two candidate tags, a shape it does not recognise) is a
  refusal with a reason, and the file is left alone for that edit.
- **Replace, never duplicate.** An existing tag/field is edited in place; a
  value already equal to the requested one is "already in the desired state"
  and produces no change (idempotency).
- **Splice, never reformat.** Only the bytes of the edited value or the
  inserted lines change; line endings, quotes and indentation follow the file.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from ..schema.core import dump_jsonld

EditKind = Literal["title", "description", "canonical", "og", "robots", "lang", "jsonld"]

OG_PROPERTIES = ("og:title", "og:description", "og:url", "og:type", "og:site_name",
                 "og:locale", "og:image")
_URL_OG = ("og:url", "og:image")
_LANG = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8})*$")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _http_url(value: str) -> bool:
    return bool(re.match(r"^https?://[^\s/?#]+[^\s]*$", value))


@dataclass(frozen=True)
class Edit:
    """One abstract page-level edit. Build with the module-level helpers."""

    kind: EditKind
    value: str | Mapping
    name: str | None = None          # the og: property, for kind == "og"
    # "set" inserts or replaces; "insert" refuses when the tag/field already
    # exists; "replace" refuses when it does not (used by mechanical fixes).
    mode: Literal["set", "insert", "replace"] = "set"

    @property
    def id(self) -> str:
        if self.kind == "og":
            return f"edit.{self.name}"
        if self.kind == "jsonld":
            return f"edit.jsonld:{jsonld_type(self.value)}"
        return f"edit.{self.kind}"

    @property
    def text(self) -> str:
        assert isinstance(self.value, str)
        return self.value


def check_mode(edit: Edit, exists: bool, what: str) -> None:
    """Refuse when `edit.mode` forbids acting on an existing/absent `what`."""
    if edit.mode == "insert" and exists:
        raise Refused(f"the file already declares {what}")
    if edit.mode == "replace" and not exists:
        raise Refused(f"the file declares no {what} to replace")


def _text(value: str, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{what} must be a non-empty string")
    if _CONTROL.search(value):
        raise ValueError(f"{what} contains a control character")
    return value


def set_title(text: str) -> Edit:
    return Edit("title", _text(text, "title"))


def set_description(text: str) -> Edit:
    return Edit("description", _text(text, "description"))


def set_canonical(url: str) -> Edit:
    if not _http_url(_text(url, "canonical")):
        raise ValueError(f"canonical must be an absolute http(s) URL, not {url!r}")
    return Edit("canonical", url)


def set_og(prop: str, content: str) -> Edit:
    if prop not in OG_PROPERTIES:
        raise ValueError(f"unsupported Open Graph property {prop!r} "
                         f"(supported: {', '.join(OG_PROPERTIES)})")
    _text(content, prop)
    if prop in _URL_OG and not _http_url(content):
        raise ValueError(f"{prop} must be an absolute http(s) URL, not {content!r}")
    return Edit("og", content, prop)


def set_robots(content: str) -> Edit:
    return Edit("robots", _text(content, "robots"))


def set_lang(code: str) -> Edit:
    if not isinstance(code, str) or not _LANG.match(code):
        raise ValueError(f"lang must be a BCP 47 tag such as 'en' or 'bn-BD', not {code!r}")
    return Edit("lang", code)


def inject_jsonld(node: Mapping) -> Edit:
    """A JSON-LD block to declare: `omnirank.schema.generate(...).jsonld` (a
    schema.org `@graph`) or a single node with a string `@type`.

    It must carry the schema.org `@context`. An empty `@graph` -- the schema
    generator found no sourced value -- is rejected rather than written.
    Matching an existing block is by node (`@type`, plus `@id` when both sides
    have one): a block whose nodes are all re-declared here is replaced, so a
    second run never adds a duplicate.
    """
    if not isinstance(node, Mapping):
        raise TypeError("JSON-LD must be a single object")
    if node.get("@context") not in ("https://schema.org", "http://schema.org",
                                    "https://schema.org/", "http://schema.org/"):
        raise ValueError("JSON-LD must carry the schema.org @context")
    if "@graph" in node:
        graph = node["@graph"]
        if not isinstance(graph, list) or not graph:
            raise ValueError("the JSON-LD @graph is empty: nothing sourced to inject")
        if not all(isinstance(n, Mapping) and isinstance(n.get("@type"), str)
                   and n["@type"] for n in graph):
            raise ValueError("every @graph node needs a single string @type")
    elif not isinstance(node.get("@type"), str) or not node["@type"]:
        raise ValueError("JSON-LD must have a single string @type (or a @graph)")
    return Edit("jsonld", json.loads(json.dumps(node)))   # TypeError on non-JSON


def jsonld_type(node) -> str:
    return "+".join(t for t, _ in node_keys(node)) or "?"


def node_keys(block) -> list[tuple[str, str | None]]:
    """(@type, @id) of every node a JSON-LD block declares at the top level."""
    if isinstance(block, Mapping) and isinstance(block.get("@graph"), list):
        nodes = block["@graph"]
    elif isinstance(block, list):
        nodes = block
    else:
        nodes = [block]
    out = []
    for item in nodes:
        if isinstance(item, Mapping):
            kind = item.get("@type")
            kind = "+".join(map(str, kind)) if isinstance(kind, list) else str(kind)
            ident = item.get("@id")
            out.append((kind, ident if isinstance(ident, str) else None))
    return out


def _same(a: tuple[str, str | None], b: tuple[str, str | None]) -> bool:
    return a[0] == b[0] and (a[1] is None or b[1] is None or a[1] == b[1])


def jsonld_match(existing, wanted: Mapping) -> bool:
    """True when `existing` is the block `wanted` replaces.

    Raises Refused when they share a node but `existing` ALSO declares nodes
    `wanted` does not: replacing it would silently drop those.
    """
    ours, theirs = node_keys(wanted), node_keys(existing)
    if not any(_same(a, b) for a in ours for b in theirs):
        return False
    extra = [b for b in theirs if not any(_same(a, b) for a in ours)]
    if extra:
        raise Refused(f"an existing JSON-LD block declares {jsonld_type(wanted)} "
                      f"together with {', '.join(t for t, _ in extra)}; replacing it "
                      "would drop those, so it is left for you to merge")
    return True


def compact_jsonld(node: Mapping) -> str:
    """One-line JSON with `<`, U+2028 and U+2029 escaped (safe inside <script>)."""
    body = json.dumps(node, ensure_ascii=False, separators=(",", ":"))
    return body.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace(
        "\u2029", "\\u2029")


def pretty_jsonld(node: Mapping) -> str:
    return dump_jsonld(dict(node))


# --- results -------------------------------------------------------------------------


@dataclass
class Rendered:
    """What an adapter did to one file's text.

    `text` carries every accepted edit; `refused` pairs each refused edit with
    its reason. An edit that was already satisfied is in `unchanged`.
    """

    text: str
    applied: list[Edit] = field(default_factory=list)
    unchanged: list[Edit] = field(default_factory=list)
    refused: list[tuple[Edit, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


class Refused(Exception):
    """An edit the adapter will not make; the message is the reason."""


@dataclass(frozen=True)
class Context:
    """Where the file lives, for adapters that must read sibling files
    (Next.js ancestor layouts, an Astro layout component). Read-only."""

    root: Path
    rel: str

    @property
    def path(self) -> Path:
        return self.root / self.rel


class Adapter:
    """Base class. Subclasses implement `edit_one` and `jsonld_health`."""

    name: str = ""
    frameworks: tuple[str, ...] = ()
    suffixes: tuple[str, ...] = ()

    def owns(self, rel: str) -> bool:
        return rel.lower().endswith(self.suffixes)

    def precheck(self, ctx: Context, text: str) -> str | None:
        """A refusal that applies to every edit on this file, or None."""
        return None

    def describe(self, ctx: Context, text: str) -> str | None:
        """Why this file's metadata is not editable at all, or None (used to
        explain a locator `none`, e.g. Next.js generateMetadata)."""
        return self.precheck(ctx, text)

    def edit_one(self, ctx: Context, text: str, edit: Edit) -> str:
        """Return the new text (== `text` when already satisfied) or raise Refused."""
        raise NotImplementedError

    def jsonld_health(self, text: str) -> tuple[int, int]:
        """(JSON-LD blocks this adapter can see, how many of them parse)."""
        raise NotImplementedError

    def render(self, ctx: Context, text: str, edits: Sequence[Edit]) -> Rendered:
        out = Rendered(text=text)
        if not self.owns(ctx.rel):
            reason = (f"the {self.name} adapter does not edit "
                      f"{Path(ctx.rel).suffix or 'extensionless'} files")
            out.refused.extend((edit, reason) for edit in edits)
            return out
        blanket = self.precheck(ctx, text)
        for edit in edits:
            if blanket is not None:
                out.refused.append((edit, blanket))
                continue
            try:
                new = self.edit_one(ctx, out.text, edit)
            except Refused as exc:
                out.refused.append((edit, str(exc)))
                continue
            if new == out.text:
                out.unchanged.append(edit)
            else:
                out.text = new
                out.applied.append(edit)
        return out


def line_indent(text: str, index: int) -> str:
    """The leading whitespace of the line containing `index`."""
    start = text.rfind("\n", 0, index) + 1
    line = text[start:]
    return line[:len(line) - len(line.lstrip(" \t"))]


def line_start(text: str, index: int) -> int:
    return text.rfind("\n", 0, index) + 1


def collapse(value: str) -> str:
    return " ".join(value.split())


# --- JavaScript string literals (Next.js and Astro frontmatter) ----------------------

_JS_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "v": "\v",
               "0": "\0", "\n": "", "\\": "\\", "'": "'", '"': '"', "`": "`"}


def parse_js_string(src: str) -> str | None:
    """The value of one JS string literal ('..', ".." or a `..` template with no
    `${`), or None when `src` is not exactly that."""
    if len(src) < 2 or src[0] not in "'\"`" or src[-1] != src[0]:
        return None
    quote, body = src[0], src[1:-1]
    if quote == "`" and "${" in body:
        return None
    out: list[str] = []
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == quote:
            return None                      # an unescaped quote: not one literal
        if ch in "\r\n" and quote != "`":
            return None                      # a raw line break ends a '..'/".." literal
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        i += 1
        if i >= len(body):
            return None
        esc = body[i]
        if esc == "u":
            if body[i + 1:i + 2] == "{":
                end = body.find("}", i)
                if end == -1:
                    return None
                try:
                    out.append(chr(int(body[i + 2:end], 16)))
                except ValueError:
                    return None
                i = end + 1
                continue
            try:
                out.append(chr(int(body[i + 1:i + 5], 16)))
            except ValueError:
                return None
            i += 5
            continue
        if esc == "x":
            try:
                out.append(chr(int(body[i + 1:i + 3], 16)))
            except ValueError:
                return None
            i += 3
            continue
        if esc == "\r" and body[i + 1:i + 2] == "\n":
            i += 2
            continue
        out.append(_JS_ESCAPES.get(esc, esc))
        i += 1
    return "".join(out)


def js_string(value: str, quote: str = '"') -> str:
    """`value` as a JS string literal in `quote` ('"' or "'"). Non-ASCII stays
    literal; line terminators and the quote are escaped."""
    if quote not in ("'", '"'):
        quote = '"'
    body = (value.replace("\\", "\\\\").replace(quote, "\\" + quote)
            .replace("\n", "\\n").replace("\r", "\\r")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))
    return f"{quote}{body}{quote}"
