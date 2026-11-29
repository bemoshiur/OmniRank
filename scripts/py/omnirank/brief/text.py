"""Local, stdlib-only text processing for content briefs.

* ``parse_html``: the visible text of a page as SEGMENTS (one per sentence or block line),
  plus its h2/h3 headings. Removed before reading: ``<head>``, scripts, styles, templates,
  SVG, iframes, forms and the page chrome (``<nav>``, ``<footer>``, ``<aside>``). Block
  elements end a line; inline elements do not. Lines are split into sentences at
  ``. ! ? ;`` followed by a space or line end, and at the Bengali danda ``।``/``॥``.
* ``tokens``: NFC-normalised, case-folded runs of letters, digits and combining marks
  (Unicode categories L*, N*, M*, plus ZWJ/ZWNJ), so Bengali vowel signs stay inside words.
* ``term_counts``: unigrams, bigrams and trigrams inside one segment. A term must start and
  end with a CONTENT token (not a stopword, not a number, at least two characters); a
  trigram's middle token may be anything (``smooth and sweet``).

Every input is capped (``MAX_HTML_CHARS`` characters parsed, ``MAX_TOKENS_PER_PAGE`` tokens
kept); control and bidi-override characters never survive into a segment.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field

from bs4 import BeautifulSoup

from .constants import INTERROGATIVES, LONG_SENTENCE_WORDS, STOPWORDS

MAX_HTML_CHARS = 2_000_000
MAX_TOKENS_PER_PAGE = 100_000
MAX_SEGMENT_CHARS = 2_000

_DROP = ("head", "script", "style", "noscript", "template", "svg", "iframe", "object",
         "form", "button", "select", "nav", "footer", "aside")
_BLOCK = ("p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "ul", "ol", "section",
          "article", "main", "header", "table", "tr", "td", "th", "br", "blockquote", "pre",
          "dd", "dt", "dl", "figcaption", "figure", "hr", "body", "summary", "details",
          "caption")
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f"
                   r"\u200e\u200f\u202a-\u202e\u2066-\u2069]")
_SENTENCE_END = re.compile(r"[.!?;]+(?=\s|$)|[।॥]+")
_SPACE = re.compile(r"\s+")
_JOINERS = frozenset("\u200c\u200d")


@dataclass
class Doc:
    segments: list[str] = field(default_factory=list)
    subheadings: list[str] = field(default_factory=list)
    word_count: int = 0
    truncated: bool = False
    title: str = ""


def clean(text: str) -> str:
    return _SPACE.sub(" ", _CTRL.sub(" ", text)).strip()


def _nfc_fold(text: str) -> str:
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).casefold())


def _token_char(ch: str) -> bool:
    return ch in _JOINERS or unicodedata.category(ch)[0] in "LNM"


def tokens(text: str, *, keep_joiners: bool = False) -> list[str]:
    """Counting tokens. ZWJ/ZWNJ are dropped from the counting form (so Bengali spellings
    with and without a joiner count as one word) and kept with ``keep_joiners=True`` for
    display."""
    if not keep_joiners:
        return [t for t in (tok.replace("\u200c", "").replace("\u200d", "")
                            for tok in tokens(text, keep_joiners=True)) if t]
    out: list[str] = []
    cur: list[str] = []
    for ch in _nfc_fold(text):
        if _token_char(ch):
            cur.append(ch)
        elif cur:
            out.append("".join(cur))
            cur = []
    if cur:
        out.append("".join(cur))
    return out


def is_stopword(token: str) -> bool:
    return token in STOPWORDS


def _numeric(token: str) -> bool:
    return all(unicodedata.category(ch)[0] == "N" for ch in token)


def is_content(token: str) -> bool:
    return len(token) >= 2 and token not in STOPWORDS and not _numeric(token)


def term_counts(segments: Iterable[str], display: dict[str, str] | None = None) -> Counter:
    """Counts keyed by the counting form; ``display`` (if given) receives the first
    spelling seen for each key (joiners kept)."""
    counts: Counter = Counter()
    for seg in segments:
        shown = [t for t in tokens(seg, keep_joiners=True)
                 if t.replace("\u200c", "").replace("\u200d", "")]
        toks = [t.replace("\u200c", "").replace("\u200d", "") for t in shown]
        ok = [is_content(t) for t in toks]
        for i in range(len(toks)):
            if not ok[i]:
                continue
            spans = [1]
            if i + 1 < len(toks) and ok[i + 1]:
                spans.append(2)
            if i + 2 < len(toks) and ok[i + 2]:
                spans.append(3)
            for n in spans:
                key = " ".join(toks[i:i + n])
                counts[key] += 1
                if display is not None and key not in display:
                    display[key] = " ".join(shown[i:i + n])
    return counts


def sequence(text: str) -> str:
    """The whole-text token sequence used to recognise competitor text."""
    return " ".join(tokens(text))


def is_question(text: str) -> bool:
    text = clean(text)
    if text.endswith(("?", "？")):
        return True
    toks = tokens(text)
    return bool(toks) and toks[0] in INTERROGATIVES


def normalize_for_compare(text: str) -> str:
    return " ".join(tokens(text))


def long_sentences(segments: Iterable[str]) -> set[str]:
    """Token-joined form of every segment of at least LONG_SENTENCE_WORDS words: the
    sentences a brief must never reproduce."""
    out = set()
    for seg in segments:
        toks = tokens(seg)
        if len(toks) >= LONG_SENTENCE_WORDS:
            out.add(" ".join(toks))
    return out


def parse_html(html: str) -> Doc:
    doc = Doc()
    if len(html) > MAX_HTML_CHARS:
        html = html[:MAX_HTML_CHARS]
        doc.truncated = True
    soup = BeautifulSoup(html, "html.parser")
    if soup.title is not None:
        doc.title = clean(soup.title.get_text(" "))[:MAX_SEGMENT_CHARS]
    for tag in soup.find_all(_DROP):
        tag.decompose()
    doc.subheadings = [h for h in (clean(t.get_text(" "))[:MAX_SEGMENT_CHARS]
                                   for t in soup.find_all(("h2", "h3"))) if h]
    for tag in soup.find_all(_BLOCK):
        tag.insert_before("\n")
        tag.insert_after("\n")
    budget = MAX_TOKENS_PER_PAGE
    for line in soup.get_text().split("\n"):
        line = _CTRL.sub(" ", line)
        for part in _SENTENCE_END.split(line):
            seg = clean(part)
            n = len(tokens(seg)) if seg else 0
            if not n:
                continue
            if n > budget:
                doc.truncated = True
                return doc
            budget -= n
            doc.segments.append(seg)
            doc.word_count += n
    return doc
