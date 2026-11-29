"""Dated facts, caps and word lists for `omnirank brief`.

Provider facts were checked on PROVIDER_FACTS_CHECKED_ON. Anything that could not be read
on an official page is marked UNVERIFIED here AND in the command's output.
The stopword and interrogative lists are hand-curated heuristics (not a linguistic
standard); they only decide which n-grams count as terms.
"""
from __future__ import annotations

import unicodedata

PROVIDER_FACTS_CHECKED_ON = "2026-11-29"

# --- providers ------------------------------------------------------------------------------
SERPER_HOST = "google.serper.dev"
SERPER_URL = f"https://{SERPER_HOST}/search"
# Endpoint seen in third-party code samples; the X-API-KEY header name could not be read on
# an official Serper page on the check date (the site's docs are a JS app). UNVERIFIED.
SERPER_AUTH_NOTE = ("POST https://google.serper.dev/search with the key in the X-API-KEY "
                    "header (UNVERIFIED: official docs not readable on "
                    f"{PROVIDER_FACTS_CHECKED_ON})")
# serper.dev shows "Get 2,500 free queries"; the per-query price below is from third-party
# pricing summaries (smallest pack ~$1.00 per 1,000 queries; 11-100 results said to cost 2
# credits). Not read on an official pricing page: UNVERIFIED.
SERPER_USD_PER_CREDIT = 0.001
SERPER_PRICE_SOURCE = ("third-party summaries of serper.dev pack pricing (~$1.00 per 1,000 "
                       "queries for the smallest pack; 2 credits when more than 10 results "
                       "are requested); official pricing page not readable; UNVERIFIED")

DATAFORSEO_HOST = "api.dataforseo.com"
DATAFORSEO_URL = f"https://{DATAFORSEO_HOST}/v3/serp/google/organic/live/advanced"
# Read on docs.dataforseo.com on the check date: endpoint, JSON array body with one task
# (keyword, location_code, language_code, depth), HTTP Basic auth (login:password, not in
# the URL), task status 20000 = Ok. The people_also_ask element shape is UNVERIFIED.
DATAFORSEO_OK = 20000
DATAFORSEO_DEFAULT_LOCATION = 2840          # the docs' example (United States)
# The pricing page showed only "Starting price $0.0006 per SERP" for the Google SERP API;
# the Live-mode price was not shown, so OmniRank does not guess it: --price-per-query is
# required for a DataForSEO call.
DATAFORSEO_PRICE_NOTE = ("DataForSEO's Live-mode price was not readable on "
                         f"{PROVIDER_FACTS_CHECKED_ON}; pass --price-per-query from your "
                         "own DataForSEO pricing page (depth above 10 may cost more)")

DEFAULT_KEY_ENV = {"serper": "SERPER_API_KEY", "dataforseo": "DATAFORSEO_CREDENTIALS"}
DEFAULT_MAX_COST_USD = 0.05
MAX_COST_HARD_LIMIT_USD = 5.0

# --- caps ------------------------------------------------------------------------------------
DEFAULT_TOP = 10
MAX_TOP = 20
MAX_PAGE_BYTES = 2_000_000
PAGE_FETCH_DEADLINE_S = 15.0            # one request, headers to last byte
TOTAL_FETCH_BUDGET_S = 120.0            # every request of one brief
MAX_TERMS = 40
MAX_SUBTOPICS = 15
MAX_LINK_TARGETS = 10
MAX_SITEMAP_URLS = 50_000

# --- thresholds (documented in docs/brief.md) ------------------------------------------------
# A term is recommended when at least MIN_PAGES pages use it AND at least half of the
# analysed pages do (pages * 2 >= analysed).
MIN_PAGES = 2
LONG_SENTENCE_WORDS = 4                 # the verbatim guard checks sentences this long

EVIDENCE = "[experimental]"

_EN_STOPWORDS = """
a an the and or but if then than so of to in on at by for with from into about as is are was
were be been being it its this that these those i you he she we they me my your our their his
her them us do does did doing have has had not no yes can could should would will shall may
might must what which who whom whose when where why how all any each few more most other some
such only own same too very just also there here up down out over under again once vs versus
via per before after while during between through until s t don now am get got
""".split()  # noqa: SIM905 - a readable word list

# Common Bengali function words (conjunctions, postpositions, pronouns, copulas).
_BN_STOPWORDS = """
এবং ও আর কিন্তু বা অথবা যে যা যার এই সেই ওই এটা এটি সেটা সেটি তা তার তাদের আমি আমরা আমার
আমাদের তুমি তোমার আপনি আপনার সে তিনি তারা এ কি না নয় নেই হয় হয়ে হবে হল হলো ছিল আছে করে করা
করতে দিয়ে থেকে জন্য সাথে সঙ্গে মধ্যে উপর পর আগে খুব অনেক কোন কোনো একটি একটা এক সব সকল
""".split()  # noqa: SIM905

STOPWORDS = frozenset(unicodedata.normalize("NFC", w).casefold()
                      for w in _EN_STOPWORDS + _BN_STOPWORDS)

INTERROGATIVES = frozenset(unicodedata.normalize("NFC", w).casefold() for w in """
who what why how when where which is can does do should are will
কেন কীভাবে কিভাবে কি কী কোথায় কখন কে কোন কোনটি কত
""".split())  # noqa: SIM905
