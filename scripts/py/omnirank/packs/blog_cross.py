"""Blog pack checks that look across posts and files: dates, links, clusters, archives,
feeds, sitemap, pagination, refresh and Search Console data. Called from ``blog.run_blog``."""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from datetime import date
from pathlib import Path
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup

from ..aeo.extract import parse_date
from . import feeds as feedmod
from .blog import (
    MAX_FILE_BYTES,
    MAX_SUGGESTIONS_PER_POST,
    NO_WORD_BOUNDARY_LANGS,
    THIN_ARCHIVE_POSTS,
    WPM,
    _nfc,
    _pick,
    _rel,
    parse_iso_date,
)
from .mdscan import hidden_line_numbers, html_tags, strip_inline_code
from .model import ADVICE, ERROR, WARNING

UPDATED_MARKERS = ("last updated", "last modified", "updated on", "modified on", "updated",
                   "revised")
PUBLISHED_MARKERS = ("published on", "published", "posted on", "posted")
ARTICLE_TYPES = {"article", "blogposting", "newsarticle", "techarticle", "scholarlyarticle"}
MAX_LD_BYTES = 200_000


def _seg(url_or_path: str) -> str:
    path = urlsplit(url_or_path).path if "://" in url_or_path else url_or_path.split("#")[0].split("?")[0]
    parts = [unquote(x) for x in path.split("/") if x]
    while parts and parts[-1].lower() in ("index", "index.html", "index.htm", "index.md"):
        parts.pop()
    if not parts:
        return ""
    last = parts[-1]
    for ext in (".html", ".htm", ".md", ".mdx", ".markdown"):
        if last.lower().endswith(ext):
            last = last[: -len(ext)]
    return _nfc(last)


def _host(url: str) -> str | None:
    try:
        h = urlsplit(url).netloc.lower()
    except ValueError:
        return None
    return h or None


def _visible_dates(lines, hidden) -> list[tuple[str, date, int, str]]:
    out = []
    for ln in lines:
        if ln.no in hidden:
            continue
        text = strip_inline_code(ln.text).strip().lstrip(">-* ").replace("**", "").replace("__", "")
        low = text.casefold()
        for kind, markers in (("updated", UPDATED_MARKERS), ("published", PUBLISHED_MARKERS)):
            hit = next((m for m in markers if low.startswith(m)), None)
            if hit:
                rest = text[len(hit):].lstrip(" :–—-\t")
                d = parse_date(rest[:60], at_start=True)
                if d:
                    out.append((kind, d, ln.no, text[:60]))
                break
    return out


def _ld_dates(text: str) -> list[tuple[str, date]]:
    out: list[tuple[str, date]] = []
    low = text.lower()
    for off, attrs, raw in html_tags(text, "script"):
        if "ld+json" not in attrs.get("type", "").lower():
            continue
        start = off + len(raw)
        end = low.find("</script", start, start + MAX_LD_BYTES)
        if end == -1:
            continue
        try:
            data = json.loads(text[start:end])
        except (ValueError, RecursionError):
            continue
        stack = [data]
        budget = 2000
        while stack and budget:
            budget -= 1
            node = stack.pop()
            if isinstance(node, list):
                stack.extend(node[:200])
            elif isinstance(node, dict):
                types = node.get("@type")
                types = [types] if isinstance(types, str) else (types if isinstance(types, list) else [])
                if any(isinstance(t, str) and t.lower() in ARTICLE_TYPES for t in types):
                    for key in ("datePublished", "dateModified"):
                        v = node.get(key)
                        d = parse_iso_date(v) or (parse_iso_date(v[:10]) if isinstance(v, str) else None)
                        if d:
                            out.append((key, d))
                graph = node.get("@graph")
                if isinstance(graph, list):
                    stack.extend(graph[:200])
    return out


def cross_checks(run, html_files, xml_files, gsc_csv, gsc_prev_csv, use_git) -> None:
    rep = run.rep
    root = run.root
    valid = [p for p in run.posts if p.ok and not p.archive]
    published = [p for p in valid if not p.draft]
    archives = [p for p in run.posts if p.ok and p.archive]

    slug_index: dict[str, list] = {}
    stem_index: dict[str, list] = {}
    for p in valid:
        slug_index.setdefault(p.slug, []).append(p)
        stem_index.setdefault(p.stem, []).append(p)

    def lookup(seg: str):
        got = slug_index.get(seg) or stem_index.get(seg) or []
        return got[0] if len(got) == 1 else None

    # --- duplicate slugs
    for slug, group in sorted(slug_index.items()):
        if len(group) > 1:
            for p in group:
                others = ", ".join(q.path for q in group if q is not p)
                run.add("blog.slug.duplicate", ERROR,
                        f"slug {slug!r} is also used by {others}; two posts cannot share a URL",
                        "[guideline]", p.path)

    # --- own hosts, sitemap, feeds
    for p in valid:
        _, c = _pick(p.fm.data, "canonical")
        if isinstance(c, str) and (h := _host(c)):
            run.own_hosts.add(h)
    sitemap_entries: list[tuple[str, date | None, str, str]] = []
    feeds: list[feedmod.FeedInfo] = []
    for x in xml_files:
        rel = _rel(root, x)
        name = x.name.lower()
        if name.startswith("sitemap"):
            entries, problem = feedmod.parse_sitemap(x)
            if problem:
                if problem[0] == "unsafe":
                    run.add("blog.sitemap.unsafe-xml", ERROR, problem[1], "[standard]", rel)
                elif problem[0] != "not-a-feed":
                    run.add("blog.sitemap.unreadable", WARNING,
                            f"sitemap could not be read ({problem[0]}): {problem[1][:120]}",
                            "[standard]", rel)
                continue
            for loc, d, raw in entries or []:
                if (h := _host(loc)):
                    run.own_hosts.add(h)
                sitemap_entries.append((loc, d, raw or "", rel))
        elif name in feedmod.FEED_NAMES:
            info, problem = feedmod.parse_feed(x, rel)
            if problem:
                code, detail = problem
                if code == "unsafe":
                    run.add("blog.feed.unsafe-xml", ERROR, detail, "[standard]", rel)
                elif code in ("malformed", "too-large", "unreadable"):
                    run.add("blog.feed.unreadable", ERROR,
                            f"feed could not be read ({code}): {detail[:120]}", "[standard]", rel)
                continue
            feeds.append(info)
            if info.channel_link and (h := _host(info.channel_link)):
                run.own_hosts.add(h)
            for prob_id, sev, msg in info.problems:
                run.add(prob_id, sev, msg, "[standard]", rel)

    # --- posts summary
    for p in sorted(run.posts, key=lambda q: q.path):
        if p.archive:
            continue
        lang = None
        _, lv = _pick(p.fm.data, "language")
        if isinstance(lv, str):
            lang = lv.strip()
        rt = None
        if p.ok and not (lang and lang.lower().startswith(NO_WORD_BOUNDARY_LANGS)):
            rt = max(1, math.ceil(p.words / WPM))
        rep.posts.append({
            "path": p.path, "slug": p.slug if p.ok else None, "title": p.title,
            "language": lang, "words": p.words, "reading_time_minutes": rt,
            "tags": p.tags, "draft": p.draft, "status": "ok" if p.ok else "unparsed"})

    # --- date consistency
    sitemap_by_seg: dict[str, list] = {}
    for loc, d, raw, rel in sitemap_entries:
        sitemap_by_seg.setdefault(_seg(loc), []).append((loc, d, raw, rel))
    feed_by_post: dict[str, list] = {}
    for info in feeds:
        for e in info.entries:
            target = None
            for ref in (e.link, e.guid):
                if ref and (q := lookup(_seg(ref))):
                    target = q
                    break
            if target is None:
                continue
            feed_by_post.setdefault(target.path, []).append((info, e))
            if target.draft:
                run.add("blog.feed.draft-listed", WARNING,
                        f"draft post {target.slug!r} is listed in the feed", "[guideline]",
                        info.path)
    for p in valid:
        d_pub, d_upd = p.dates.get("date"), p.dates.get("updated")
        expected_mod = d_upd or d_pub
        mod_src = "updated" if d_upd else "date"
        hidden = hidden_line_numbers(p.lines)
        for kind, d, lineno, snippet in _visible_dates(p.lines, hidden):
            if kind == "updated" and d != d_upd:
                shown = d_upd.isoformat() if d_upd else "missing"
                run.add("blog.dates.visible-mismatch", WARNING,
                        f"visible {snippet!r} says {d.isoformat()} but frontmatter updated is "
                        f"{shown}", "[guideline]", p.path, lineno)
            elif kind == "published" and d_pub and d != d_pub:
                run.add("blog.dates.visible-mismatch", WARNING,
                        f"visible {snippet!r} says {d.isoformat()} but frontmatter date is "
                        f"{d_pub.isoformat()}", "[guideline]", p.path, lineno)
        joined = "\n".join(ln.text for ln in p.lines)
        for key, d in _ld_dates(joined):
            if key == "datePublished" and d_pub and d != d_pub:
                run.add("blog.dates.schema-mismatch", WARNING,
                        f"JSON-LD datePublished {d.isoformat()} differs from frontmatter date "
                        f"{d_pub.isoformat()}", "[guideline]", p.path)
            if key == "dateModified" and expected_mod and d != expected_mod:
                run.add("blog.dates.schema-mismatch", WARNING,
                        f"JSON-LD dateModified {d.isoformat()} differs from frontmatter "
                        f"{mod_src} {expected_mod.isoformat()}", "[guideline]", p.path)
        if p.draft:
            continue
        hits = sitemap_by_seg.get(p.slug) or sitemap_by_seg.get(p.stem) or []
        if len(hits) > 1:
            run.note(f"sitemap has {len(hits)} entries ending in '{p.slug}' (ambiguous); date "
                     f"comparison skipped for {p.path}")
        elif len(hits) == 1 and hits[0][1] and expected_mod and hits[0][1] != expected_mod:
            run.add("blog.dates.sitemap-mismatch", WARNING,
                    f"sitemap lastmod {hits[0][1].isoformat()} differs from frontmatter "
                    f"{mod_src} {expected_mod.isoformat()} ({hits[0][3]})", "[guideline]", p.path)
        for info, e in feed_by_post.get(p.path, []):
            if info.kind == "rss" and e.date and e.date not in (d_pub, d_upd) and (d_pub or d_upd):
                run.add("blog.dates.feed-mismatch", WARNING,
                        f"feed pubDate {e.date.isoformat()} matches neither frontmatter date "
                        f"({d_pub.isoformat() if d_pub else 'missing'}) nor updated "
                        f"({d_upd.isoformat() if d_upd else 'missing'}) ({info.path})",
                        "[guideline]", p.path)
            if info.kind == "atom":
                if e.date and e.date not in (d_pub, d_upd) and (d_pub or d_upd):
                    run.add("blog.dates.feed-mismatch", WARNING,
                            f"feed updated {e.date.isoformat()} matches neither frontmatter "
                            f"updated nor date ({info.path})", "[guideline]", p.path)
                if e.published and d_pub and e.published != d_pub:
                    run.add("blog.dates.feed-mismatch", WARNING,
                            f"feed published {e.published.isoformat()} differs from frontmatter "
                            f"date {d_pub.isoformat()} ({info.path})", "[guideline]", p.path)
    if feeds:
        matched = {path for path in feed_by_post}
        missing = [p for p in published if p.path not in matched]
        if missing and len(published) > 0:
            names = ", ".join(sorted(p.slug for p in missing)[:10])
            more = "" if len(missing) <= 10 else f" and {len(missing) - 10} more"
            run.add("blog.feed.missing-posts", ADVICE,
                    f"{len(missing)} published post(s) are not in any feed: {names}{more} "
                    "(feeds often list only recent posts; ignore if that is deliberate)",
                    "[guideline]", feeds[0].path)
    elif published and not any(
            f.id.startswith("blog.feed.") for f in rep.findings):
        run.add("blog.feed.none", ADVICE,
                "no RSS or Atom feed found in the project (rss.xml, feed.xml, atom.xml, "
                "index.xml); readers and aggregators need one to follow the blog",
                "[guideline]")

    # --- related, links, orphans
    known = {p.slug for p in valid} | {p.stem for p in valid}
    for p in valid:
        rel_val = p.fm.data.get("related")
        if isinstance(rel_val, list):
            for item in rel_val:
                if isinstance(item, str) and _nfc(item.strip()) not in known:
                    run.add("blog.related.unknown", WARNING,
                            f"related lists {item!r} but no post has that slug",
                            "[guideline]", p.path)

    inbound: Counter = Counter()
    for p in valid:
        for _lineno, ref in p.refs:
            target = ref.target.strip()
            if target.startswith(("mailto:", "tel:", "javascript:")):
                continue
            if "://" in target or target.startswith("//"):
                host = _host(target if "://" in target else "https:" + target)
                if host not in run.own_hosts:
                    continue
            q = lookup(_seg(target))
            if q is not None and q is not p:
                p.out_slugs.add(q.path)
                if not p.draft:
                    inbound[q.path] += 1
    if len(published) >= 2:
        for p in published:
            if inbound[p.path] == 0:
                run.add("blog.links.orphan", ADVICE,
                        "no other published post links to this one; internal links help "
                        "readers and crawlers find it", "[guideline]", p.path)
            if not p.out_slugs:
                run.add("blog.links.no-outbound", ADVICE,
                        "this post links to no other post", "[guideline]", p.path)

    # --- clusters and link suggestions
    def tkey(t: str) -> str:
        return _nfc(t).casefold().replace("_", "-").replace(" ", "-")

    by_tag: dict[str, list] = {}
    for p in published:
        for t in {tkey(t) for t in p.tags}:
            by_tag.setdefault(t, []).append(p)
    for tag, group in sorted(by_tag.items()):
        if len(group) < 2:
            continue
        pillars = [p for p in group if p.fm.data.get("pillar") is True
                   or p.fm.data.get("hub") is True]
        if pillars:
            hub = min(pillars, key=lambda p: p.path)
        else:
            hub = min(group, key=lambda p: (-inbound[p.path], -p.words, p.path))
        rep.clusters.append({"tag": tag, "posts": sorted(p.slug for p in group),
                             "hub": hub.slug,
                             "spokes": sorted(p.slug for p in group if p is not hub),
                             "hub_reason": "pillar/hub frontmatter" if pillars else
                             "most inbound internal links, then longest"})
    suggestions: list[dict] = []
    for a in published:
        shared_by_b: dict[str, tuple[object, list[str]]] = {}
        a_tags = {tkey(t) for t in a.tags}
        for t in a_tags:
            for b in by_tag.get(t, []):
                if b is not a and b.path not in a.out_slugs:
                    shared_by_b.setdefault(b.path, (b, []))[1].append(t)
        ranked = sorted(shared_by_b.values(), key=lambda bt: (-len(bt[1]), bt[0].slug))
        text = " ".join(strip_inline_code(ln.text) for ln in a.lines)
        link_free = _strip_links(text)
        for b, tags in ranked[:MAX_SUGGESTIONS_PER_POST]:
            anchor = None
            if b.title and 4 <= len(b.title) <= 200:
                m = re.search(re.escape(b.title), link_free[:200_000], re.IGNORECASE)
                if m:
                    anchor = m.group(0)
            suggestions.append({"from": a.slug, "to": b.slug, "from_path": a.path,
                                "to_path": b.path, "via_tags": sorted(tags), "anchor": anchor,
                                "evidence": "[guideline]"})
    rep.link_suggestions = suggestions[:2000]

    # --- tags: spelling variants and thin archives
    spellings: dict[str, Counter] = {}
    first_user: dict[str, dict[str, str]] = {}
    for p in sorted(published, key=lambda q: q.path):
        for t in p.tags:
            spellings.setdefault(tkey(t), Counter())[t] += 1
            first_user.setdefault(tkey(t), {}).setdefault(t, p.path)
    for key, counter in sorted(spellings.items()):
        if len(counter) > 1:
            majority = counter.most_common(1)[0][0]
            minority = sorted(s for s in counter if s != majority)
            run.add("blog.tags.case-variants", WARNING,
                    "tag spelled more than one way: " + ", ".join(
                        f"{s!r} ({n})" for s, n in counter.most_common())
                    + "; each spelling can get its own archive page and split the cluster",
                    "[guideline]", first_user[key][minority[0]])
    tag_counts = {k: len(v) for k, v in by_tag.items()}

    def is_noindex(fm_data: dict) -> bool:
        robots = fm_data.get("robots")
        return (fm_data.get("noindex") is True or fm_data.get("index") is False
                or (isinstance(robots, str) and "noindex" in robots.lower()))

    for a in archives:
        key = tkey(str(a.fm.data.get("tag") or a.fm.data.get("slug") or a.stem))
        n = tag_counts.get(key, 0)
        if n < THIN_ARCHIVE_POSTS and not is_noindex(a.fm.data):
            run.add("blog.tags.thin-archive-indexable", WARNING,
                    f"archive for {key!r} lists {n} post(s) (fewer than {THIN_ARCHIVE_POSTS}) "
                    "and is indexable; thin archives add near-empty pages. Mark it noindex "
                    "or merge the tag", "[guideline]", a.path)

    # --- html: tag archives and pagination
    for h in html_files:
        rel = _rel(root, h)
        parts = Path(rel).parts
        try:
            if h.stat().st_size > MAX_FILE_BYTES:
                continue
            soup = BeautifulSoup(h.read_bytes().decode("utf-8", "replace"), "html.parser")
        except OSError:
            continue
        lowparts = [x.lower() for x in parts[:-1]]
        # pagination: .../page/N/index.html
        for i, part in enumerate(lowparts[:-1]):
            if part == "page" and lowparts[i + 1].isdigit() and int(lowparts[i + 1]) >= 2:
                n = lowparts[i + 1]
                canon = next((t.get("href") for t in soup.find_all("link")
                              if "canonical" in (t.get("rel") or []) and t.get("href")), None)
                if canon:
                    cpath = urlsplit(canon).path
                    if cpath.rstrip("/").endswith(f"/page/{n}"):
                        break
                    dirpath = "/" + "/".join(parts[:-1])
                    if dirpath.endswith(cpath.rstrip("/") + f"/page/{n}"):
                        run.add("blog.pagination.canonical-to-first", ERROR,
                                f"page {n} of a paginated list has canonical {canon!r}, the "
                                "first page; Google treats paginated pages as separate pages "
                                "and may drop the items that only appear here. Use a "
                                "self-referencing canonical", "[guideline]", rel)
                    else:
                        run.add("blog.pagination.canonical-not-self", WARNING,
                                f"page {n} canonical is {canon!r}, not the page itself",
                                "[guideline]", rel)
                break
        # tag/category HTML archives
        for i, part in enumerate(lowparts):
            if part in ("tag", "tags", "category", "categories") and i + 1 < len(parts) - 1:
                key = tkey(parts[i + 1])
                robots = next((m.get("content", "") for m in soup.find_all("meta")
                               if (m.get("name") or "").lower() == "robots"), "")
                targets = {q.path for a in soup.find_all("a", href=True)
                           if (q := lookup(_seg(a["href"]))) and not q.draft}
                if len(targets) < THIN_ARCHIVE_POSTS and "noindex" not in robots.lower():
                    run.add("blog.tags.thin-archive-indexable", WARNING,
                            f"archive for {key!r} links {len(targets)} post(s) (fewer than "
                            f"{THIN_ARCHIVE_POSTS}) and is indexable; mark it noindex or "
                            "merge the tag", "[guideline]", rel)
                break

    # --- refresh and Search Console
    from .refresh import check_refresh
    check_refresh(run, valid, use_git)
    if gsc_csv or gsc_prev_csv:
        from .gsc import analyse_gsc
        rep.gsc = analyse_gsc(run, valid, gsc_csv, gsc_prev_csv)
    else:
        run.note("cannibalization and content-decay checks need a Search Console export "
                 "(--gsc-csv); none was given, so they were not run")


def _strip_links(text: str) -> str:
    """Remove ``[label](target)`` spans so a suggested anchor never sits inside a link."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        if text[i] == "[":
            close = text.find("](", i, i + 500)
            end = text.find(")", close, close + 800) if close != -1 else -1
            if close != -1 and end != -1:
                out.append(" ")
                i = end + 1
                continue
        out.append(text[i])
        i += 1
    return "".join(out)
