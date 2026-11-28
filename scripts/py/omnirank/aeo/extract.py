"""Page model for the AEO rules: visible text, sections, intent, entity, source spans.

Everything here reads the page the way a visitor would: text inside hidden,
aria-hidden, sr-only, script, style, template and noscript elements is never part of
the page's text (it reuses `schema.extract._visible`, the one definition of
"visible" in this package). Parsing uses `html.parser` because, unlike lxml, it
records `sourceline`/`sourcepos`, which is what lets a finding say `file:line` and a
diff replace exactly the bytes of one element.
"""
from __future__ import annotations

import html as htmllib
import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date

from bs4 import BeautifulSoup, NavigableString, Tag
from bs4.element import PreformattedString

from ..html import find_ldjson_scripts
from ..schema.extract import _visible as _tag_visible

HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")
BLOCKS = (*HEADINGS, "p", "ul", "ol", "table", "dl", "blockquote", "pre")
NOT_CONTENT = ("nav", "footer", "aside", "form")
INSIDE_ITEM = ("li", "td", "th", "dd", "dt", "blockquote", "figure", "figcaption")

_TERMINATORS = "।.!?？"
_ABBREV = re.compile(
    r"(?:\b(?:e\.g|i\.e|vs|etc|dr|mr|mrs|ms|prof|inc|no|fig|approx|ltd|co|st|jr|sr|eq|cf|ca|est|"
    r"dept)\.|\b[A-Z]\.)$", re.IGNORECASE)
_BN_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], 1)}
_MONTHS.update({k[:3]: v for k, v in list(_MONTHS.items())})
_MONTHS["sept"] = 9
_MONTH_RE = "|".join(sorted(_MONTHS, key=len, reverse=True))     # real month names only
_DATE_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DATE_MDY = re.compile(rf"\b({_MONTH_RE})\.? (\d{{1,2}}),? (\d{{4}})\b", re.IGNORECASE)
_DATE_DMY = re.compile(rf"\b(\d{{1,2}}) ({_MONTH_RE})\.?,? (\d{{4}})\b", re.IGNORECASE)


# --- text ---------------------------------------------------------------------------


def clean(text: str) -> str:
    return " ".join(text.split())


def visible_text(tag: Tag) -> str:
    """The text a visitor sees inside `tag`, hidden descendants excluded."""
    parts: list[str] = []

    def walk(node: Tag) -> None:
        for child in node.children:
            if isinstance(child, PreformattedString):
                continue                                 # comments, doctype, CDATA
            if isinstance(child, NavigableString):
                parts.append(str(child))
            elif isinstance(child, Tag) and _tag_visible(child):
                if child.name == "br":
                    parts.append(" ")
                walk(child)

    if _tag_visible(tag):
        walk(tag)
    return clean("".join(parts))


def is_plain(tag: Tag) -> bool:
    """True when `tag` holds only text: a rewrite cannot drop a link or emphasis."""
    return all(isinstance(c, NavigableString) and not isinstance(c, PreformattedString)
               for c in tag.children)


def sentences(text: str) -> list[str]:
    """Split on . ! ? and the Bengali danda, not after abbreviations or inside numbers."""
    out: list[str] = []
    start = 0
    for i, ch in enumerate(text):
        if ch not in _TERMINATORS:
            continue
        end = i + 1
        while end < len(text) and text[end] in "\"')]”’":
            end += 1
        if end < len(text) and not text[end].isspace():
            continue                                     # 3.5, example.com, ?utm
        following = text[end:].lstrip()
        if following and (following[0].isdigit() or following[0].islower()):
            continue                         # "approx. 40", "it. then": not a boundary
        if ch == "." and _ABBREV.search(text[start:i + 1]):
            continue
        out.append(text[start:end].strip())
        start = end
    if text[start:].strip():
        out.append(text[start:].strip())
    return out


def tokens(text: str) -> list[str]:
    """Whitespace tokens with edge punctuation stripped, case-folded. Bengali is
    compared as-is: no normalisation beyond case-folding (a no-op for Bengali)."""
    out = []
    for piece in text.split():
        start, end = 0, len(piece)
        while start < end and unicodedata.category(piece[start])[0] in "PS":
            start += 1
        while end > start and unicodedata.category(piece[end - 1])[0] in "PS":
            end -= 1
        if start < end:
            out.append(piece[start:end].casefold())
    return out


def to_ascii_digits(text: str) -> str:
    return text.translate(_BN_DIGITS)


def parse_date(text: str, *, at_start: bool = False) -> date | None:
    """The first real calendar date in `text` (or, with `at_start`, one that begins it).
    ISO, "March 3, 2024" and "3 March 2024" are understood; an unknown month name or an
    impossible day is simply not a date."""
    text = to_ascii_digits(text)
    for pattern, order in ((_DATE_ISO, (1, 2, 3)), (_DATE_MDY, (3, 1, 2)),
                           (_DATE_DMY, (3, 2, 1))):
        found = pattern.match(text) if at_start else pattern.search(text)
        if not found:
            continue
        year, month, day = (found.group(i) for i in order)
        try:
            month_no = int(month) if month.isdigit() else _MONTHS[month.lower()]
            return date(int(year), month_no, int(day))
        except (KeyError, ValueError):
            continue
    return None


# --- source spans -------------------------------------------------------------------


@dataclass(frozen=True)
class Span:
    start: int           # offset of "<"
    open_end: int        # offset just after the opening tag's ">"
    close_start: int     # offset of "</"
    end: int             # offset just after the closing tag's ">"


class Source:
    """Source text with line lookup and element spans. A span is returned only when the
    parsed element and the bytes it points at agree; otherwise None, and the caller
    reports the finding without a diff rather than editing the wrong bytes."""

    def __init__(self, text: str) -> None:
        self.text = text
        self._starts = [0] + [m.end() for m in re.finditer("\n", text)]

    def offset(self, tag: Tag) -> int | None:
        if tag.sourceline is None or tag.sourcepos is None:
            return None
        if not 1 <= tag.sourceline <= len(self._starts):
            return None
        return self._starts[tag.sourceline - 1] + tag.sourcepos

    def line_at(self, offset: int) -> int:
        lo, hi = 0, len(self._starts)
        while lo + 1 < hi:
            mid = (lo + hi) // 2
            if self._starts[mid] <= offset:
                lo = mid
            else:
                hi = mid
        return lo + 1

    def span(self, tag: Tag) -> Span | None:
        start = self.offset(tag)
        if start is None:
            return None
        name = re.escape(tag.name)
        attrs = r"""(?:[^>"']|"[^"]*"|'[^']*')*"""
        opening = re.compile(rf"<{name}(?=[\s/>]){attrs}>", re.IGNORECASE).match(self.text, start)
        if opening is None or opening.group(0).endswith("/>"):
            return None
        tags = re.compile(rf"<(/?){name}(?=[\s/>]){attrs}>", re.IGNORECASE)
        depth = 1
        for found in tags.finditer(self.text, opening.end()):
            depth += -1 if found.group(1) else 1
            if depth == 0:
                span = Span(start, opening.end(), found.start(), found.end())
                return span if self._consistent(tag, span) else None
        return None

    def _consistent(self, tag: Tag, span: Span) -> bool:
        """The bytes between the tags, with markup stripped, must read as the parsed text.
        A mismatch (an unclosed <p>, a script or comment inside) means the span cannot be
        trusted, so it is refused rather than guessed."""
        inner = re.sub(r"<[^>]*>", "", self.text[span.open_end:span.close_start])
        return clean(htmllib.unescape(inner)) == clean(tag.get_text())

    def indent_at(self, offset: int) -> str:
        line_start = self._starts[self.line_at(offset) - 1]
        prefix = self.text[line_start:offset]
        return prefix if not prefix.strip() else prefix[:len(prefix) - len(prefix.lstrip())]


# --- the page -----------------------------------------------------------------------


@dataclass
class Section:
    heading: Tag
    blocks: list[Tag] = field(default_factory=list)

    @property
    def level(self) -> int:
        return int(self.heading.name[1])

    def lead_paragraphs(self) -> list[Tag]:
        """The paragraphs directly under the heading, up to the first non-paragraph."""
        out = []
        for block in self.blocks:
            if block.name != "p":
                break
            out.append(block)
        return out


@dataclass
class Page:
    soup: BeautifulSoup
    source: Source
    lang: str | None
    title: str
    sections: list[Section]
    h1: Tag | None
    jsonld: list[dict]
    noindex: bool
    intent: str
    entity: str | None
    questions: list[str]
    scope: Tag


def _in_scope(tag: Tag, scope: Tag) -> bool:
    for parent in tag.parents:
        if parent is scope:
            return True
        if isinstance(parent, Tag) and parent.name in NOT_CONTENT:
            return False
    return True


def content_blocks(scope: Tag) -> list[Tag]:
    out = []
    for tag in scope.find_all(BLOCKS):
        if not _tag_visible(tag) or not _in_scope(tag, scope):
            continue
        if tag.name == "p" and tag.find_parent(INSIDE_ITEM):
            continue
        if tag.name in ("ul", "ol") and tag.find_parent(("li", "nav")):
            continue
        out.append(tag)
    return out


def build_sections(blocks: list[Tag]) -> list[Section]:
    sections: list[Section] = []
    for block in blocks:
        if block.name in HEADINGS:
            if visible_text(block):
                sections.append(Section(block))
        elif sections:
            sections[-1].blocks.append(block)
    return sections


_QUESTION_START = re.compile(
    r"^(what|why|how|when|where|who|whom|whose|which|can|could|does|do|did|is|are|was|"
    r"were|should|will|would|কী|কি|কেন|কীভাবে|কিভাবে|কোথায়|কখন|কে|কত|কোন)\b", re.IGNORECASE)


def is_question(text: str) -> bool:
    text = clean(text)
    if text.endswith(("?", "？")):
        return True
    return len(text.split()) >= 3 and bool(_QUESTION_START.match(text))


_INTENTS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("compare", re.compile(r"\bvs\.?\b|\bversus\b|\bcompar(e|ison)\b|difference between|"
                           r"বনাম|পার্থক্য", re.IGNORECASE)),
    ("how-to", re.compile(r"^how (to|do|can)\b|\bstep[- ]by[- ]step\b|^guide to\b|"
                          r"কীভাবে|কিভাবে", re.IGNORECASE)),
    ("define", re.compile(r"^(what (is|are)|define)\b|\bdefinition of\b|\bmeaning of\b|"
                          r"\s(কী|কি|কাকে বলে)\s*[?？]?$", re.IGNORECASE)),
    ("list", re.compile(r"^(\d+|top \d+)\b|\btop \d+\b|\bbest\b|\blist of\b|তালিকা",
                        re.IGNORECASE)),
    ("local", re.compile(r"\bnear me\b|\bnearby\b|কাছাকাছি|আশেপাশে", re.IGNORECASE)),
    ("transactional", re.compile(r"\b(buy|price|pricing|order|discount|coupon|subscribe|"
                                 r"sign up|free trial)\b|কিনুন|দাম", re.IGNORECASE)),
)
_DEFINE_EN = re.compile(r"^(?:what (?:is|are)|define)\s+(?:an?\s+|the\s+)?(.+?)\s*[?？]?$",
                        re.IGNORECASE)
_DEFINE_BN = re.compile(r"^(.+?)\s+(?:কী|কি|কাকে বলে)\s*[?？]?$")


def detect_intent(h1: str, title: str) -> str:
    """One of define/compare/how-to/list/local/transactional, or "unknown" when
    nothing on the page says. Never defaults to a guess."""
    for text in (h1, title):
        for name, pattern in _INTENTS:
            if text and pattern.search(clean(text)):
                return name
    return "unknown"


def jsonld_types(node: dict) -> list[str]:
    kinds = node.get("@type")
    kinds = [kinds] if isinstance(kinds, str) else (kinds if isinstance(kinds, list) else [])
    return [k for k in kinds if isinstance(k, str)]


def detect_entity(h1: str, intent: str, jsonld: list[dict]) -> str | None:
    """The page's subject, only from text a visitor can read: a "What is X?" / "X কী?"
    heading, or a JSON-LD Product/SoftwareApplication/Service name that the H1 itself
    shows verbatim. An Organization or publisher name is never the entity: it is not what
    the page is about, and a name found only in markup is not on the page."""
    if intent == "define":
        for pattern in (_DEFINE_EN, _DEFINE_BN):
            if m := pattern.match(clean(h1)):
                return m.group(1).strip() or None
    for node in jsonld:
        name = node.get("name")
        if set(jsonld_types(node)) & {"Product", "SoftwareApplication", "Service"} \
                and isinstance(name, str) and clean(name) and clean(name).casefold() in h1.casefold():
            return clean(name)
    return None


def load_jsonld(soup: BeautifulSoup) -> list[dict]:
    nodes: list[dict] = []

    def add(node: object) -> None:
        if isinstance(node, list):
            for item in node:
                add(item)
        elif isinstance(node, dict):
            nodes.append(node)
            add(node.get("@graph"))

    for script in find_ldjson_scripts(soup):
        try:
            add(json.loads(script.string or script.get_text() or ""))
        except (json.JSONDecodeError, RecursionError):
            continue
    return nodes


def parse_page(text: str) -> Page:
    soup = BeautifulSoup(text, "html.parser")
    html_tag = soup.find("html")
    lang = clean(html_tag.get("lang", "")) if isinstance(html_tag, Tag) else ""
    title_tag = soup.find("title")
    robots = soup.find("meta", attrs={"name": lambda v: v and v.strip().lower() == "robots"})
    scope = soup.find("main") or soup.find("article") or soup.find("body") or soup
    sections = build_sections(content_blocks(scope))
    h1_section = next((s for s in sections if s.level == 1), None)
    h1 = h1_section.heading if h1_section else None
    h1_text = visible_text(h1) if h1 else ""
    title = clean(title_tag.get_text()) if title_tag else ""
    jsonld = load_jsonld(soup)
    intent = detect_intent(h1_text, title)
    return Page(
        soup=soup, source=Source(text), lang=lang or None, title=title, sections=sections,
        h1=h1, jsonld=jsonld,
        noindex=bool(robots and "noindex" in (robots.get("content") or "").lower()),
        intent=intent, entity=detect_entity(h1_text, intent, jsonld),
        questions=[visible_text(s.heading) for s in sections
                   if s.level <= 3 and is_question(visible_text(s.heading))],
        scope=scope)
