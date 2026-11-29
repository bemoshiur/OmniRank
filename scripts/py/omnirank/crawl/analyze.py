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
  ``<body>``; lower-cased word tokens, ALL of them hashed). Near duplicate: Jaccard
  similarity of 5-word shingle sets >= 0.90 (exact when both sets have <= 256 shingles,
  otherwise estimated from each page's bottom-256 sketch, computed once per page).
  Candidate pairs come from LSH banding of a 128-bin one-permutation MinHash signature
  (16 bands x 8 rows; a pair at Jaccard 0.90 is missed with probability ~1e-4); at most
  ``NEAR_PAIR_BUDGET`` candidate pairs are examined, beyond that the report says the
  near-duplicate analysis was truncated.
* soft 404 (HEURISTIC): an OK (2xx) page whose title or h1 reads like an error page, plus
  a site-level probe of a URL that cannot exist.
"""
from __future__ import annotations

import hashlib
import heapq
import re
from bisect import bisect_right
from collections import Counter, defaultdict, deque
from dataclasses import dataclass

from .. import __version__, clock
from .crawler import MAX_LINKS_TOTAL, CrawlResult, robots_directives
from .urls import host_of

SHINGLE = 5
NEAR_THRESHOLD = 0.90
SKETCH = 256
MAX_NEAR_PAGES = 5000
NEAR_PAIR_BUDGET = 500_000
BINS, BANDS, ROWS = 128, 16, 8
_BIN_SHIFT = 57                       # top 7 bits of a 64-bit hash pick one of 128 bins
_LOW = (1 << _BIN_SHIFT) - 1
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


@dataclass
class _Sketch:
    url: str
    size: int                          # number of distinct shingles
    full: frozenset | None             # all shingles when size <= SKETCH
    bottom: list[int]                  # the SKETCH smallest shingle hashes, sorted
    signature: tuple                   # densified one-permutation MinHash, BINS slots


def _sketch(url: str, tokens: list[str]) -> _Sketch | None:
    hashes = _shingles(tokens)
    if not hashes:
        return None
    bins: list[int | None] = [None] * BINS
    for h in hashes:
        b, v = h >> _BIN_SHIFT, h & _LOW
        if bins[b] is None or v < bins[b]:
            bins[b] = v
    filled = [i for i, v in enumerate(bins) if v is not None]
    signature = []
    for i, v in enumerate(bins):
        if v is not None:
            signature.append((v, 0))
        else:                          # densify: borrow the next filled bin (rotation)
            j = next((k for k in filled if k > i), filled[0])
            signature.append((bins[j], (j - i) % BINS))
    return _Sketch(url, len(hashes), frozenset(hashes) if len(hashes) <= SKETCH else None,
                   heapq.nsmallest(SKETCH, hashes), tuple(signature))


def _jaccard(a: _Sketch, b: _Sketch) -> float:
    if a.full is not None and b.full is not None:
        return len(a.full & b.full) / len(a.full | b.full)
    t = min(a.bottom[-1], b.bottom[-1])
    sa = set(a.bottom[:bisect_right(a.bottom, t)])
    sb = set(b.bottom[:bisect_right(b.bottom, t)])
    return len(sa & sb) / len(sa | sb)


def near_duplicates(pages: list[tuple[str, list[str]]],
                    same_group: dict[str, int] | None = None) -> tuple[list[dict], bool]:
    """Near-duplicate pairs among ``(url, tokens)`` pages, and whether the pair budget
    (or the page cap) cut the analysis short."""
    same_group = same_group or {}
    truncated = len(pages) > MAX_NEAR_PAGES
    sketches = [s for s in (_sketch(u, t) for u, t in pages[:MAX_NEAR_PAGES]) if s]
    buckets: dict[tuple, list[int]] = defaultdict(list)
    for idx, sk in enumerate(sketches):
        for band in range(BANDS):
            key = (band, sk.signature[band * ROWS:(band + 1) * ROWS])
            buckets[key].append(idx)
    examined = 0
    seen: set[tuple[int, int]] = set()
    found: list[tuple[int, int, float]] = []
    for members in buckets.values():
        if truncated and examined >= NEAR_PAIR_BUDGET:
            break
        for x in range(len(members)):
            for y in range(x + 1, len(members)):
                pair = (members[x], members[y])
                if pair in seen:
                    continue
                if examined >= NEAR_PAIR_BUDGET:
                    truncated = True
                    break
                examined += 1
                seen.add(pair)
                a, b = sketches[pair[0]], sketches[pair[1]]
                if a.url in same_group and same_group.get(b.url) == same_group[a.url]:
                    continue
                if min(a.size, b.size) / max(a.size, b.size) < NEAR_THRESHOLD:
                    continue
                j = _jaccard(a, b)
                if j >= NEAR_THRESHOLD:
                    found.append((pair[0], pair[1], j))
            if truncated and examined >= NEAR_PAIR_BUDGET:
                break
    found.sort()
    return ([{"urls": [sketches[i].url, sketches[k].url], "jaccard": round(j, 4)}
             for i, k, j in found], truncated)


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
        if rec is not None and not rec["blocked_by_policy"] and not rec.get("skipped") and \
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
    # an inbound link that reaches a page through a redirect still counts
    reached = set(indeg)
    for _, t in pairs:
        rec = records.get(t)
        if rec is not None and rec["redirect"] and rec["redirect"]["result"] == "ok":
            reached.add(rec["redirect"]["final_url"])
    orphans = [u for u in sitemap_urls if u != result.start_url and u not in reached]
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
        digest = result.content_hashes.get(r["url"])
        if digest:
            by_hash[digest].append(r["url"])
    exact = [urls for urls in by_hash.values() if len(urls) > 1]
    exact_of = {u: i for i, urls in enumerate(exact) for u in urls}
    for urls in exact:
        for u in urls[1:]:
            issues.append(_issue("crawl.duplicate.exact", "warning", u,
                                 f"same main content as {urls[0]}", "unique content per URL",
                                 "merge the pages or canonicalise to one", "[guideline]"))
    near, near_truncated = near_duplicates(
        [(r["url"], result.tokens.get(r["url"]) or []) for r in ok_pages], exact_of)
    for pair in near:
        ua, ub = pair["urls"]
        issues.append(_issue("crawl.duplicate.near", "info", ub,
                             f"main content {pair['jaccard']:.0%} similar to {ua}",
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
    invalid = non_recip = bad_target = not_checked = missing_self = dup_lang = 0
    for r in ok_pages:
        alts = r["hreflang"]
        if not alts:
            continue
        if all(a["href"] != r["url"] for a in alts):
            missing_self += 1
            issues.append(_issue("crawl.hreflang.missing-self", "warning", r["url"],
                                 "hreflang set does not include the page itself",
                                 "each page lists itself among its alternates",
                                 "add a self-referencing hreflang", "[guideline]"))
        counts = Counter(a["lang"].lower() for a in alts)
        for lang, n in counts.items():
            if n > 1 and len({a["href"] for a in alts if a["lang"].lower() == lang}) > 1:
                dup_lang += 1
                issues.append(_issue("crawl.hreflang.duplicate-lang", "error", r["url"],
                                     f"hreflang {lang!r} points to more than one URL",
                                     "one URL per language(-region) code",
                                     "keep one alternate per code", "[guideline]"))
        for alt in alts:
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
            if target is None:
                not_checked += 1             # other site, robots.txt or a budget
                continue
            if not _ok_html(target):
                bad_target += 1
                issues.append(_issue("crawl.hreflang.bad-target", "warning", r["url"],
                                     f"hreflang {lang} points to {href}, which answered "
                                     f"{target['status']} or is not HTML",
                                     "alternates answer 200", "point it at the live alternate",
                                     "[guideline]"))
            elif r["url"] not in {a["href"] for a in target["hreflang"]}:
                non_recip += 1
                issues.append(_issue("crawl.hreflang.non-reciprocal", "warning", r["url"],
                                     f"hreflang {lang} -> {href}, but {href} does not link "
                                     "back", "hreflang annotations are reciprocal",
                                     "add the return annotation on the alternate",
                                     "[guideline]"))

    # --- canonical ---------------------------------------------------------------------
    canon_cross = canon_bad = canon_chain = 0
    for r in ok_pages:
        target_url = r["canonical"]
        if not target_url or target_url == r["url"]:
            continue
        if host_of(target_url) != result.site_host:
            canon_cross += 1
            issues.append(_issue("crawl.canonical.cross-domain", "info", r["url"],
                                 f"canonical points to another host: {target_url}",
                                 "intentional cross-domain canonicals only",
                                 "check the canonical is meant to leave the site",
                                 "[guideline]"))
            continue
        target = records.get(target_url)
        if target is None:
            continue
        if not _ok_html(target):
            canon_bad += 1
            issues.append(_issue("crawl.canonical.target-not-ok", "error", r["url"],
                                 f"canonical {target_url} answered {target['status']}",
                                 "the canonical URL answers 200 with HTML",
                                 "point the canonical at a live page", "[guideline]"))
        elif target["canonical"] not in (None, target_url):
            canon_chain += 1
            issues.append(_issue("crawl.canonical.chain", "warning", r["url"],
                                 f"canonical {target_url} itself canonicalises to "
                                 f"{target['canonical']}", "canonicals point at the final URL",
                                 "point the canonical straight at the final URL",
                                 "[guideline]"))

    # --- soft 404 ----------------------------------------------------------------------
    soft = [r for r in ok_pages
            if any(_SOFT404.search(t or "") for t in [r["title"], *r["h1"]])]
    for r in soft:
        issues.append(_issue("crawl.soft404", "warning", r["url"],
                             f"answered {r['status']} but reads like an error page "
                             f"(title {r['title']!r})", "missing pages answer 404 or 410",
                             "return a real 404/410, or fix the content", "[experimental]",
                             heuristic=True))
    if result.probe and 200 <= result.probe["status"] < 300:
        issues.append(_issue("crawl.soft404.site", "warning", result.probe["url"],
                             f"a URL that should not exist answered {result.probe['status']}",
                             "unknown URLs answer 404", "make the catch-all route return 404",
                             "[experimental]", heuristic=True))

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
        "hreflang_bad_target": bad_target, "hreflang_not_checked": not_checked,
        "hreflang_missing_self": missing_self, "hreflang_duplicate_lang": dup_lang,
        "canonical_cross_domain": canon_cross, "canonical_target_not_ok": canon_bad,
        "canonical_chain": canon_chain, "near_duplicate_truncated": near_truncated,
        "soft_404": len(soft),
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
        "notes": NOTES + ([(f"Only the first {MAX_LINKS_TOTAL} links are stored in this "
                           "report; degrees and broken-link counts cover those links.")]
                          if result.links_truncated else [])
        + (["Near-duplicate analysis truncated (page cap or pair budget reached)."]
           if near_truncated else []),
        "near_duplicate_threshold": NEAR_THRESHOLD,
        "links_truncated": result.links_truncated, "aborted": result.aborted,
    }
