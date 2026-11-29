"""Sitemap discovery for the crawl: robots.txt ``Sitemap:`` lines plus ``/sitemap.xml``.

Parsed only after ``packs.xmlsafe.check_untrusted`` (no DOCTYPE/ENTITY, UTF-8/16 only).
A ``<sitemapindex>`` is followed one level (at most ``MAX_CHILDREN`` child sitemaps).
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field

from ..packs.xmlsafe import MAX_XML_BYTES, check_untrusted, local
from .text import clean
from .urls import normalize, same_site

MAX_CHILDREN = 50
MAX_SITEMAP_URLS = 50_000


@dataclass
class SitemapResult:
    urls: list[str] = field(default_factory=list)
    offsite: int = 0
    fetched: list[str] = field(default_factory=list)
    problems: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"fetched": list(self.fetched), "url_count": len(self.urls),
                "offsite_ignored": self.offsite, "problems": list(self.problems)}


def _locs(root: ET.Element, parent: str) -> list[str]:
    out = []
    for item in root:
        if local(item.tag) != parent:
            continue
        for child in item:
            if local(child.tag) == "loc" and (child.text or "").strip():
                out.append(child.text.strip())
    return out


def collect(get: Callable, listed: list[str], default: str, site_host: str,
            allowed: Callable[[str], bool]) -> SitemapResult:
    """``get(url, max_bytes)`` returns a fetcher Response. ``listed`` are the robots.txt
    ``Sitemap:`` URLs; ``default`` (``/sitemap.xml``) is tried too and a 404 there is not
    a problem (a site need not have one at that path)."""
    result = SitemapResult()
    seen_urls: set[str] = set()
    queue = [(s, 0, False) for s in listed] + [(default, 0, True)]
    visited: set[str] = set()
    while queue:
        src, level, is_default = queue.pop(0)
        url = normalize(src)
        if url is None or url in visited:
            continue
        visited.add(url)
        if not same_site(url, site_host):
            result.problems.append({"url": clean(src, 300), "problem": "offsite-sitemap"})
            continue
        if not allowed(url):
            result.problems.append({"url": url, "problem": "blocked-by-robots"})
            continue
        resp = get(url, MAX_XML_BYTES)
        if is_default and resp.status == 404:
            continue
        result.fetched.append(url)
        if not 200 <= resp.status < 300:
            result.problems.append({"url": url, "problem": f"http-{resp.status}"})
            continue
        if resp.truncated:
            result.problems.append({"url": url, "problem": "too-large",
                                    "detail": f"over {MAX_XML_BYTES} bytes"})
            continue
        problem, detail = check_untrusted(resp.body)
        if problem:
            result.problems.append({"url": url, "problem": problem, "detail": detail})
            continue
        try:
            root = ET.fromstring(resp.body)
        except (ET.ParseError, ValueError) as exc:
            result.problems.append({"url": url, "problem": "malformed",
                                    "detail": clean(exc, 200)})
            continue
        if local(root.tag) == "sitemapindex":
            if level == 0:
                queue.extend((c, 1, False) for c in _locs(root, "sitemap")[:MAX_CHILDREN])
            else:
                result.problems.append({"url": url, "problem": "nested-index-ignored"})
            continue
        for loc in _locs(root, "url"):
            page = normalize(loc)
            if page is None or not same_site(page, site_host):
                result.offsite += 1
                continue
            if page not in seen_urls and len(result.urls) < MAX_SITEMAP_URLS:
                seen_urls.add(page)
                result.urls.append(page)
    return result
