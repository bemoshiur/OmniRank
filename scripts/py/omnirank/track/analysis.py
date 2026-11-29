"""Mention, sentiment and citation-domain extraction from one model answer.

Model output is untrusted DATA: it is only searched (``str.find`` on normalized text),
never executed, never used in a path, a shell or a format string. Matching rules:

* NFC-normalized and ``casefold()``-ed (case-insensitive, also for ß/ẞ etc.);
* whole words only: the character before and after a match must not be a "word"
  character, defined as Unicode letter, mark or number or ``_`` (Python's ``\\w`` does not
  treat Bengali vowel signs such as U+09BE as word characters, so ``re`` ``\\b`` would
  split Bengali words);
* Bengali names only: one common case ending or particle may follow the name before the
  boundary (অ্যাকমির, অ্যাকমিকে, অ্যাকমিতে...; ``constants.BENGALI_SUFFIXES``, a [heuristic]
  UNVERIFIED list). Anything else that continues the word is not a match (অ্যাকমিওলজি).
  Latin and other names stay strict whole-word matches;
* input is cut at ``MAX_ANALYZE_CHARS`` first, and every search is linear.

The sentiment label is a simple lexicon heuristic (``SENTIMENT_METHOD``): it counts a few
English and Bengali positive/negative words in the sentences that name the brand. It does
not understand negation or sarcasm.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from urllib.parse import urlsplit

from .constants import BENGALI_SUFFIXES

MAX_ANALYZE_CHARS = 500_000
SENTIMENT_METHOD = ("[heuristic] lexicon word count in sentences naming the brand "
                    "(English + Bengali word lists; no negation handling)")

POSITIVE = ("good", "great", "excellent", "best", "reliable", "recommended", "recommend",
            "popular", "trusted", "affordable", "easy", "leading", "top", "fast", "secure",
            "ভালো", "ভাল", "সেরা", "নির্ভরযোগ্য", "জনপ্রিয়", "সহজ", "চমৎকার", "বিশ্বস্ত")
NEGATIVE = ("bad", "poor", "worst", "unreliable", "expensive", "slow", "complaints",
            "complaint", "avoid", "scam", "buggy", "terrible", "insecure", "outdated",
            "খারাপ", "ধীর", "ব্যয়বহুল", "অভিযোগ", "অনির্ভরযোগ্য", "প্রতারণা")

_SENTENCE_END = re.compile(r"[.!?।\n]")
_HOST = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}"
                   r"[a-z0-9])?){1,20}")
_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200e\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069]")
_CTRL_KEEP_NL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u200e\u200f\u2028\u2029"
                           r"\u202a-\u202e\u2066-\u2069]")


def normalize(text: str) -> str:
    return unicodedata.normalize("NFC", text[:MAX_ANALYZE_CHARS]).casefold()


def _is_word(ch: str) -> bool:
    return ch == "_" or unicodedata.category(ch)[0] in "LMN"


_BN_SUFFIXES = tuple(sorted({unicodedata.normalize("NFC", s) for s in BENGALI_SUFFIXES},
                            key=len, reverse=True))


def _is_bengali(ch: str) -> bool:
    return "\u0980" <= ch <= "\u09ff"


def _boundary_after(text: str, end: int, bengali: bool) -> bool:
    """True when ``end`` is a word boundary, or (for a Bengali name) when exactly one known
    case ending / particle follows and THEN a word boundary."""
    if end >= len(text) or not _is_word(text[end]):
        return True
    if not bengali:
        return False
    for suffix in _BN_SUFFIXES:
        if text.startswith(suffix, end):
            after = end + len(suffix)
            if after >= len(text) or not _is_word(text[after]):
                return True
    return False


def _occurrences(norm_text: str, norm_name: str) -> Iterable[int]:
    if not norm_name:
        return
    start = 0
    n = len(norm_name)
    bengali = _is_bengali(norm_name[-1])
    while True:
        i = norm_text.find(norm_name, start)
        if i < 0:
            return
        before_ok = i == 0 or not _is_word(norm_text[i - 1])
        after_ok = _boundary_after(norm_text, i + n, bengali)
        if before_ok and after_ok:
            yield i
        start = i + 1


def _first_in(norm_text: str, names: Sequence[str]) -> int | None:
    best = None
    for name in names:
        n = normalize(name)
        for i in _occurrences(norm_text, n):
            if best is None or i < best:
                best = i
            break
    return best


def find_first(text: str, names: Sequence[str]) -> int | None:
    """Offset (in the normalized text) of the first whole-word mention of any name."""
    return _first_in(normalize(text), names)


def _sentences(norm_text: str) -> list[tuple[int, int]]:
    spans, start = [], 0
    for m in _SENTENCE_END.finditer(norm_text):
        spans.append((start, m.end()))
        start = m.end()
    if start < len(norm_text):
        spans.append((start, len(norm_text)))
    return spans


def _count(segment: str, words: Sequence[str]) -> int:
    return sum(1 for w in words for _ in _occurrences(segment, normalize(w)))


def sentiment(norm_text: str, names: Sequence[str]) -> str:
    norm_names = [normalize(n) for n in names]
    pos = neg = 0
    hit = False
    for a, b in _sentences(norm_text):
        seg = norm_text[a:b]
        if any(next(iter(_occurrences(seg, n)), None) is not None for n in norm_names):
            hit = True
            pos += _count(seg, POSITIVE)
            neg += _count(seg, NEGATIVE)
    if not hit:
        return "not mentioned"
    if pos and neg:
        return "mixed"
    if pos:
        return "positive"
    if neg:
        return "negative"
    return "neutral"


def analyze_text(text: str, brand) -> dict:
    """Mention facts for one answer. ``first_mention_rank`` is the order in which the brand
    is first named among the tracked names (brand + competitors) that appear: 1 = named
    first. It is NOT a search ranking."""
    norm = normalize(text if isinstance(text, str) else "")
    brand_at = _first_in(norm, brand.names)
    comp_at = {c: _first_in(norm, [c]) for c in brand.competitors}
    co = [c for c in brand.competitors if comp_at[c] is not None]
    rank = None
    if brand_at is not None:
        rank = 1 + sum(1 for c in co if comp_at[c] < brand_at)
    return {"mentioned": brand_at is not None, "first_mention_rank": rank,
            "co_mentions": co,
            "sentiment": sentiment(norm, brand.names) if brand_at is not None
            else "not mentioned"}


def domain_of(url: object) -> str | None:
    """Lower-case ASCII (IDNA) host of an http(s) URL without a leading ``www.``; None
    for anything else (other schemes, user info, spaces, malformed)."""
    if not isinstance(url, str) or len(url) > 4096 or _CTRL.search(url) or " " in url:
        return None
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or "@" in parts.netloc:
        return None
    host = (parts.hostname or "").rstrip(".")
    if not host:
        return None
    try:
        host = host.encode("idna").decode("ascii").lower()
    except (UnicodeError, ValueError):
        return None
    host = host.removeprefix("www.")
    return host if _HOST.fullmatch(host) else None


def domain_matches(host: str, domains: Sequence[str]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def printable(text: str, *, keep_newlines: bool = False, limit: int = 2000) -> str:
    """Untrusted text made safe for a terminal: control and bidi-override characters
    become ``?``; cut at ``limit`` characters."""
    pattern = _CTRL_KEEP_NL if keep_newlines else _CTRL
    out = pattern.sub("?", text[:limit])
    return out + ("…" if len(text) > limit else "")
