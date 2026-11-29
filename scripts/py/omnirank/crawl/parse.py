"""Per-page extraction from one HTML document (already size-capped by the fetcher)."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from bs4 import BeautifulSoup

from ..html import find_all_rel, find_meta, find_rel
from .text import clean, words
from .urls import normalize

MAX_LINKS_PER_PAGE = 5000
MAX_IMAGES_LISTED = 200
MAX_TOKENS = 20000


@dataclass
class Link:
    target: str
    text: str
    rel: list[str]


@dataclass
class PageInfo:
    title: str | None = None
    h1: list[str] = field(default_factory=list)
    description: str | None = None
    canonical: str | None = None
    meta_robots: str | None = None
    hreflang: list[dict] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    images_missing_alt: list[str] = field(default_factory=list)
    images_missing_dimensions: list[str] = field(default_factory=list)
    tokens: list[str] = field(default_factory=list)
    content_hash: str | None = None    # sha256 of ALL main-content tokens (not capped)


def soup_of(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "lxml")


def _rel(tag) -> list[str]:
    rel = tag.get("rel") or []
    values = rel if isinstance(rel, list) else str(rel).split()
    return [clean(v, 40).lower() for v in values if str(v).strip()]


def parse_page(url: str, html: str) -> PageInfo:
    soup = soup_of(html)
    info = PageInfo()
    base_tag = soup.find("base", href=True)
    base = normalize(str(base_tag["href"]), url) if base_tag else None
    base = base or url

    if soup.title is not None:
        info.title = clean(soup.title.get_text(" "))
    info.h1 = [clean(h.get_text(" ")) for h in soup.find_all("h1")][:20]
    desc = find_meta(soup, "description")
    if desc is not None and desc.get("content") is not None:
        info.description = clean(desc.get("content"))
    robots = find_meta(soup, "robots")
    if robots is not None and robots.get("content") is not None:
        info.meta_robots = clean(robots.get("content"), 200).lower()
    canonical = find_rel(soup, "link", "canonical")
    if canonical is not None and canonical.get("href"):
        info.canonical = normalize(str(canonical["href"]), base)
    for tag in find_all_rel(soup, "link", "alternate")[:500]:
        if tag.get("hreflang") is None:
            continue
        info.hreflang.append({"lang": clean(tag.get("hreflang"), 40),
                              "href": normalize(str(tag.get("href") or ""), base)})

    # Inert markup is not part of the page's link graph or text.
    for tag in soup.find_all(["template", "noscript", "script", "style"]):
        tag.decompose()
    for a in soup.find_all("a", href=True):
        if len(info.links) >= MAX_LINKS_PER_PAGE:
            break
        target = normalize(str(a["href"]), base)
        if target is None:
            continue
        info.links.append(Link(target, clean(a.get_text(" "), 200), _rel(a)))

    for img in soup.find_all("img"):
        src = clean(img.get("src") or img.get("data-src") or "(no src)", 300)
        if img.get("alt") is None and len(info.images_missing_alt) < MAX_IMAGES_LISTED:
            info.images_missing_alt.append(src)
        if (img.get("width") is None or img.get("height") is None) and \
                len(info.images_missing_dimensions) < MAX_IMAGES_LISTED:
            info.images_missing_dimensions.append(src)

    main = soup.find("main") or soup.find("article") or soup.body or soup
    all_tokens = words(main.get_text(" "))
    if all_tokens:
        digest = hashlib.sha256()
        for token in all_tokens:
            digest.update(token.casefold().encode("utf-8") + b"\x00")
        info.content_hash = digest.hexdigest()
    info.tokens = all_tokens[:MAX_TOKENS]
    return info
