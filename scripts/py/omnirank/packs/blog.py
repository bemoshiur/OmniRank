"""Blog pack (spec section 8). Read-only: reads a content directory, writes nothing.

What it checks, and the honest limits of each check, are in docs/blog-pack.md. The rules
that shape every check here:

* Nothing is defaulted. A missing author, date or description is reported; it is never
  filled from a file's mtime, a git date, the directory name or the first paragraph.
* Hidden content (HTML comments, fenced code, elements hidden from readers) is never
  evidence for a visible date or a link.
* A check that cannot be decided from the files (ambiguous sitemap match, no git) says so
  in ``notes`` instead of guessing.
"""
from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

from ..clock import today as clock_today
from . import feeds as feedmod
from .frontmatter import Frontmatter, split
from .mdscan import (
    Line,
    explicit_anchor_ids,
    headings,
    hidden_line_numbers,
    html_tags,
    inline_refs,
    prose_lines,
    strip_inline_code,
    word_count,
)
from .model import ADVICE, ERROR, WARNING, PackError, PackFinding

MD_SUFFIXES = {".md", ".mdx", ".markdown"}
SKIP_DIRS = {"node_modules", ".git", ".omnirank", "dist", "build", "out", "_site", ".next",
             ".astro", ".nuxt", ".svelte-kit", "vendor", "venv", ".venv", "__pycache__",
             "target", "coverage"}
SKIP_STEMS = {"readme", "changelog", "license", "licence", "contributing", "code_of_conduct",
              "agents", "claude", "gemini", "security", "notice", "authors", "history"}
ARCHIVE_DIRS = {"tags", "tag", "categories", "category"}
ARCHIVE_TYPES = {"tag", "category", "archive", "taxonomy"}
MAX_FILE_BYTES = 2_000_000
MAX_FILES = 20_000
MAX_DEPTH = 12
WPM = 200
THIN_ARCHIVE_POSTS = 3
TOC_MIN_WORDS = 1200
TOC_MIN_HEADINGS = 5
MAX_SUGGESTIONS_PER_POST = 5
NO_WORD_BOUNDARY_LANGS = ("zh", "ja", "ko", "th", "lo", "km", "my")
IMAGE_DIRS = ("", "public", "static", "assets", "src", "src/assets", "content", "app", "web")

ALIASES = {
    "title": ("title",),
    "description": ("description", "summary", "excerpt"),
    "date": ("date", "datePublished", "published", "pubDate", "publishDate"),
    "updated": ("updated", "dateModified", "lastmod", "modified", "last_modified_at"),
    "author": ("author", "authors"),
    "tags": ("tags", "keywords"),
    "canonical": ("canonical", "canonicalUrl", "canonical_url"),
    "image": ("image", "cover", "featured_image", "thumbnail", "og_image"),
    "language": ("language", "lang"),
    "slug": ("slug",),
}
TOC_HEADINGS = {"table of contents", "contents", "toc", "on this page", "in this article",
                "সূচিপত্র"}
GENERIC_ALTS = {"image", "img", "photo", "picture", "pic", "screenshot", "graphic",
                "untitled", "image of", "photo of", "picture of", "banner", "thumbnail"}
FILENAME_PREFIXES = ("img", "dsc", "dscn", "pxl", "mvimg", "image", "photo", "picture",
                     "untitled", "unnamed", "capture", "scan", "screenshot", "screen shot",
                     "snapshot")
FATAL_FM = {"fm-unterminated", "fm-binary", "fm-too-large", "fm-toml-unsupported",
            "fm-too-deep"}


@dataclass
class _Post:
    path: str
    abs: Path
    fm: Frontmatter
    lines: list[Line] = field(default_factory=list)
    slug: str = ""
    stem: str = ""
    title: str | None = None
    draft: bool = False
    ok: bool = False
    archive: bool = False
    words: int = 0
    tags: list[str] = field(default_factory=list)
    heads: list = field(default_factory=list)
    refs: list = field(default_factory=list)       # (line_no, Ref)
    out_slugs: set[str] = field(default_factory=set)
    dates: dict = field(default_factory=dict)
    raw: str = ""


@dataclass
class BlogReport:
    root: str
    findings: list[PackFinding] = field(default_factory=list)
    posts: list[dict] = field(default_factory=list)
    clusters: list[dict] = field(default_factory=list)
    link_suggestions: list[dict] = field(default_factory=list)
    gsc: dict | None = None
    notes: list[str] = field(default_factory=list)
    assumptions: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "root": self.root, "writes": False,
            "findings": [f.to_dict() for f in self.findings],
            "posts": self.posts, "clusters": self.clusters,
            "linkSuggestions": self.link_suggestions, "gsc": self.gsc,
            "notes": self.notes, "assumptions": self.assumptions,
        }


# --- small helpers ---------------------------------------------------------------------


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _pick(data: dict, field_name: str):
    for key in ALIASES[field_name]:
        if key in data and data[key] is not None:
            return key, data[key]
    return None, None


def parse_iso_date(value) -> date | None:
    """A real calendar date in extended ISO 8601 (YYYY-MM-DD[Thh:mm[:ss][zone]]), else None."""
    if not isinstance(value, str):
        return None
    s = value.strip()
    if len(s) < 10 or len(s) > 40 or s[4] != "-" or s[7] != "-":
        return None
    if len(s) > 10 and s[10] not in "T ":
        return None
    try:
        if len(s) == 10:
            return date.fromisoformat(s)
        return datetime.fromisoformat(s).date()
    except ValueError:
        return None


def _key_line(text: str, key: str) -> int | None:
    lines = text.removeprefix("﻿").split("\n", 600)
    for idx, ln in enumerate(lines[:600]):
        if ln.startswith((key + ":", f'"{key}":')):
            return idx + 1
    return None


def _as_text(value) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _is_absolute_url(value) -> bool:
    if not isinstance(value, str) or len(value) > 2000:
        return False
    parts = urlsplit(value.strip())
    return parts.scheme in ("http", "https") and bool(parts.netloc)


_LANG_OK = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,4}")


def _language_ok(value) -> bool:
    return isinstance(value, str) and len(value) <= 35 and bool(_LANG_OK.fullmatch(value.strip()))


# --- discovery ----------------------------------------------------------------------------


def _walk(root: Path, notes: list[str]):
    md, html, xmls = [], [], []
    seen = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        rel_depth = len(Path(dirpath).relative_to(root).parts)
        dirnames[:] = sorted(d for d in dirnames
                             if d not in SKIP_DIRS and not d.startswith(".")
                             and rel_depth < MAX_DEPTH)
        for name in sorted(filenames):
            seen += 1
            if seen > MAX_FILES:
                notes.append(f"scan stopped after {MAX_FILES} files; the rest was not read")
                return md, html, xmls
            p = Path(dirpath) / name
            if p.is_symlink():
                continue
            suffix = p.suffix.lower()
            if suffix in MD_SUFFIXES:
                if p.stem.lower() in SKIP_STEMS:
                    continue
                md.append(p)
            elif suffix in (".html", ".htm"):
                html.append(p)
            elif suffix == ".xml" or name.lower() in feedmod.FEED_NAMES:
                xmls.append(p)
    return md, html, xmls


def _rel(root: Path, p: Path) -> str:
    return p.relative_to(root).as_posix()


# --- the pack ------------------------------------------------------------------------------


class _Run:
    def __init__(self, root: Path, today: date):
        self.root = root
        self.today = today
        self.rep = BlogReport(str(root))
        self.rep.assumptions = {
            "reading_time_wpm": WPM, "thin_archive_posts": THIN_ARCHIVE_POSTS,
            "toc_min_words": TOC_MIN_WORDS, "toc_min_headings": TOC_MIN_HEADINGS,
            "dates_compared_as": "calendar date as written (no time zone conversion)",
            "images": "markdown and <img> in prose; fenced code and HTML comments are skipped",
        }
        self.posts: list[_Post] = []
        self.own_hosts: set[str] = set()

    # -- reporting
    def add(self, id_, severity, message, evidence, path=None, line=None):
        self.rep.findings.append(PackFinding(id_, severity, message, evidence, path, line))

    def note(self, text):
        self.rep.notes.append(text)

    # -- loading
    def load_posts(self, md_files):
        for p in md_files:
            rel = _rel(self.root, p)
            try:
                size = p.stat().st_size
            except OSError:
                continue
            if size > MAX_FILE_BYTES:
                self.add("blog.file.too-large", WARNING,
                         f"{size} bytes is over the {MAX_FILE_BYTES} byte limit; file not read",
                         "[guideline]", rel)
                continue
            try:
                text = p.read_bytes().decode("utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                self.add("blog.file.unreadable", ERROR,
                         f"cannot read as UTF-8 text: {exc.__class__.__name__}",
                         "[guideline]", rel)
                continue
            fm = split(text)
            post = _Post(rel, p, fm, raw=text)
            parts = Path(rel).parts
            post.archive = (_as_text(fm.data.get("type")) or "").lower() in ARCHIVE_TYPES \
                or any(part.lower() in ARCHIVE_DIRS for part in parts[:-1])
            stem = _nfc(p.stem if p.stem.lower() not in ("index", "_index") else p.parent.name)
            post.stem = stem
            fatal = any(i.code in FATAL_FM for i in fm.issues)
            for issue in fm.issues:
                sev = ERROR if issue.code in FATAL_FM else WARNING
                self.add(f"blog.fm.{issue.code[3:]}", sev, issue.message, "[guideline]", rel,
                         issue.line)
            post.ok = not fatal and (fm.present or post.archive)
            if not fm.present and not post.archive:
                self.add("blog.fm.missing", WARNING,
                         "no frontmatter block; the post has no title, description, date or "
                         "author for the checks (and none is invented)", "[guideline]", rel, 1)
            data = fm.data if post.ok else {}
            _, slug = _pick(data, "slug")
            post.slug = _nfc(slug.strip()) if isinstance(slug, str) and slug.strip() else stem
            _, t = _pick(data, "title")
            post.title = _as_text(t)
            post.draft = data.get("draft") is True or str(data.get("draft")).lower() == "true"
            _, tg = _pick(data, "tags")
            if isinstance(tg, list):
                post.tags = [t.strip() for t in tg if isinstance(t, str) and t.strip()]
            body_lines, _unclosed = prose_lines(fm.body, fm.body_line) if post.ok else ([], False)
            post.lines = body_lines
            post.words = word_count(body_lines)
            self.posts.append(post)

    # -- per-post validation ---------------------------------------------------------------
    def validate_post(self, p: _Post):
        if not p.ok or p.archive:
            return
        data, text_path = p.fm.data, p.path
        raw = p.raw

        def line_for(key):
            return _key_line(raw, key) or 1

        # required-ish fields: reported, never defaulted
        if not p.title:
            self.add("blog.field.title-missing", WARNING,
                     "no title in frontmatter (not defaulted from the heading or filename)",
                     "[guideline]", text_path, 1)
        if not _as_text(_pick(data, "description")[1]):
            self.add("blog.field.description-missing", WARNING,
                     "no description in frontmatter (not defaulted from the first paragraph)",
                     "[guideline]", text_path, 1)
        dkey, dval = _pick(data, "date")
        if dval is None:
            self.add("blog.field.date-missing", WARNING,
                     "no publish date in frontmatter; file mtime and git dates are never used "
                     "as a substitute", "[guideline]", text_path, 1)
        aval = _pick(data, "author")[1]
        has_author = bool(_as_text(aval)) or (isinstance(aval, dict) and _as_text(aval.get("name"))) \
            or (isinstance(aval, list) and any(_as_text(x) or (isinstance(x, dict) and _as_text(x.get("name")))
                                               for x in aval))
        if not has_author:
            self.add("blog.field.author-missing", WARNING,
                     "no author in frontmatter; an author is never defaulted (not from the "
                     "site, the git committer or the filename)", "[guideline]", text_path, 1)
        tkey, tval = _pick(data, "tags")
        if tval is not None and not (isinstance(tval, list)
                                     and all(isinstance(t, str) for t in tval)):
            self.add("blog.field.tags-type", WARNING,
                     f"{tkey} must be a list of strings, got {type(tval).__name__}",
                     "[guideline]", text_path, line_for(tkey))
        ckey, cval = _pick(data, "canonical")
        if cval is not None and not _is_absolute_url(cval):
            self.add("blog.field.canonical-url", WARNING,
                     f"{ckey} {str(cval)[:80]!r} is not an absolute http(s) URL",
                     "[standard]", text_path, line_for(ckey))
        lkey, lval = _pick(data, "language")
        if lval is not None and not _language_ok(lval):
            self.add("blog.field.language-code", WARNING,
                     f"{lkey} {str(lval)[:40]!r} is not a language tag such as 'en' or 'bn'",
                     "[standard]", text_path, line_for(lkey))
        skey, sval = _pick(data, "slug")
        if sval is not None:
            bad = not isinstance(sval, str) or not sval.strip() or any(
                c.isspace() or c in '?#&%<>"\\' or ("A" <= c <= "Z") for c in sval)
            if bad:
                self.add("blog.field.slug-format", WARNING,
                         f"slug {str(sval)[:60]!r} contains whitespace, upper-case ASCII or "
                         "URL-reserved characters", "[guideline]", text_path, line_for(skey))
        # dates
        dates: dict[str, date | None] = {}
        for fname, key, val in (("date", dkey, dval), ("updated", *_pick(data, "updated"))):
            if val is None:
                dates[fname] = None
                continue
            parsed = parse_iso_date(val)
            dates[fname] = parsed
            if parsed is None:
                self.add("blog.date.format", ERROR,
                         f"{key} {str(val)[:40]!r} is not an ISO 8601 date (YYYY-MM-DD) or a "
                         "real calendar date", "[standard]", text_path, line_for(key))
            elif parsed > self.today:
                self.add("blog.date.future", WARNING,
                         f"{key} {parsed.isoformat()} is after today ({self.today.isoformat()}); "
                         "keep scheduled posts as drafts until they are live",
                         "[guideline]", text_path, line_for(key))
        if dates.get("date") and dates.get("updated") and dates["updated"] < dates["date"]:
            self.add("blog.date.updated-before-published", ERROR,
                     f"updated {dates['updated'].isoformat()} is earlier than the publish date "
                     f"{dates['date'].isoformat()}", "[guideline]", text_path,
                     line_for(_pick(data, "updated")[0]))
        p.dates = dates
        # image (frontmatter)
        ikey, ival = _pick(data, "image")
        if isinstance(ival, str) and ival.strip():
            self.check_image_target(p, ival.strip(), line_for(ikey), where="frontmatter image")
        self.check_body(p)

    def check_body(self, p: _Post):
        lines = p.lines
        hs = headings(lines)
        p.heads = hs
        text_all = "\n".join(ln.text for ln in lines)
        valid_ids = {h.anchor for h in hs} | explicit_anchor_ids(text_all)
        # duplicate heading anchors
        groups: dict[str, list] = {}
        for h in hs:
            if not h.custom and h.base:
                groups.setdefault(h.base, []).append(h)
        for base, items in groups.items():
            if len(items) > 1:
                self.add("blog.anchors.duplicate", ADVICE,
                         f"{len(items)} headings share the anchor {base!r} (lines "
                         f"{', '.join(str(i.line) for i in items)}); generators number the "
                         f"later ones ({base}-1, ...), so deep links to them depend on the "
                         "numbering scheme. Rename the headings for stable anchors",
                         "[guideline]", p.path, items[1].line)
        # TOC
        toc_fm = p.fm.data.get("toc")
        has_toc = bool(toc_fm) and str(toc_fm).lower() != "false"
        has_toc = has_toc or any(h.text.strip().lower() in TOC_HEADINGS for h in hs) \
            or "[toc]" in text_all.lower() or "{:toc}" in text_all.lower() \
            or "<!-- toc" in p.fm.body.lower()
        mid = [h for h in hs if h.level in (2, 3)]
        if p.words >= TOC_MIN_WORDS and len(mid) >= TOC_MIN_HEADINGS and not has_toc:
            self.add("blog.toc.missing", ADVICE,
                     f"{p.words} words and {len(mid)} h2/h3 headings but no table of contents "
                     "(many themes generate one; ignore this if yours does)",
                     "[guideline]", p.path, mid[0].line)
        hidden = hidden_line_numbers(lines)
        # links and images, line by line (so findings carry a line number)
        for ln in lines:
            if ln.no in hidden:
                continue
            for ref in inline_refs(ln.text):
                if ref.kind == "image":
                    self.check_image_ref(p, ln.no, ref.text, ref.target, None)
                else:
                    tgt = ref.target
                    if tgt.startswith("#"):
                        frag = _nfc(unquote(tgt[1:]))
                        if frag and frag not in {_nfc(v) for v in valid_ids}:
                            self.add("blog.anchors.broken", WARNING,
                                     f"link to #{frag} but no heading or id produces that "
                                     "anchor (generators differ in how they slugify; check "
                                     "your site's output)", "[guideline]", p.path, ln.no)
                    else:
                        p.refs.append((ln.no, ref))
            for _, attrs, raw in html_tags(strip_inline_code(ln.text), "img"):
                self.check_image_ref(p, ln.no, attrs.get("alt"), attrs.get("src", ""), attrs,
                                     raw_html=True)

    # -- images
    def resolve_local(self, base_dir: Path, target: str) -> Path | None | bool:
        """Path if found, False if not found, None if the target is not a local file."""
        t = target.split("#", 1)[0].split("?", 1)[0].strip()
        t = unquote(t)
        if not t or t.startswith(("http://", "https://", "//", "data:", "@", "~", "mailto:")) \
                or any(m in t for m in ("{{", "${", "<%", "{%")):
            return None
        rootp = self.root.resolve()
        cands: list[Path] = []
        if t.startswith("/"):
            cands += [self.root / d / t.lstrip("/") for d in IMAGE_DIRS]
        else:
            cands.append(base_dir / t)
            clean = t
            while clean.startswith(("./", "../")):
                clean = clean.split("/", 1)[1]
            cands += [self.root / d / clean for d in IMAGE_DIRS]
        for c in cands:
            try:
                rc = c.resolve()
                if rc.is_relative_to(rootp) and rc.is_file():
                    return rc
            except (OSError, ValueError, RuntimeError):
                continue
        return False

    def check_image_target(self, p: _Post, target: str, line: int, where: str):
        found = self.resolve_local(p.abs.parent, target)
        if found is False:
            self.add("blog.image.missing-file", ERROR,
                     f"{where} {target!r}: no such file under the project",
                     "[guideline]", p.path, line)
        stem = Path(unquote(target.split("?", 1)[0])).stem
        if stem and self.generic_filename(stem) and not target.startswith(("http://", "https://")):
            self.add("blog.image.filename", ADVICE,
                     f"{where} file name {Path(target).name!r} is camera/auto-generated; a "
                     "descriptive file name tells readers and crawlers what the image shows",
                     "[guideline]", p.path, line)

    @staticmethod
    def generic_filename(stem: str) -> bool:
        s = stem.casefold()
        if len(s) > 200:
            return False
        if len(s) >= 16 and all(c in "0123456789abcdef" for c in s):
            return True
        if len(s) >= 6 and s.isdigit():
            return True
        for pre in FILENAME_PREFIXES:
            if s.startswith(pre):
                rest = s[len(pre):]
                if pre in ("screenshot", "screen shot", "snapshot"):
                    return True
                if all(c.isdigit() or c in " _-()." for c in rest):
                    return True
        return False

    def check_image_ref(self, p: _Post, line: int, alt, src: str, attrs, raw_html=False):
        if not src:
            return
        found = self.resolve_local(p.abs.parent, src)
        if found is False:
            self.add("blog.image.missing-file", ERROR, f"image {src!r}: no such file under "
                     "the project", "[guideline]", p.path, line)
        name = Path(unquote(src.split("#", 1)[0].split("?", 1)[0])).name
        if raw_html:
            if alt is None:
                self.add("blog.image.no-alt", WARNING, f"<img src={src!r}> has no alt "
                         "attribute (use alt=\"\" only for purely decorative images)",
                         "[standard]", p.path, line)
            if attrs is not None and not (attrs.get("width") and attrs.get("height")):
                self.add("blog.image.no-dimensions", ADVICE,
                         f"<img src={src!r}> has no width and height; reserving the space "
                         "avoids layout shift while the image loads", "[guideline]", p.path, line)
        elif not (alt or "").strip():
            self.add("blog.image.no-alt", WARNING,
                     f"image {src!r} has empty alt text; describe it, or use "
                     "<img alt=\"\"> if it is decorative", "[standard]", p.path, line)
        if alt and alt.strip():
            a = alt.strip().casefold()
            stem = Path(name).stem.casefold()
            generic = a in GENERIC_ALTS or a == name.casefold() or a == stem or (
                a.rstrip("0123456789 _-") in GENERIC_ALTS and a != a.rstrip("0123456789 _-"))
            if generic:
                self.add("blog.image.generic-alt", ADVICE,
                         f"alt text {alt.strip()!r} on {src!r} does not describe the image",
                         "[guideline]", p.path, line)
        stem = Path(name).stem
        if stem and self.generic_filename(stem) and not src.startswith(("http://", "https://")):
            self.add("blog.image.filename", ADVICE,
                     f"image file name {name!r} is camera/auto-generated; a descriptive "
                     "file name tells readers and crawlers what the image shows",
                     "[guideline]", p.path, line)


def run_blog(root: str | Path, *, gsc_csv: str | Path | None = None,
             gsc_prev_csv: str | Path | None = None, today: date | None = None,
             use_git: bool = True) -> BlogReport:
    root = Path(root)
    if not root.is_dir():
        raise PackError(f"--root {root} is not a directory")
    try:
        run = _Run(root, today or clock_today())
    except ValueError as exc:
        raise PackError(str(exc)) from None
    md, html, xmls = _walk(root, run.rep.notes)
    run.load_posts(md)
    for p in run.posts:
        run.validate_post(p)
    from .blog_cross import cross_checks  # split for size; see blog_cross.py
    cross_checks(run, html, xmls, gsc_csv, gsc_prev_csv, use_git)
    run.rep.findings.sort(key=lambda f: (f.path or "", f.line or 0, f.id, f.message))
    return run.rep
