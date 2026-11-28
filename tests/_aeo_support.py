"""Shared helpers for the AEO tests: the no-new-facts checker and diff round-trip."""
from __future__ import annotations

import html as htmllib
import re

from omnirank.aeo.extract import parse_page, tokens, visible_text
from omnirank.apply import patch

# Function words that may appear in proposed text even when the source page lacks them.
# Content words (everything else) must already appear on the source page. Bengali
# tokens are compared as-is; the Bengali list is only function words (postpositions,
# copulas, pronouns). Keep this list short: every entry weakens the guarantee.
STOPWORDS = frozenset(["a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "from", "has", "have", "if", "in", "into", "is", "it", "its", "of", "on", "or", "that", "the", "this", "to", "was", "were", "will", "with", "এবং", "ও", "বা", "কিন্তু", "যে", "এই", "সেই", "এটি", "এটা", "হলো", "হল", "হয়", "হচ্ছে", "একটি", "এক", "থেকে", "জন্য", "সাথে"])

_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_TAG = re.compile(r"<[^>]+>")


def page_tokens(html: str) -> set[str]:
    """Every token of the page's visible text (headings, paragraphs, lists, tables)."""
    page = parse_page(html)
    texts = [visible_text(t) for t in page.scope.find_all(True) if t.name != "html"]
    return {tok for text in texts for tok in tokens(text)}


def added_text(diff: str) -> str:
    """Visible text on the added lines of a unified diff: comments and tags removed."""
    added = [ln[1:] for ln in diff.splitlines()
             if ln.startswith("+") and not ln.startswith("+++")]
    body = _COMMENT.sub(" ", "\n".join(added))
    return htmllib.unescape(_TAG.sub(" ", body))


def invented_words(source_html: str, proposed_text: str) -> list[str]:
    known = page_tokens(source_html)
    return sorted({t for t in tokens(proposed_text) if t not in known and t not in STOPWORDS})


def apply_diff(source: str, diff: str, path: str = "index.html") -> str:
    parsed = patch.parse(diff)
    assert parsed.path == path
    return patch.apply(source, parsed)
