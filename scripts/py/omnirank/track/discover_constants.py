"""Cue words and the fixed template text for `omnirank track discover`.

Prompt text is built ONLY from the owner's own Search Console query text plus the fixed
strings in ``TEMPLATES`` below. Those strings are the only wording OmniRank itself adds to
a prompt; they are listed here so they can be audited.

The cue lists are [heuristic], hand-made on 2026-11-29 from common English and Bengali
usage. They were NOT checked against a corpus or a dictionary, and they will misclassify
some queries (a query that matches no cue is skipped and counted, never guessed).
All entries are stored in the same normal form as the query text (NFKC, casefold).
"""
from __future__ import annotations

import unicodedata

CHECKED_ON = "2026-11-29"
CUES_NOTE = ("[heuristic] hand-made English and Bengali cue lists (2026-11-29); not checked "
             "against a corpus; a query that matches no cue is skipped, never guessed")


def _n(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _set(*words: str) -> frozenset[str]:
    return frozenset(_n(w) for w in words)


# --- TEMPLATE TEXT -------------------------------------------------------------------------
# The ONLY wording OmniRank adds. {query} is the owner's own query, NFC-normalized with
# whitespace collapsed. A how-to prompt gets a trailing "?" unless the query already ends
# with a question mark; every other category is the query unchanged.
TEMPLATES = {
    "branded": "{query}",
    "comparison": "{query}",
    "how-to": "{query}?",
    "local": "{query}",
}
TEMPLATE_NOTE = ("TEMPLATE TEXT: the only wording OmniRank adds to a generated prompt is "
                 "the trailing question mark of a how-to prompt; everything else is the "
                 "owner's own query")
QUESTION_MARKS = ("?", "？")

# --- question cues -----------------------------------------------------------------------------
# English: the FIRST word of the query. Bengali: ANY word (Bengali is verb-final and the
# interrogative can sit anywhere in the sentence).
QUESTION_WORDS_EN = _set(
    "who", "whom", "whose", "what", "which", "when", "where", "why", "how", "is", "are",
    "am", "was", "were", "can", "could", "do", "does", "did", "should", "would", "will",
    "shall", "has", "have", "may", "might")
QUESTION_WORDS_BN = _set(
    "কেন", "কীভাবে", "কিভাবে", "কি", "কী", "কোথায়", "কোথায়", "কখন", "কে", "কাকে", "কার",
    "কোন", "কোনটি", "কোনটা", "কত", "কতটা", "কতগুলো", "কেমন", "কিসের", "কিসে")

# --- comparison cues ---------------------------------------------------------------------------
COMPARISON_TOKENS = _set("vs", "versus", "alternative", "alternatives", "comparison",
                         "compare", "compared", "বনাম", "বিকল্প", "তুলনা")
COMPARISON_PHRASES = (tuple(_n(w) for w in ("better", "than")),)

# --- local cues --------------------------------------------------------------------------------
# Owner-supplied terms (`--local-term`, e.g. a city name) are added to these at run time.
LOCAL_PHRASES = tuple(tuple(_n(w) for w in phrase) for phrase in (
    ("near", "me"), ("nearby",), ("closest",), ("open", "now"),
    ("কাছাকাছি",), ("আশেপাশে",), ("নিকটবর্তী",), ("আমার", "কাছে")))

# --- filters for hostile or private query text ------------------------------------------------
# Search Console queries are typed by STRANGERS, and the prompts are sent to third-party LLM
# APIs. These filters are a best-effort [heuristic] (2026-11-29), NOT a guarantee: the owner
# must review the generated file before running `track ai`.
INJECTION_PATTERNS = (          # matched on the NFKC-casefolded query
    r"ignore\s+(?:all\s+|any\s+)?(?:previous|prior|above)\s+instructions",
    r"\bsystem\s*:", r"\bassistant\s*:", r"\byou\s+are\s+now\b", r"disregard",
    r"jailbreak", r"prompt\s+injection", r"<\|", r"`", r"\{\{", r"\}\}")
PII_PATTERNS = (
    r"@", r"://",
    r"\bat\b.{0,40}\bdot\s+[a-z]{2,6}\b",           # "bob at example dot com"
    r"\b[a-z]{2}\d{2}[a-z0-9]{10,30}\b",               # IBAN-like
)
DIGIT_RUN_PATTERN = r"\d(?:[\s().+\-]*\d)*"            # digits with separators between
MAX_DIGITS_IN_RUN = 6            # 7+ digits in one run (phone, card, account number)
SECRET_TOKEN_MIN = 24            # a long base64/hex-like token with a digit or mixed case
FILTER_NOTE = ("[heuristic] best-effort filters for instruction-like text and personal data "
               "(2026-11-29); queries come from strangers, so REVIEW the generated file "
               "before running `track ai`; prompts are sent to third-party LLM APIs")
MIN_LOCAL_TERM_CHARS = 3

# --- limits ------------------------------------------------------------------------------------
DEFAULT_PER_CATEGORY = 10
DEFAULT_MAX_PROMPTS = 40
DEFAULT_MIN_IMPRESSIONS = 10
MAX_QUERY_CHARS = 200            # longer queries are skipped (a prompt is a short question)
MAX_DIGIT_RUN = 6                # a query with 7+ digits in a row may hold a phone/account no.
MAX_LOCAL_TERMS = 20
GSC_QUERY_ROWS = 5000            # rows read with --property (top queries by clicks)
CATEGORY_ORDER = ("branded", "comparison", "how-to", "local")
