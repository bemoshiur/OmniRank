"""Unicode-aware query tokenisation (stdlib only; no stemmer, no external NLP).

A token is a maximal run of letters, combining marks (so Bengali vowel signs and the virama
stay attached to their consonants), digits, and ZWNJ/ZWJ *inside* a word (they carry meaning
in Bengali conjuncts). Everything else separates tokens. Text is NFKC-normalised and
case-folded first. The only "stemming" is stripping one trailing ``s`` from ASCII words of
five or more letters that do not end in ``ss``, ``us`` or ``is`` (shoes -> shoe).
"""
from __future__ import annotations

import unicodedata

from . import constants as C

_JOINERS = "‌‍"
MAX_QUERY_CHARS = 512


def tokens(query: str) -> list[str]:
    s = unicodedata.normalize("NFKC", query[:MAX_QUERY_CHARS]).casefold()
    out: list[str] = []
    cur: list[str] = []
    for ch in s:
        cat = unicodedata.category(ch)
        if cat[0] in "LMN" or (ch in _JOINERS and cur):
            cur.append(ch)
        else:
            if cur:
                out.append("".join(cur).rstrip(_JOINERS))
                cur = []
    if cur:
        out.append("".join(cur).rstrip(_JOINERS))
    return [t for t in out if t]


def _light(token: str) -> str:
    if (len(token) >= 5 and token.isascii() and token.endswith("s")
            and not token.endswith(("ss", "us", "is"))):
        return token[:-1]
    return token


def content_tokens(query: str) -> list[str]:
    """Tokens without stopwords, with the light plural strip applied."""
    return [_light(t) for t in tokens(query) if t not in C.STOPWORDS]
