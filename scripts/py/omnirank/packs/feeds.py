"""RSS / Atom / sitemap reading for the blog pack. Read-only; XML is read safely."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date
from email.utils import parsedate_to_datetime
from pathlib import Path

from .xmlsafe import children, first_text, local, read_xml

FEED_NAMES = {"rss.xml", "feed.xml", "atom.xml", "index.xml", "feed.atom", "rss", "feed",
              "feed.rss"}


@dataclass
class FeedEntry:
    link: str | None
    guid: str | None
    title: str | None
    date_raw: str | None        # pubDate / updated as written
    date: date | None
    published: date | None = None


@dataclass
class FeedInfo:
    path: str
    kind: str                   # "rss" | "atom"
    channel_link: str | None = None
    entries: list[FeedEntry] = field(default_factory=list)
    problems: list[tuple[str, str, str]] = field(default_factory=list)  # (id, severity, msg)


def parse_rfc822(text: str) -> date | None:
    try:
        return parsedate_to_datetime(text.strip()).date()
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


def parse_rfc3339(text: str) -> date | None:
    text = text.strip()
    if len(text) < 10 or text[4:5] != "-" or text[7:8] != "-":
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def parse_feed(path: Path, rel: str) -> tuple[FeedInfo | None, tuple[str, str] | None]:
    """(feed, None) or (None, (problem, detail)). Problem codes mirror ``read_xml``."""
    res = read_xml(path)
    if res.root is None:
        return None, (res.problem or "malformed", res.detail)
    root = res.root
    name = local(root.tag)
    if name == "rss":
        return _rss(root, rel), None
    if name == "feed":
        return _atom(root, rel), None
    return None, ("not-a-feed", f"root element <{name}> is neither <rss> nor <feed>")


def _rss(root: ET.Element, rel: str) -> FeedInfo:
    info = FeedInfo(rel, "rss")
    channels = children(root, "channel")
    if not channels:
        info.problems.append(("blog.feed.channel-missing", "error",
                              "RSS feed has no <channel> element"))
        return info
    ch = channels[0]
    for req in ("title", "link", "description"):
        if not first_text(ch, req):
            info.problems.append(("blog.feed.channel-field-missing", "error",
                                  f"RSS <channel> has no <{req}> (required by RSS 2.0)"))
    info.channel_link = first_text(ch, "link")
    for item in children(ch, "item"):
        link = first_text(item, "link")
        guid = first_text(item, "guid")
        raw = first_text(item, "pubDate")
        d = parse_rfc822(raw) if raw else None
        title = first_text(item, "title")
        label = title or link or guid or "(untitled item)"
        if raw and d is None:
            info.problems.append(("blog.feed.bad-date", "error",
                                  f"item {label!r}: pubDate {raw!r} is not an RFC 822 date"))
        if link and not link.lower().startswith(("http://", "https://")):
            info.problems.append(("blog.feed.item-link-relative", "error", (
                f"item {label!r}: link {link!r} is not an absolute URL; "
                "feed readers cannot resolve it")))
        info.entries.append(FeedEntry(link, guid, title, raw, d))
    return info


def _atom(root: ET.Element, rel: str) -> FeedInfo:
    info = FeedInfo(rel, "atom")
    for req in ("id", "title", "updated"):
        if not first_text(root, req):
            info.problems.append(("blog.feed.channel-field-missing", "error",
                                  f"Atom <feed> has no <{req}> (required by RFC 4287)"))
    for link in children(root, "link"):
        if link.get("rel", "alternate") == "alternate" and link.get("href"):
            info.channel_link = link.get("href")
            break
    for entry in children(root, "entry"):
        title = first_text(entry, "title")
        link = None
        for ln in children(entry, "link"):
            if ln.get("rel", "alternate") == "alternate" and ln.get("href"):
                link = ln.get("href")
                break
        guid = first_text(entry, "id")
        label = title or link or guid or "(untitled entry)"
        for req in ("id", "title", "updated"):
            if not first_text(entry, req):
                info.problems.append((
                    "blog.feed.entry-id-missing" if req == "id" else "blog.feed.entry-field-missing",
                    "error", f"entry {label!r} has no <{req}> (required by RFC 4287)"))
        raw = first_text(entry, "updated")
        d = parse_rfc3339(raw) if raw else None
        if raw and d is None:
            info.problems.append(("blog.feed.bad-date", "error",
                                  f"entry {label!r}: updated {raw!r} is not an RFC 3339 date"))
        pub_raw = first_text(entry, "published")
        pub = parse_rfc3339(pub_raw) if pub_raw else None
        if link and not link.lower().startswith(("http://", "https://")):
            info.problems.append(("blog.feed.item-link-relative", "error",
                                  f"entry {label!r}: link {link!r} is not an absolute URL"))
        info.entries.append(FeedEntry(link, guid, title, raw, d, pub))
    return info


def parse_sitemap(path: Path) -> tuple[list[tuple[str, date | None, str | None]] | None,
                                       tuple[str, str] | None]:
    """[(loc, lastmod date, lastmod raw)] for a <urlset>; (None, problem) otherwise."""
    res = read_xml(path)
    if res.root is None:
        return None, (res.problem or "malformed", res.detail)
    if local(res.root.tag) != "urlset":
        return [], None            # a sitemap index: nothing to compare here
    out = []
    for url in children(res.root, "url"):
        loc = first_text(url, "loc")
        if not loc:
            continue
        raw = first_text(url, "lastmod")
        out.append((loc, parse_rfc3339(raw) if raw else None, raw))
    return out, None
