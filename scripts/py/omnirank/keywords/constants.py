"""Heuristic word lists and thresholds for the keyword engine.

All lists are HEURISTIC and small on purpose. They were written by the maintainers, are not
derived from any search-engine data, and were last reviewed on ``LISTS_REVIEWED_ON``. Intent
labels and clusters are therefore tagged ``[experimental]`` in every output. Extend a list by
editing this file; nothing else in the engine depends on its contents.
"""
from __future__ import annotations


def _words(block: str) -> frozenset[str]:
    return frozenset(block.split())


LISTS_REVIEWED_ON = "2026-11-29"
EVIDENCE = "[experimental]"
EVIDENCE_ARITHMETIC = "arithmetic on Search Console averages"
EVIDENCE_TAGS = {"striking": EVIDENCE_ARITHMETIC, "decay": "[correlational]",
                 "cannibal": "[correlational]", "cluster": EVIDENCE, "questions": EVIDENCE,
                 "intent": EVIDENCE}

# Striking distance: average position 8..20 inclusive (the second page of results and the
# bottom of the first). A convention, not a Google rule.
STRIKING_MIN_POSITION = 8.0
STRIKING_MAX_POSITION = 20.0
DEFAULT_MIN_IMPRESSIONS = 10

# Clustering: two queries are linked when the Jaccard similarity of their content-token sets is
# at least 1/2. Links are transitive (union-find), so a long chain can merge queries that are
# not directly similar; the report says so.
CLUSTER_JACCARD_NUM, CLUSTER_JACCARD_DEN = 1, 2
CLUSTER_MAX_QUERIES = 5000          # the highest-impression queries are clustered
CLUSTER_HARD_MAX_QUERIES = 50_000   # ceiling for --max-queries
CLUSTER_MAX_PAIRS = 3_000_000       # candidate comparisons before clustering stops early
CLUSTER_MAX_TOKEN_FANOUT = 300      # a token shared by more queries than this makes no candidates
CLUSTER_MEMBER_LIMIT = 25

NOTICE_NO_VOLUME = ("No search volume or keyword difficulty is shown unless you supply it "
                    "with --volumes; a paid keyword index is needed for those numbers.")

STOPWORDS = _words("""
a an the to of for in on at by with from and or but not into about as
i me my we our you your it its this that these those
is are was were be been am do does did can could should would will may might
how what why when where which who whom whose
কেন কীভাবে কিভাবে কি কী কোথায় কখন কে কোন কত এবং ও এর এই সেই
""")

# Question mining. English interrogatives count only as the FIRST word of the query (so
# "whatsapp web" and "however long" are not questions). Bengali interrogatives count anywhere
# in the query, because Bengali is subject-object-verb ("দৌড়ানো জরুরি কেন"). "কি" is also a
# yes/no particle; it is included deliberately and the result stays heuristic.
QUESTION_START_EN = _words("""
who whom whose what why how when where which is are was were can could do does did should
would will may might
""")
QUESTION_ANY_BN = _words("কেন কীভাবে কিভাবে কি কী কোথায় কখন কে কোন কত")

# Intent labels, checked in this order; first match wins. Single-token matches only.
INTENT_NAVIGATIONAL = frozenset({"login", "signin", "official", "website", "homepage",
                                 "portal", "লগইন", "ওয়েবসাইট"})
INTENT_TRANSACTIONAL = frozenset({"buy", "price", "prices", "pricing", "cheap", "coupon",
                                  "discount", "order", "purchase", "deal", "deals", "shop",
                                  "sale", "দাম", "কিনুন", "কিনব", "অর্ডার"})
INTENT_COMMERCIAL = frozenset({"best", "top", "review", "reviews", "vs", "versus", "compare",
                               "comparison", "alternative", "alternatives", "রিভিউ",
                               "সেরা"})
INTENT_INFORMATIONAL = frozenset({"guide", "tutorial", "tips", "examples", "example",
                                  "meaning", "definition", "learn", "নিয়ম", "টিপস"})
