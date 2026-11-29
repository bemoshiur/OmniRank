"""Turn SERP data + fetched pages into a brief (a JSON-ready dict). Pure; no I/O except
``load_sitemap``.

Definitions (also in docs/brief.md):

* recommended term: used by at least ``MIN_PAGES`` analysed pages AND by at least half of
  them; ranked by pages using it, then total uses, then the term itself. ``median`` is the
  median number of uses per analysed page (pages without the term count as 0).
* length band: word counts of the analysed pages; quartiles by
  ``statistics.quantiles(method="inclusive")``; one page gives a single value.
* never-copied rule: the whole token sequence of every competitor sentence/segment, h2/h3
  heading and page <title> (case-folded, punctuation removed) is competitor text. A term or
  subtopic whose full token sequence equals one of them (2+ tokens) is dropped, however
  short; n-grams that are only PART of a longer competitor segment remain (statistics).
* subtopic: the content words of an h2/h3 heading, de-duplicated and sorted, shared by the
  same threshold of pages. Headings themselves are not reproduced.
* internal-link target: a URL from the owner's sitemap whose path contains the query's
  words or recommended single-word terms; ranked by matches, then URL.
* owner page: missing terms (0 uses), term coverage (present / recommended, percent rounded
  down) and where its length falls against the band.

Everything here is a heuristic and labelled ``[experimental]``; nothing is a ranking factor.
"""
from __future__ import annotations

import statistics
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .. import __version__, clock
from ..packs import xmlsafe
from . import constants as C
from .serp import SerpData, _url_ok
from .text import Doc, is_content, is_question, sequence, term_counts, tokens


class BriefError(Exception):
    pass


@dataclass(frozen=True)
class Page:
    url: str
    doc: Doc


def _num(x: float) -> int | float:
    return int(x) if float(x).is_integer() else round(float(x), 2)


def _shared(df: int, n: int) -> bool:
    return df >= C.MIN_PAGES and df * 2 >= n


def competitor_sequences(pages: list[Page]) -> set[str]:
    """Whole competitor texts (2+ tokens) that may never appear as a term or subtopic."""
    seqs: set[str] = set()
    for p in pages:
        for text in (*p.doc.segments, *p.doc.subheadings, p.doc.title):
            seq = sequence(text or "")
            if " " in seq:
                seqs.add(seq)
    return seqs


def recommended_terms(pages: list[Page], forbidden: set[str] | None = None) -> list[dict]:
    n = len(pages)
    forbidden = forbidden if forbidden is not None else competitor_sequences(pages)
    display: dict[str, str] = {}
    per_page = [term_counts(p.doc.segments, display) for p in pages]
    df: Counter = Counter()
    total: Counter = Counter()
    for counts in per_page:
        df.update(counts.keys())
        total.update(counts)
    chosen = sorted((t for t in df if _shared(df[t], n) and t not in forbidden),
                    key=lambda t: (-df[t], -total[t], t))[:C.MAX_TERMS]
    return [{"term": display.get(t, t), "key": t, "pages": df[t], "total": total[t],
             "median": _num(statistics.median(c.get(t, 0) for c in per_page))}
            for t in chosen]


def length_band(pages: list[Page]) -> dict | None:
    counts = [p.doc.word_count for p in pages]
    if not counts:
        return None
    if len(counts) == 1:
        q1 = med = q3 = counts[0]
    else:
        q1, med, q3 = statistics.quantiles(counts, n=4, method="inclusive")
    return {"word_counts": counts, "min": min(counts), "max": max(counts),
            "q1": _num(q1), "median": _num(med), "q3": _num(q3)}


def _heading_key(text: str) -> str:
    return " ".join(sorted({t for t in tokens(text) if is_content(t)}))


def subtopics(pages: list[Page], forbidden: set[str] | None = None) -> list[dict]:
    n = len(pages)
    forbidden = forbidden if forbidden is not None else competitor_sequences(pages)
    df: Counter = Counter()
    for p in pages:
        df.update({k for k in map(_heading_key, p.doc.subheadings) if k})
    chosen = sorted((k for k in df if _shared(df[k], n) and k not in forbidden),
                    key=lambda k: (-df[k], k))
    return [{"topic": k, "pages": df[k]} for k in chosen[:C.MAX_SUBTOPICS]]


def load_sitemap(path: str | Path) -> list[str]:
    res = xmlsafe.read_xml(Path(path))
    if res.problem:
        raise BriefError(f"sitemap {Path(path).name}: {res.problem} ({res.detail[:200]})")
    root = res.root
    if xmlsafe.local(root.tag) == "sitemapindex":
        raise BriefError("that file is a sitemap index; pass one of the sitemaps it lists")
    if xmlsafe.local(root.tag) != "urlset":
        raise BriefError("not a sitemap (<urlset> expected)")
    urls: list[str] = []
    for url_el in xmlsafe.children(root, "url"):
        loc = _url_ok(xmlsafe.first_text(url_el, "loc"))
        if loc and loc not in urls:
            urls.append(loc)
        if len(urls) >= C.MAX_SITEMAP_URLS:
            break
    return urls


def _same_url(a: str, b: str) -> bool:
    return a.rstrip("/") == b.rstrip("/")


def link_targets(query: str, terms: list[dict], sitemap_urls: list[str],
                 owner_url: str | None) -> list[dict]:
    wanted = {t for t in tokens(query) if is_content(t)}
    wanted |= {t["key"] for t in terms if " " not in t["key"]}
    found = []
    for url in sitemap_urls:
        if owner_url and _same_url(url, owner_url):
            continue
        path_tokens = tokens(unquote(urlsplit(url).path))
        matches = list(dict.fromkeys(t for t in path_tokens if t in wanted))
        if matches:
            found.append({"url": url, "matches": matches})
    found.sort(key=lambda f: (-len(f["matches"]), f["url"]))
    return found[:C.MAX_LINK_TARGETS]


def owner_report(owner: Doc, terms: list[dict], band: dict | None) -> dict:
    counts = term_counts(owner.segments)
    for t in terms:
        t["your_count"] = counts.get(t["key"], 0)
    present = sum(1 for t in terms if t["your_count"] > 0)
    if band is None:
        where = "unknown"
    elif owner.word_count < band["q1"]:
        where = "below"
    elif owner.word_count > band["q3"]:
        where = "above"
    else:
        where = "within"
    return {"word_count": owner.word_count,
            "missing_terms": [t["term"] for t in terms if t["your_count"] == 0],
            "term_coverage": {"present": present, "of": len(terms),
                              "percent": (present * 100 // len(terms)) if terms else None,
                              "label": C.EVIDENCE},
            "length_band": where}


def build_brief(serp: SerpData, pages: list[Page], *, owner: Doc | None = None,
                owner_url: str | None = None, sitemap_urls: list[str] | None = None,
                skipped: list[dict] | None = None) -> dict:
    forbidden = competitor_sequences(pages)
    terms = recommended_terms(pages, forbidden)
    band = length_band(pages)
    brief = {
        "schema": "omnirank.brief", "version": 1, "generator": f"OmniRank {__version__}",
        "generated_on": clock.today().isoformat(), "evidence": C.EVIDENCE,
        "query": serp.query, "provider": serp.provider,
        "results": [{"rank": r.rank, "url": r.url} for r in serp.results],
        "pages_analysed": len(pages),
        "pages": [{"url": p.url, "word_count": p.doc.word_count, "truncated": p.doc.truncated}
                  for p in pages],
        "skipped": list(skipped or []),
        "terms": terms, "length": band, "subtopics": subtopics(pages, forbidden),
        "question_headings_on_competitor_pages": sum(
            1 for p in pages for h in p.doc.subheadings if is_question(h)),
        "questions": list(serp.questions),
        "link_targets": (link_targets(serp.query, terms, sitemap_urls, owner_url)
                         if sitemap_urls is not None else None),
        "your_page": owner_report(owner, terms, band) if owner is not None else None,
        "thresholds": {"min_pages": C.MIN_PAGES, "min_share_of_pages": 0.5,
                       "quartile_method": "statistics.quantiles inclusive"},
    }
    return brief
