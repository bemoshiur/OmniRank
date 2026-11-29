"""Naver Search Advisor (spec 10.6): a guided checklist and an OFFLINE readiness report.

No official Naver API for site verification, sitemap or RSS submission was found (and
searchadvisor.naver.com could not be fetched from this environment on 2026-11-29), so this
module calls no Naver endpoint at all. It prints the console steps and inspects your own
files: sitemap validity and size, robots.txt rules for the Naver crawler tokens, feed
links and Korean-language signals.

It reports; it never advises blocking or allowing a crawler (that is the owner's choice) and
never says a site is verified, collected or indexed. Every finding carries an evidence tag
from the four OmniRank tags (``[standard]``, ``[guideline]``, ``[correlational]``,
``[experimental]``): OmniRank's own operating limits are ``[guideline]``, unproven signals
and the UNVERIFIED crawler token names are ``[experimental]``. Naver-specific facts are
UNVERIFIED (see constants.py).
"""
from __future__ import annotations

import io
import os
import time
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

from bs4 import BeautifulSoup
from lxml import etree

from ..packs import xmlsafe
from . import urlcheck
from .constants import (
    NAVER_CONSOLE,
    NAVER_CRAWLER_TOKENS,
    NAVER_META_NAME,
    SITEMAP_MAX_BYTES,
    SITEMAP_MAX_URLS,
    SITEMAP_SOURCE,
)
from .secrets import redact

SITEMAP_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"
MAX_ROBOTS_BYTES = 1_000_000
MAX_ELEMENTS = 2_000_000       # every element of one sitemap, whatever its name
TOKEN_EVIDENCE = "[experimental]"   # the token names are UNVERIFIED (third-party sources)
MAX_HTML_BYTES = 5_000_000
MAX_FILES = 5_000
MAX_SECONDS = 20.0
MAX_LIST = 50
SKIP_DIRS = frozenset({".git", ".hg", ".svn", ".omnirank", "node_modules", "__pycache__"})
SITEMAP_CANDIDATES = ("sitemap.xml", "public/sitemap.xml", "static/sitemap.xml",
                      "dist/sitemap.xml", "build/sitemap.xml", "_site/sitemap.xml")
ROBOTS_CANDIDATES = tuple(c.replace("sitemap.xml", "robots.txt") for c in SITEMAP_CANDIDATES)
FEED_CANDIDATES = ("rss.xml", "feed.xml", "atom.xml", "public/rss.xml", "public/feed.xml",
                   "public/atom.xml")
NOTE = ("Offline report from local files only. OmniRank does not call any Naver service, "
        "cannot tell whether Naver has verified, collected or indexed anything, and nothing "
        "here predicts ranking. Naver details marked UNVERIFIED could not be read from "
        "Naver's own pages.")


class NaverError(Exception):
    def __init__(self, message: str):
        super().__init__(redact(message))


def _finding(fid: str, severity: str, message: str, evidence: str, path: str | None = None,
             source: str | None = None) -> dict:
    out = {"id": fid, "severity": severity, "message": message, "evidence": evidence,
           "path": path}
    if source:
        out["source"] = source
    return out


# --- checklist --------------------------------------------------------------------------------

def checklist(site: str | None) -> dict:
    if site is None:
        base, host = "https://<your-host>", "<your-host>"
    else:
        try:
            base = urlcheck.site_origin(site)
        except urlcheck.UrlCheckError as exc:
            raise NaverError(str(exc)) from None
        host = urlsplit(base).netloc
    tokens = ", ".join(NAVER_CRAWLER_TOKENS)
    meta = f'    <meta name="{NAVER_META_NAME}" content="<code shown in the console>" />'
    steps = [
        {"id": "console", "title": "Open Naver Search Advisor and add the site",
         "unverified": True,
         "lines": [
             f"Console: {NAVER_CONSOLE} (sign in with a Naver account).",
             (f"Add {base} as a site. Add the exact address you serve; www and "
              "non-www are different sites."),
         ]},
        {"id": "verify", "title": "Verify ownership (the console issues the code)",
         "unverified": True,
         "lines": [
             ("Option A, HTML tag: copy the tag the console shows and place it inside "
              "<head> of the home page, in the served HTML source:"),
             meta,
             ("Option B, HTML file: download the file the console offers and upload it "
              "to the site root unchanged (its name comes from the console)."),
             ("Then press the verification button in the console. OmniRank cannot do "
              "this step and cannot tell whether it succeeded."),
         ]},
        {"id": "robots", "title": "Decide what robots.txt should say for Naver's crawler",
         "unverified": True,
         "lines": [
             (f"Crawler tokens to check: {tokens}. UNVERIFIED: these come from third-party "
              "crawler directories and general knowledge; Naver's own documentation could "
              "not be read, so confirm the names in the console help or your server logs."),
             ("Allowing or blocking is your decision. If you want pages to be found in "
              "Naver, the crawler must be able to fetch them; if you do not, blocking "
              "is legitimate. `omnirank connect naver check` reports what your "
              "robots.txt currently says."),
         ]},
        {"id": "sitemap", "title": "Submit the sitemap", "unverified": True,
         "lines": [
             (f"In the console's sitemap section submit {base}/sitemap.xml "
              "(or your sitemap index)."),
             (f"Keep each file within {SITEMAP_MAX_URLS:,} URLs and 50 MB uncompressed "
              f"(the sitemaps.org limits, {SITEMAP_SOURCE}; Naver's own limits were "
              "not read)."),
         ]},
        {"id": "rss", "title": "Submit an RSS/Atom feed (blogs and frequently updated sites)",
         "unverified": True,
         "lines": [
             (f"Publish a feed (for example {base}/rss.xml), link it from your pages "
              '(<link rel="alternate" type="application/rss+xml" href="...">) and '
              "submit it in the console's RSS section."),
             "The exact menu names are UNVERIFIED.",
         ]},
        {"id": "after", "title": "Check what Naver reports", "unverified": False,
         "lines": [
             ("Read collection and indexing status in the console itself. Submitting "
              "a sitemap or feed does not mean Naver will collect, index or rank the pages."),
         ]},
    ]
    return {
        "title": f"Naver Search Advisor checklist for {host}",
        "region_note": ("Naver matters mainly for sites with Korea-facing audiences "
                        "(Korean-language content, Korean users). For other audiences it "
                        "is optional."),
        "no_api": ("OmniRank found no official Naver API for site verification, sitemap or "
                   "RSS submission, so there is no `connect naver` command that sends "
                   "anything: the console does these steps."),
        "steps": steps,
        "sources": [NAVER_CONSOLE, SITEMAP_SOURCE],
        "note": NOTE,
    }


def format_checklist(c: dict) -> str:
    lines = [c["title"], "", c["region_note"], c["no_api"], ""]
    for i, step in enumerate(c["steps"], 1):
        tag = "  [UNVERIFIED: not read from Naver's pages]" if step["unverified"] else ""
        lines.append(f"{i}. {step['title']}{tag}")
        lines.extend(f"   {line}" for line in step["lines"])
        lines.append("")
    lines.append(c["note"])
    return "\n".join(lines)


# --- sitemap ----------------------------------------------------------------------------------

def _read_regular(path: Path, limit: int) -> bytes | str:
    """The file's bytes, or an error key: 'unreadable' / 'large'."""
    try:
        if path.is_symlink() or not path.is_file():
            return "unreadable"
        if path.stat().st_size > limit:
            return "large"
        return path.read_bytes()
    except OSError:
        return "unreadable"


def _local(tag: object) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def check_sitemap(path: str | Path) -> dict:
    path = Path(path)
    shown = path.name
    facts: dict = {"path": shown, "kind": None, "urls": None, "bytes": None, "hosts": [],
                   "hreflang": []}
    findings: list[dict] = []

    def done() -> dict:
        return {"facts": facts, "findings": findings}

    if path.suffix.lower() == ".gz" and path.is_file() and not path.is_symlink():
        findings.append(_finding("naver.sitemap.gzip", "info",
                                 "gzip sitemaps are not opened by this check; unpack it to "
                                 "check it (the limits apply to the uncompressed file)",
                                 "[standard]", shown, SITEMAP_SOURCE))
        return done()
    data = _read_regular(path, SITEMAP_MAX_BYTES)
    if data == "unreadable":
        findings.append(_finding("naver.sitemap.unreadable", "error",
                                 f"cannot read the sitemap {shown} (missing, not a regular "
                                 "file, or a symlink, which is not followed)",
                                 "[guideline]", shown))
        return done()
    if data == "large":
        findings.append(_finding("naver.sitemap.too-large", "error",
                                 f"the sitemap is larger than {SITEMAP_MAX_BYTES:,} bytes "
                                 "uncompressed; split it and use a sitemap index",
                                 "[standard]", shown, SITEMAP_SOURCE))
        return done()
    assert isinstance(data, bytes)
    facts["bytes"] = len(data)
    problem, detail = xmlsafe.check_untrusted(data)
    if problem == "unsafe":
        findings.append(_finding("naver.sitemap.doctype", "error",
                                 "the sitemap contains a DOCTYPE or ENTITY declaration; "
                                 "sitemaps do not need one and it is not parsed (entity "
                                 "expansion is refused)", "[standard]", shown,
                                 SITEMAP_SOURCE))
        return done()
    if problem:
        findings.append(_finding("naver.sitemap.unsupported-encoding", "error",
                                 f"the sitemap is {detail}", "[standard]", shown,
                                 SITEMAP_SOURCE))
        return done()
    started = time.monotonic()
    hosts: set[str] = set()
    langs: set[str] = set()
    depth = count = events = elements = 0
    try:
        for event, el in etree.iterparse(io.BytesIO(data), events=("start", "end"),
                                         resolve_entities=False, no_network=True,
                                         load_dtd=False, huge_tree=False):
            events += 1
            if events % 1000 == 0 and time.monotonic() - started > MAX_SECONDS:
                findings.append(_finding("naver.sitemap.time-budget", "warning",
                                         f"stopped after {MAX_SECONDS:.0f}s; the counts below "
                                         "are partial", "[guideline]", shown))
                break
            name = _local(el.tag)
            if event == "start":
                depth += 1
                elements += 1
                if elements > MAX_ELEMENTS:
                    findings.append(_finding("naver.sitemap.too-many-elements", "error",
                                             f"more than {MAX_ELEMENTS:,} XML elements; "
                                             "stopped (a real sitemap has a few per URL)",
                                             "[guideline]", shown))
                    break
                if depth == 1:
                    facts["kind"] = name
                    if name not in ("urlset", "sitemapindex"):
                        findings.append(_finding("naver.sitemap.not-a-sitemap", "error",
                                                 "the root element is not <urlset> or "
                                                 "<sitemapindex>", "[standard]", shown,
                                                 SITEMAP_SOURCE))
                        return done()
                    if not str(el.tag).startswith("{" + SITEMAP_NS + "}"):
                        findings.append(_finding("naver.sitemap.namespace", "warning",
                                                 f"the root element lacks the namespace "
                                                 f"{SITEMAP_NS}", "[standard]", shown,
                                                 SITEMAP_SOURCE))
                continue
            depth -= 1
            if name == "link" and el.get("hreflang") and len(langs) < MAX_LIST:
                langs.add(str(el.get("hreflang"))[:20])
            if depth == 2 and name == "loc" and len(hosts) < MAX_LIST:
                try:
                    host = urlsplit((el.text or "").strip()).hostname
                except ValueError:
                    host = None
                if host:
                    hosts.add(host.lower())
            if depth == 1 and name in ("url", "sitemap"):
                count += 1
            if depth >= 1:
                # release the element as soon as it ends, and every finished sibling before
                # it: otherwise the root keeps the whole document alive
                el.clear()
                parent = el.getparent()
                while parent is not None and el.getprevious() is not None:
                    del parent[0]
            if count > SITEMAP_MAX_URLS:
                break
    except etree.XMLSyntaxError as exc:
        line = getattr(exc, "lineno", None) or "?"
        findings.append(_finding("naver.sitemap.invalid-xml", "error",
                                 f"the sitemap is not well-formed XML (near line {line})",
                                 "[standard]", shown, SITEMAP_SOURCE))
        return done()
    facts["urls"] = count
    facts["hosts"] = sorted(hosts)
    facts["hreflang"] = sorted(langs)
    if count > SITEMAP_MAX_URLS:
        findings.append(_finding("naver.sitemap.too-many-urls", "error",
                                 f"more than {SITEMAP_MAX_URLS:,} entries in one file; split "
                                 "it and use a sitemap index", "[standard]", shown,
                                 SITEMAP_SOURCE))
    if len(hosts) > 1:
        findings.append(_finding("naver.sitemap.multiple-hosts", "info",
                                 f"URLs on {len(hosts)} different hosts ({', '.join(sorted(hosts)[:5])}"
                                 "); a sitemap normally lists the host of the site it is "
                                 "submitted for", "[standard]", shown, SITEMAP_SOURCE))
    return done()


# --- robots.txt -------------------------------------------------------------------------------

def check_robots(path: str | Path) -> dict:
    path = Path(path)
    shown = path.name
    facts: dict = {"path": shown, "tokens": [], "sitemaps": []}
    findings: list[dict] = []
    data = _read_regular(path, MAX_ROBOTS_BYTES)
    if data == "unreadable":
        findings.append(_finding("naver.robots.missing", "info",
                                 "no readable robots.txt: crawlers treat a missing robots.txt "
                                 "as allowing everything", "[standard]", shown))
        return {"facts": facts, "findings": findings}
    if data == "large":
        findings.append(_finding("naver.robots.too-large", "warning",
                                 f"robots.txt is larger than {MAX_ROBOTS_BYTES:,} bytes; not "
                                 "analysed here (crawlers may ignore the excess)",
                                 "[guideline]", shown))
        return {"facts": facts, "findings": findings}
    assert isinstance(data, bytes)
    rp = RobotFileParser()
    rp.parse(data.decode("utf-8", errors="replace").splitlines())
    rp.modified()
    explicit_agents = {ua.lower() for entry in rp.entries for ua in entry.useragents}
    has_star = any("*" in e.useragents for e in rp.entries) or rp.default_entry is not None
    blocked = []
    for token in NAVER_CRAWLER_TOKENS:
        explicit = token.lower() in explicit_agents
        rule = "explicit" if explicit else ("wildcard" if has_star else "none")
        allowed = bool(rp.can_fetch(token, "/"))
        facts["tokens"].append({"token": token, "allowed": allowed, "rule": rule,
                                "evidence": TOKEN_EVIDENCE, "token_verified": False})
        if not allowed:
            blocked.append(token)
    facts["sitemaps"] = [s[:500] for s in (rp.site_maps() or [])][:MAX_LIST]
    if blocked:
        findings.append(_finding(
            "naver.robots.blocks", "info",
            f"robots.txt currently blocks {', '.join(blocked)} from '/'. This reports what the "
            "file says for names that are UNVERIFIED as Naver's crawler tokens; it is not "
            "advice either way: check that it is intended.",
            TOKEN_EVIDENCE, shown))
    if not facts["sitemaps"]:
        findings.append(_finding("naver.robots.no-sitemap", "info",
                                 "robots.txt has no Sitemap: line (optional; the console "
                                 "submission is separate)", "[guideline]", shown))
    return {"facts": facts, "findings": findings}


# --- html signals -----------------------------------------------------------------------------

def _walk_html(root: Path, skipped: list[dict]):
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS
                             and not os.path.islink(os.path.join(dirpath, d)))
        for name in sorted(filenames):
            if name.lower().endswith((".html", ".htm")):
                full = Path(dirpath) / name
                if full.is_symlink():
                    skipped.append({"path": full.relative_to(root).as_posix(),
                                    "reason": "symlink (not followed)"})
                    continue
                yield full


def scan_html(root: str | Path, files: list[str | Path] | None = None) -> dict:
    root = Path(root)
    skipped: list[dict] = []
    findings: list[dict] = []
    langs: Counter = Counter()
    feeds: list[str] = []
    verif: list[str] = []
    hreflang_ko = False
    scanned = 0
    stop: str | None = None
    started = time.monotonic()
    paths = (Path(f) for f in files) if files else _walk_html(root, skipped)
    for full in paths:
        try:
            rel = full.relative_to(root).as_posix()
        except ValueError:
            rel = full.name
        if time.monotonic() - started > MAX_SECONDS:
            stop = f"the {MAX_SECONDS:.0f}-second budget was reached"
            break
        if scanned >= MAX_FILES:
            stop = f"the {MAX_FILES}-file limit was reached"
            break
        try:
            if full.is_symlink():
                skipped.append({"path": rel, "reason": "symlink (not followed)"})
                continue
            if full.stat().st_size > MAX_HTML_BYTES:
                skipped.append({"path": rel, "reason": f"larger than {MAX_HTML_BYTES} bytes"})
                continue
            html = full.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            skipped.append({"path": rel, "reason": f"unreadable: {exc.strerror or exc}"})
            continue
        scanned += 1
        soup = BeautifulSoup(html, "lxml")
        tag = soup.find("html")
        lang = tag.get("lang") if tag is not None else None
        if isinstance(lang, str) and lang.strip():
            langs[lang.strip().lower().split("-")[0][:10]] += 1
        for link in soup.find_all("link"):
            rels = [r.lower() for r in (link.get("rel") or [])]
            hl = link.get("hreflang")
            if isinstance(hl, str) and hl.strip().lower().startswith("ko"):
                hreflang_ko = True
            ltype = str(link.get("type") or "").lower()
            href = link.get("href")
            if ("alternate" in rels and ltype in ("application/rss+xml", "application/atom+xml")
                    and isinstance(href, str) and href not in feeds and len(feeds) < 20):
                feeds.append(href[:300])
        if soup.find("meta", attrs={"name": NAVER_META_NAME}) is not None:
            verif.append(rel)
    facts = {"files_scanned": scanned, "langs": dict(sorted(langs.items())),
             "lang_ko": "ko" in langs, "hreflang_ko": hreflang_ko, "feeds": feeds,
             "verification_meta_files": verif[:MAX_LIST]}
    if stop:
        findings.append(_finding("naver.scan.truncated", "warning",
                                 f"scan stopped: {stop}; {scanned} file(s) were read "
                                 "(use --file for specific pages)", "[guideline]"))
    if scanned:
        if not feeds:
            findings.append(_finding("naver.feed.none", "info",
                                     'no <link rel="alternate" type="application/rss+xml|'
                                     'atom+xml"> found in the pages scanned. A feed is '
                                     "optional; Naver's RSS submission is UNVERIFIED.",
                                     "[experimental]"))
        if not facts["lang_ko"] and not hreflang_ko:
            findings.append(_finding("naver.ko.none", "info",
                                     f'no lang="ko" or hreflang "ko" signal in {scanned} '
                                     "page(s). This only matters if the site targets Korea; "
                                     "OmniRank does not suggest adding one otherwise.",
                                     "[experimental]"))
    elif not stop:
        findings.append(_finding("naver.html.none", "info",
                                 "no HTML files were scanned (feed and language signals not "
                                 "checked)", "[guideline]"))
    return {"facts": facts, "findings": findings, "skipped": skipped}


# --- readiness --------------------------------------------------------------------------------

def _detect(root: Path, candidates: tuple[str, ...]) -> Path | None:
    try:
        base = root.resolve()
        for rel in candidates:
            p = root / rel
            if not p.is_symlink() and p.is_file() and p.resolve().is_relative_to(base):
                return p
    except OSError:
        return None
    return None


def _confined(root: Path, given: str | Path, what: str) -> None:
    """Refuse a path that is outside ``root`` or reaches it through a symlink (checked per
    component, without resolving first)."""
    base = Path(os.path.abspath(root))
    path = Path(os.path.abspath(given))
    try:
        rel = path.relative_to(base)
    except ValueError:
        raise NaverError(f"the {what} path {Path(given).name!r} is outside the project root; "
                         "refused (--confine)") from None
    cur = base
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            raise NaverError(f"the {what} path {Path(given).name!r} goes through a symlink "
                             f"({cur.name}); refused (--confine)")
    if not path.resolve().is_relative_to(base.resolve()):
        raise NaverError(f"the {what} path {Path(given).name!r} resolves outside the project "
                         "root; refused (--confine)")


def readiness(root: str | Path, *, sitemap: str | Path | None = None,
              robots: str | Path | None = None,
              files: list[str | Path] | None = None, confine: bool = False) -> dict:
    """Offline readiness report. By DEFAULT the explicit paths may be any local file (this
    is a local CLI). ``confine=True`` refuses any explicit path outside ``root`` or reached
    through a symlink; anything that exposes this to an untrusted caller (an MCP server)
    must pass it."""
    root = Path(root)
    if confine:
        for what, given in (("sitemap", sitemap), ("robots.txt", robots)):
            if given is not None:
                _confined(root, given, what)
        for f in files or []:
            _confined(root, f, "HTML file")
    for label, given in (("sitemap", sitemap), ("robots.txt", robots)):
        if given is not None and not Path(given).exists():
            raise NaverError(f"the {label} file {Path(given).name!r} does not exist")
    sm_path = Path(sitemap) if sitemap is not None else _detect(root, SITEMAP_CANDIDATES)
    rb_path = Path(robots) if robots is not None else _detect(root, ROBOTS_CANDIDATES)
    findings: list[dict] = []
    facts: dict = {"sitemap": None, "robots": None, "html": None, "feed_files": []}
    if sm_path is None:
        findings.append(_finding("naver.sitemap.missing", "warning",
                                 "no local sitemap.xml found (looked in the project root and "
                                 "common output folders). Generate one or pass --sitemap PATH.",
                                 "[guideline]", None, SITEMAP_SOURCE))
    else:
        res = check_sitemap(sm_path)
        facts["sitemap"], findings = res["facts"], findings + res["findings"]
    if rb_path is None:
        findings.append(_finding("naver.robots.missing", "info",
                                 "no local robots.txt found: crawlers treat a missing "
                                 "robots.txt as allowing everything", "[standard]"))
    else:
        res = check_robots(rb_path)
        facts["robots"], findings = res["facts"], findings + res["findings"]
    html = scan_html(root, files)
    facts["html"] = {**html["facts"], "skipped": html["skipped"]}
    feed_files = [c for c in FEED_CANDIDATES if (root / c).is_file()
                  and not (root / c).is_symlink()]
    facts["feed_files"] = feed_files
    sm_ko = any(h.lower().startswith("ko") for h in (facts["sitemap"] or {}).get("hreflang", []))
    facts["hreflang_ko"] = bool(sm_ko or html["facts"]["hreflang_ko"])
    for f in html["findings"]:
        if f["id"] == "naver.feed.none" and feed_files:
            continue
        if f["id"] == "naver.ko.none" and sm_ko:
            continue
        findings.append(f)
    return {"facts": facts, "findings": findings, "note": NOTE}
