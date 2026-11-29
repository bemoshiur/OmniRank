"""Site-level analysis of a finished crawl -> the report dict (JSON/CSV/SARIF source).

Definitions (also in docs/crawl.md):

* link graph: unique (source, target) internal ``<a href>`` pairs, self-links excluded.
  ``in_degree``/``out_degree`` count those pairs. ``depth`` is the shortest distance from
  the start URL over link AND redirect edges (each hop counts 1); ``None`` = unreachable.
* orphan: a sitemap URL (not the start URL) with no inbound internal link from any
  crawled page.
* broken link: an internal link pair whose target answered 4xx/5xx or no HTTP response
  (plus external targets when ``--check-external`` ran).
* redirect chain: a linked/sitemap/start URL whose redirect needs 2+ hops to end;
  loop: a hop revisits a URL already in the chain.
* exact duplicate: identical main-content text (``<main>``, else ``<article>``, else
  ``<body>``; lower-cased word tokens). Near duplicate: Jaccard similarity of 5-word
  shingle sets >= 0.90 (exact when both sets have <= 256 shingles, otherwise the
  bottom-256 MinHash estimate), only among the first 1,000 OK HTML pages.
* soft 404 (HEURISTIC): an OK (2xx) page whose title or h1 reads like an error page, plus
  a site-level probe of a URL that cannot exist.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict, deque
from itertools import combinations

from .. import __version__, clock
from .crawler import CrawlResult, robots_directives

SHINGLE = 5
NEAR_THRESHOLD = 0.90
SKETCH = 256
MAX_NEAR_PAGES = 1000
_HREFLANG = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z]{4})?(?:-(?:[A-Za-z]{2}|\d{3}))?")
_SOFT404 = re.compile(r"\b(?:404|not found|page not found|no longer (?:exists|available)|"
                      r"does ?n[o']t exist|cannot be found)\b|পাওয়া যায়নি", re.IGNORECASE)

NOTES = [
    ("Public read-only scan: robots.txt obeyed for the OmniRank user-agent; only same-site "
    "URLs are fetched."),
    ("Soft-404 detection is a heuristic (error-like title/h1 on a 2xx page, and a probe URL "
    "that should not exist); confirm by hand."),
    "Near-duplicate threshold: Jaccard >= 0.90 on 5-word shingles of the main content.",
    ("Counts describe this crawl only; a stopped budget (see 'budget') means the site may "
    "have more pages and links than were seen."),
]


def _ok_html(rec: dict) -> bool:
    return rec["parsed"] and 200 <= rec["status"] < 300


def _indexable(rec: dict) -> bool:
    if not _ok_html(rec):
        return False
    if any(t in ("noindex", "none") for t in robots_directives(rec)):
        return False
    return rec["canonical"] in (None, rec["url"])


def _hash64(text: str) -> int:
    return int.from_bytes(hashlib.blake2b(text.encode("utf-8"), digest_size=8).digest(), "big")


def _shingles(tokens: list[str]) -> set[int]:
    low = [t.casefold() for t in tokens]
    return {_hash64(" ".join(low[i:i + SHINGLE])) for i in range(len(low) - SHINGLE + 1)}


def _jaccard(a: set[int], b: set[int]) -> float:
    if len(a) <= SKETCH and len(b) <= SKETCH:
        return len(a & b) / len(a | b)
    sa, sb = set(sorted(a)[:SKETCH]), set(sorted(b)[:SKETCH])
    union = sorted(sa | sb)[:SKETCH]
    return sum(1 for h in union if h in sa and h in sb) / len(union)


def _issue(ident: str, severity: str, url: str, observed: str, expected: str, fix: str,
           evidence: str, *, heuristic: bool = False) -> dict:
    out = {"id": ident, "severity": severity, "layer": "crawl", "gate": ident, "url": url,
           "observed": observed, "expected": expected, "fix": fix, "evidence": evidence}
    if heuristic:
        out["heuristic"] = True
    return out


def _groups(pages: list[dict], key) -> list[list[str]]:
    by: dict[str, list[str]] = defaultdict(list)
    for rec in pages:
        value = key(rec)
        if value:
            by[" ".join(value.casefold().split())].append(rec["url"])
    return [urls for urls in by.values() if len(urls) > 1]


def build_report(result: CrawlResult) -> dict:
    records = result.records
    pages = list(records.values())
    ok_pages = [r for r in pages if _ok_html(r)]
    issues: list[dict] = []

    # --- link graph ------------------------------------------------------------------
    pairs: list[tuple[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for link in result.links:
        pair = (link["source"], link["target"])
        if link["internal"] and pair[0] != pair[1] and pair not in seen_pairs:
            seen_pairs.add(pair)
            pairs.append(pair)
    indeg: Counter = Counter(t for _, t in pairs)
    outdeg: Counter = Counter(s for s, _ in pairs)
    adjacency: dict[str, list[str]] = defaultdict(list)
    for s, t in pairs + list(result.redirect_edges):
        adjacency[s].append(t)
    depth: dict[str, int] = {result.start_url: 0}
    queue = deque([result.start_url])
    while queue:
        node = queue.popleft()
        for nxt in adjacency[node]:
            if nxt not in depth:
                depth[nxt] = depth[node] + 1
                queue.append(nxt)

    # --- broken links ------------------------------------------------------------------
    broken = []
    for s, t in pairs:
        rec = records.get(t)
        if rec is not None and not rec["blocked_by_policy"] and \
                (rec["status"] == 0 or rec["status"] >= 400):
            broken.append((s, t, rec["status"]))
            issues.append(_issue("crawl.link.broken", "error", s,
                                 f"links to {t} which answered "
                                 f"{rec['status'] or 'no response: ' + (rec['error'] or '')}",
                                 "internal links point to pages that answer 2xx",
                                 "update or remove the link, or restore the page",
                                 "[standard]"))
    for ext in result.external:
        if ext["status"] is not None and (ext["status"] == 0 or ext["status"] >= 400) \
                and ext["result"] != "blocked-by-policy":
            sources = sorted({lk["source"] for lk in result.links if lk["target"] == ext["url"]})
            for s in sources:
                broken.append((s, ext["url"], ext["status"]))
                issues.append(_issue("crawl.link.broken-external", "warning", s,
                                     f"links to {ext['url']} which answered {ext['status']}",
                                     "external links resolve", "update or remove the link",
                                     "[standard]"))

    # --- redirects ---------------------------------------------------------------------
    redirects = [r for r in pages if r["redirect"]]
    chains = [r for r in redirects if r["redirect"]["result"] == "ok"
              and r["redirect"]["hops"] >= 2]
    loops = [r for r in redirects if r["redirect"]["result"] == "loop"]
    for r in chains:
        issues.append(_issue("crawl.redirect.chain", "warning", r["url"],
                             f"{r['redirect']['hops']} hops to {r['redirect']['final_url']}",
                             "one redirect hop at most", "point links and the first "
                             "redirect straight at the final URL", "[guideline]"))
    for r in loops:
        issues.append(_issue("crawl.redirect.loop", "error", r["url"],
                             "redirect chain returns to a URL it already visited",
                             "redirects end at a page", "break the loop", "[standard]"))
    for r in redirects:
        if r["redirect"]["result"] == "too-many-hops":
            issues.append(_issue("crawl.redirect.too-many-hops", "error", r["url"],
                                 f"more than {result.config['max_redirects']} hops",
                                 "a short redirect chain", "shorten the chain",
                                 "[guideline]"))

    # --- sitemap vs crawl --------------------------------------------------------------
    sitemap_urls = result.sitemap.urls
    in_sitemap = set(sitemap_urls)
    orphans = [u for u in sitemap_urls if u != result.start_url and indeg[u] == 0]
    for u in orphans:
        issues.append(_issue("crawl.orphan", "warning", u,
                             "listed in the sitemap but no crawled page links to it",
                             "every important page has an internal link",
                             "link to it from a relevant page, or drop it from the sitemap",
                             "[guideline]"))
    not_linked = [r["url"] for r in pages if r["source"] == "sitemap"]
    not_linked += [u for u in sitemap_urls if u not in records and u not in not_linked]
    sitemap_not_ok = [u for u in sitemap_urls if u in records and not _indexable(records[u])]
    for u in sitemap_not_ok:
        issues.append(_issue("crawl.sitemap.not-indexable", "warning", u,
                             f"in the sitemap but answered {records[u]['status']} or is not "
                             "indexable (noindex, canonicalised or not HTML)",
                             "a sitemap lists only canonical, indexable 200 URLs",
                             "remove it from the sitemap or fix the page", "[guideline]"))
    missing_from_sitemap = [r["url"] for r in pages if _indexable(r)
                            and r["url"] not in in_sitemap]
    if sitemap_urls:
        for u in missing_from_sitemap:
            issues.append(_issue("crawl.sitemap.missing-page", "info", u,
                                 "indexable page found by crawling but not in the sitemap",
                                 "the sitemap lists every indexable page",
                                 "add it to the sitemap (or make it non-indexable)",
                                 "[guideline]"))

    # --- duplicates --------------------------------------------------------------------
    by_hash: dict[str, list[str]] = defaultdict(list)
    for r in ok_pages:
        tokens = result.tokens.get(r["url"]) or []
        if tokens:
            text = " ".join(t.casefold() for t in tokens)
            by_hash[hashlib.sha256(text.encode("utf-8")).hexdigest()].append(r["url"])
    exact = [urls for urls in by_hash.values() if len(urls) > 1]
    exact_of = {u: i for i, urls in enumerate(exact) for u in urls}
    for urls in exact:
        for u in urls[1:]:
            issues.append(_issue("crawl.duplicate.exact", "warning", u,
                                 f"same main content as {urls[0]}", "unique content per URL",
                                 "merge the pages or canonicalise to one", "[guideline]"))
    shingled = [(r["url"], _shingles(result.tokens.get(r["url"]) or []))
                for r in ok_pages[:MAX_NEAR_PAGES]]
    shingled = [(u, s) for u, s in shingled if s]
    near = []
    for (ua, sa), (ub, sb) in combinations(shingled, 2):
        if ua in exact_of and exact_of.get(ub) == exact_of[ua]:
            continue
        if min(len(sa), len(sb)) / max(len(sa), len(sb)) < NEAR_THRESHOLD:
            continue
        j = _jaccard(sa, sb)
        if j >= NEAR_THRESHOLD:
            near.append({"urls": [ua, ub], "jaccard": round(j, 4)})
            issues.append(_issue("crawl.duplicate.near", "info", ub,
                                 f"main content {j:.0%} similar to {ua}",
                                 "substantially different content per URL",
                                 "differentiate or consolidate the pages", "[guideline]"))
    title_groups = _groups(ok_pages, lambda r: r["title"])
    desc_groups = _groups(ok_pages, lambda r: r["description"])
    for urls in title_groups:
        for u in urls:
            issues.append(_issue("crawl.title.duplicate", "warning", u,
                                 f"title shared by {len(urls)} pages", "a unique <title>",
                                 "write a distinct title", "[guideline]"))
    for urls in desc_groups:
        for u in urls:
            issues.append(_issue("crawl.description.duplicate", "info", u,
                                 f"meta description shared by {len(urls)} pages",
                                 "a unique meta description", "write a distinct description",
                                 "[guideline]"))

    # --- hreflang ----------------------------------------------------------------------
    invalid = non_recip = bad_target = 0
    for r in ok_pages:
        for alt in r["hreflang"]:
            lang, href = alt["lang"], alt["href"]
            if lang.lower() != "x-default" and not _HREFLANG.fullmatch(lang):
                invalid += 1
                issues.append(_issue("crawl.hreflang.invalid", "error", r["url"],
                                     f"hreflang {lang!r} is not a language(-region) code",
                                     "ISO 639-1 language, optional ISO 3166-1 region, or "
                                     "x-default", "fix the code", "[guideline]"))
            if href is None or href == r["url"] or lang.lower() == "x-default":
                continue
            target = records.get(href)
            if target is None or not _ok_html(target):
                bad_target += 1
                issues.append(_issue("crawl.hreflang.bad-target", "warning", r["url"],
                                     f"hreflang {lang} points to {href}, which was not "
                                     "crawled as an OK HTML page", "alternates answer 200",
                                     "point it at the live alternate", "[guideline]"))
            elif r["url"] not in {a["href"] for a in target["hreflang"]}:
                non_recip += 1
                issues.append(_issue("crawl.hreflang.non-reciprocal", "warning", r["url"],
                                     f"hreflang {lang} -> {href}, but {href} does not link "
                                     "back", "hreflang annotations are reciprocal",
                                     "add the return annotation on the alternate",
                                     "[guideline]"))

    # --- soft 404 ----------------------------------------------------------------------
    soft = [r for r in ok_pages
            if any(_SOFT404.search(t or "") for t in [r["title"], *r["h1"]])]
    for r in soft:
        issues.append(_issue("crawl.soft404", "warning", r["url"],
                             f"answered {r['status']} but reads like an error page "
                             f"(title {r['title']!r})", "missing pages answer 404 or 410",
                             "return a real 404/410, or fix the content", "[guideline]",
                             heuristic=True))
    if result.probe and 200 <= result.probe["status"] < 300:
        issues.append(_issue("crawl.soft404.site", "warning", result.probe["url"],
                             f"a URL that should not exist answered {result.probe['status']}",
                             "unknown URLs answer 404", "make the catch-all route return 404",
                             "[guideline]", heuristic=True))

    for u in result.blocked_by_robots:
        issues.append(_issue("crawl.robots.blocked", "info", u,
                             "linked but disallowed by robots.txt for OmniRank; not fetched",
                             "(informational)", "none needed if intended", "[standard]"))
    missing_alt = sum(len(r["images_missing_alt"]) for r in ok_pages)
    missing_dims = sum(len(r["images_missing_dimensions"]) for r in ok_pages)
    for r in ok_pages:
        if r["images_missing_alt"]:
            issues.append(_issue("crawl.image.alt-missing", "info", r["url"],
                                 f"{len(r['images_missing_alt'])} <img> without alt",
                                 "alt text (alt=\"\" for decorative images)",
                                 "add alt attributes", "[standard]"))
        if r["images_missing_dimensions"]:
            issues.append(_issue("crawl.image.dimensions-missing", "info", r["url"],
                                 f"{len(r['images_missing_dimensions'])} <img> without "
                                 "width/height", "explicit width and height",
                                 "add width and height attributes", "[guideline]"))

    external_targets = sorted({lk["target"] for lk in result.links if not lk["internal"]})
    depths = [depth[r["url"]] for r in pages if r["url"] in depth]

    page_rows = []
    for r in pages:
        row = {k: v for k, v in r.items() if k != "crawl_depth"}
        row.update(depth=depth.get(r["url"]), in_degree=indeg[r["url"]],
                   out_degree=outdeg[r["url"]], indexable=_indexable(r),
                   in_sitemap=r["url"] in in_sitemap)
        page_rows.append(row)

    summary = {
        "pages_fetched": len(pages),
        "status_counts": dict(sorted(Counter(str(r["status"]) for r in pages).items())),
        "redirects": len(redirects), "redirect_chains": len(chains),
        "redirect_loops": len(loops), "broken_links": len(broken),
        "blocked_by_robots": len(result.blocked_by_robots),
        "orphans": len(orphans), "sitemap_urls": len(sitemap_urls),
        "sitemap_offsite_ignored": result.sitemap.offsite,
        "sitemap_not_linked": len(not_linked), "sitemap_url_not_ok": len(sitemap_not_ok),
        "crawled_not_in_sitemap": len(missing_from_sitemap),
        "exact_duplicate_groups": len(exact), "near_duplicate_pairs": len(near),
        "duplicate_title_groups": len(title_groups),
        "duplicate_description_groups": len(desc_groups),
        "hreflang_invalid": invalid, "hreflang_non_reciprocal": non_recip,
        "hreflang_bad_target": bad_target, "soft_404": len(soft),
        "external_links": len(external_targets),
        "images_missing_alt": missing_alt, "images_missing_dimensions": missing_dims,
        "noindex": sum(1 for r in ok_pages
                       if any(t in ("noindex", "none") for t in robots_directives(r))),
        "max_depth": max(depths) if depths else None,
        "unreachable": sum(1 for r in pages if r["url"] not in depth),
    }
    return {
        "tool": "omnirank crawl", "version": __version__, "scan": "public read-only scan",
        "generated_on": clock.today().isoformat(), "start_url": result.start_url,
        "config": result.config, "rendered": result.rendered,
        "robots": result.robots, "sitemap": result.sitemap.to_dict(),
        "budget": {"exhausted": result.exhausted, "bytes": result.bytes_downloaded},
        "soft404_probe": result.probe, "summary": summary, "issues": issues,
        "duplicates": {"exact": exact, "near": near, "titles": title_groups,
                       "descriptions": desc_groups},
        "pages": page_rows, "links": result.links, "external": result.external,
        "blocked_by_robots": list(result.blocked_by_robots),
        "notes": NOTES, "near_duplicate_threshold": NEAR_THRESHOLD,
    }
