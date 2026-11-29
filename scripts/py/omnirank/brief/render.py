"""Render a brief as Markdown or JSON. Untrusted strings (the query, SERP questions, URLs)
are cleaned of control characters and newlines and have Markdown/HTML metacharacters
escaped, so a SERP payload cannot inject headings, tables or HTML into the brief."""
from __future__ import annotations

import json
import re
import unicodedata

from ..connect.secrets import redact
from . import constants as C
from .text import clean

LIMITS = (
    ("Scores and counts are heuristics [experimental]: statistics of the words on the pages "
    "analysed, not a ranking factor and not a prediction of where any page will appear."),
    ("Competitor pages are used for counting only; no sentence from them is copied into this "
    "brief. Write the content in your own words."),
    "No search volume or difficulty: those need a paid index (import them separately).",
    ("Pages that robots.txt disallows, that redirect too often, that are not public or not "
    "HTML were skipped (listed under Pages)."),
    ("Terms are word n-grams with a hand-made stopword list (English and Bengali); entities "
    "are not recognised as such."),
)


def _t(value: object, limit: int = 300) -> str:
    text = redact(clean(str(value))[:limit])          # before escaping changes its shape
    for ch, rep in (("\\", "\\\\"), ("|", "\\|"), ("<", "&lt;"), (">", "&gt;"),
                    ("`", "\\`"), ("[", "\\["), ("]", "\\]"), ("*", "\\*"), ("_", "\\_")):
        text = text.replace(ch, rep)
    return text


_AUTOLINK = re.compile(r"(?i)\b(https?|ftp)://")
_WWW = re.compile(r"(?i)\bwww\.")


def _defanged(value: object) -> str:
    """Untrusted prose (SERP questions): escaped, and bare URLs made non-clickable."""
    return _WWW.sub("www[.]", _AUTOLINK.sub(r"\1[:]//", _t(value)))


def markdown(b: dict) -> str:
    n = b["pages_analysed"]
    out = [f"# Content brief: {_t(b['query'])}", ""]
    out.append(f"Generated {b['generated_on']} by {b['generator']} from {_t(b['provider'])} "
               f"SERP data ({len(b['results'])} result(s)); {n} competitor page(s) analysed.")
    out.append("")
    out.append(f"Every number and score below is a heuristic {C.EVIDENCE}: term statistics "
               "from those pages, not a ranking factor and not a prediction of where a page "
               "will appear. Competitor text is used for counting only and is never copied "
               "into this brief.")
    out.append("")

    out += [f"## Recommended terms {C.EVIDENCE}", ""]
    if b["terms"]:
        out.append(f"Words and phrases used by at least {C.MIN_PAGES} pages and by at least "
                   "half of the pages analysed.")
        out.append("")
        own = b["your_page"] is not None
        out.append("| term | pages using it | median uses per page |"
                   + (" your page |" if own else ""))
        out.append("|---|---|---|" + ("---|" if own else ""))
        for t in b["terms"]:
            out.append(f"| {_t(t['term'])} | {t['pages']} of {n} | {t['median']} |"
                       + (f" {t['your_count']} |" if own else ""))
    else:
        out.append("None: at least two analysed pages are needed to see what pages have in "
                   "common.")
    out.append("")

    out += [f"## Subtopics from competitor headings {C.EVIDENCE}", ""]
    if b["subtopics"]:
        for s in b["subtopics"]:
            out.append(f"- {_t(s['topic'])}: an h2/h3 heading with these words appears on "
                       f"{s['pages']} of {n} pages")
    else:
        out.append("No h2/h3 subtopic is shared by enough pages.")
    out.append(f"\n{b['question_headings_on_competitor_pages']} question-style heading(s) "
               "were found on competitor pages (their text is not reproduced).")
    out.append("")

    out += ["## Questions people also ask", ""]
    if b["questions"]:
        out.append(f"From the SERP data ({_t(b['provider'])}); answer them in your own words.")
        out.append("")
        out += [f"- {_defanged(q)}" for q in b["questions"]]
    else:
        out.append("The SERP data had no People-Also-Ask questions.")
    out.append("")

    out += [f"## Length band {C.EVIDENCE}", ""]
    band = b["length"]
    if band:
        out.append(f"Word counts of the analysed pages: {band['min']} to {band['max']}; "
                   f"middle half {band['q1']} to {band['q3']}, median {band['median']}. "
                   "Length is a description of the pages analysed, not a target.")
    else:
        out.append("No page was analysed, so there is no length band.")
    out.append("")

    if b["link_targets"] is not None:
        out += [f"## Internal-link targets {C.EVIDENCE}", ""]
        if b["link_targets"]:
            out.append("Pages from your sitemap whose URL contains the query's words or "
                       "recommended terms:")
            out.append("")
            out += [f"- {_t(lt['url'], 2048)} (matches: {_t(', '.join(lt['matches']))})"
                    for lt in b["link_targets"]]
        else:
            out.append("No sitemap URL matched the query or the recommended terms.")
        out.append("")

    own = b["your_page"]
    if own is not None:
        cov = own["term_coverage"]
        out += [f"## Your page {C.EVIDENCE}", ""]
        where = {"below": "below the middle half of the competitor pages",
                 "above": "above the middle half of the competitor pages",
                 "within": "within the middle half of the competitor pages",
                 "unknown": "no competitor length band to compare with"}[own["length_band"]]
        out.append(f"- Words: {own['word_count']} ({where})")
        pct = f" ({cov['percent']}%)" if cov["percent"] is not None else ""
        out.append(f"- Term coverage {C.EVIDENCE}: {cov['present']} of {cov['of']} "
                   f"recommended terms used{pct}. A heuristic, not a ranking score.")
        if own["missing_terms"]:
            out.append(f"- Missing terms: {_t(', '.join(own['missing_terms']), 2000)}")
        out.append("")

    out += ["## Pages", "", "| rank | url | used |", "|---|---|---|"]
    analysed = {p["url"] for p in b["pages"]}
    skipped = {s["url"]: s["reason"] for s in b["skipped"]}
    for r in b["results"]:
        status = ("analysed" if r["url"] in analysed
                  else _t(skipped.get(r["url"], "not fetched"), 200))
        out.append(f"| {r['rank']} | {_t(r['url'], 2048)} | {status} |")
    out.append("")
    out += ["## Limits", ""] + [f"- {line}" for line in LIMITS] + [""]
    return "\n".join(out)


def _escape_invisible(text: str) -> str:
    """Escape C0/C1 controls and format characters (bidi, ZWJ/ZWNJ, BOM) as \\uXXXX inside
    the JSON text; the structural newlines of the indentation are kept."""
    return "".join(f"\\u{ord(ch):04x}" if ch != "\n" and unicodedata.category(ch) in ("Cc", "Cf")
                   else ch for ch in text)


def to_json(b: dict) -> str:
    return _escape_invisible(json.dumps(b, indent=2, ensure_ascii=False))
