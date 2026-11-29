"""Backlink import (spec B9): read a link export the owner already has, summarise it.

Supported inputs: a Search Console "Links" table, a Bing Webmaster Tools inbound-links
export, an Ahrefs Webmaster Tools backlinks export, or any CSV with a ``source`` column.
There is NO link index here and no network call: OmniRank only reads the file and counts
what is in it. Every number traces to a row of the export; nothing is estimated, scored or
filled in. A BYOK Ahrefs/Semrush API import is not built (see docs/backlinks.md).

The column names of the three vendor exports are UNVERIFIED: they come from the vendors'
documentation as remembered, not from a live export. An unrecognised header is a refusal
that names the headers found, never a guess. The CSV reader has the Search Console
loader's hardening (BOM / UTF-16, delimiter sniffing, field-size limit, row cap, strict
decoding).

Anchor-text classes and the "risky anchor" list are [experimental] heuristics for a person
to look at. They do not say a link is harmful and imply no action.
"""
from __future__ import annotations

import csv
import io
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from .gsc import FIELD_LIMIT, MAX_ROWS, _header_key, _int, _sniff, norm_page
from .model import PackError
from .textsafe import clean, open_regular, to_csv

FORMATS = ("auto", "gsc", "bing", "ahrefs-wmt", "csv")
EXPERIMENTAL = "[experimental]"

# Heuristic thresholds (documented in docs/backlinks.md; nothing here is a standard).
EXACT_MATCH_MIN_LINKS = 5        # an anchor needs at least this many links ...
EXACT_MATCH_MIN_ANCHORED = 10    # ... out of at least this many anchored links ...
EXACT_MATCH_SHARE = 0.30         # ... and at least this share of them
SITEWIDE_MIN_LINKS = 10          # same anchor, same domain, at least this many links
SPAM_TERMS = ("casino", "viagra", "cialis", "payday loan", "porn", "escort", "poker",
              "buy followers", "replica watches", "online pharmacy")
GENERIC_ANCHORS = frozenset({
    "click here", "here", "read more", "more", "this", "this site", "this page", "this link",
    "website", "web site", "link", "visit", "source", "learn more", "click", "homepage",
    "see more", "check it out", "visit website", "visit site",
    "এখানে", "এখানে ক্লিক করুন", "আরও পড়ুন", "ওয়েবসাইট",
})
# Second-level labels that make a two-letter country TLD a three-label registrable domain.
# An approximation of the public-suffix list, which the standard library does not ship.
SECOND_LEVELS = frozenset({"co", "com", "org", "net", "edu", "gov", "ac", "or", "ne", "go",
                           "gob", "mil", "nic", "sch", "ltd", "plc", "info", "biz", "pe", "re",
                           "web", "gv", "ed", "ad", "mod", "govt", "nom", "gen", "priv", "firm",
                           "ind", "res", "muni", "mobi", "name"})
# Hosting platforms that hand out subdomains to unrelated sites: one more label is kept.
# Neither list is the public-suffix list; both are heuristics (see docs/backlinks.md).
MULTI_TENANT = frozenset({"blogspot.com", "wordpress.com", "github.io", "gitlab.io",
                          "herokuapp.com", "vercel.app", "netlify.app", "pages.dev", "web.app",
                          "firebaseapp.com", "azurewebsites.net", "wixsite.com",
                          "myshopify.com", "substack.com", "tumblr.com"})
TOP_DEFAULT = 20
MAX_CSV_BYTES = 64 * 1024 * 1024

_BAD_HOST = re.compile(r"[\s!\"#$%&'()*+,;<=>?@\[\\\]^`{|}~/:]")
_NAKED = re.compile(r"(?:https?://)?[^\s/]+\.[^\s/.]{2,}(?:/\S*)?")
_TRUE = {"true", "1", "yes", "y", "t", "x"}
_FALSE = {"false", "0", "no", "n", "f", ""}

COLUMNS = {
    "ahrefs-wmt": {
        "source": {"referring page url", "referring page", "referring url"},
        "target": {"target url", "target page"},
        "anchor": {"anchor", "anchor text"},
        "nofollow": {"nofollow"}, "ugc": {"ugc"}, "sponsored": {"sponsored"},
        "need": ("source", "target"),
        "label": "'Referring page URL' and 'Target URL' (optional: 'Anchor', 'Nofollow', "
                 "'UGC', 'Sponsored')",
    },
    "bing": {
        "source": {"source url"}, "target": {"target url"},
        "anchor": {"anchor text", "anchor"},
        "need": ("source", "target"),
        "label": "'Source URL' and 'Target URL' (optional: 'Anchor Text')",
    },
    "csv": {
        "source": {"source", "source url", "referring url", "referring page",
                   "referring page url", "linking page", "linking url", "from",
                   "source domain", "referring domain", "domain", "linking site"},
        "target": {"target", "target url", "to", "destination", "link target", "target page"},
        "anchor": {"anchor", "anchor text", "link text", "text"},
        "rel": {"rel", "link type"},
        "nofollow": {"nofollow"}, "ugc": {"ugc"}, "sponsored": {"sponsored"},
        "need": ("source",),
        "label": "a 'source' column (optional: 'target', 'anchor', 'rel' or "
                 "'nofollow'/'ugc'/'sponsored')",
    },
}
GSC_TABLES = {
    "linking-sites": {"key": {"site", "top linking sites", "linking site", "linking sites"},
                      "count": {"linking pages", "links", "incoming links"}},
    "linked-pages": {"key": {"target page", "top linked pages", "linked page",
                             "top target pages", "target pages"},
                     "count": {"incoming links", "links", "external links", "linking pages"}},
    "anchors": {"key": {"linking text", "top linking text", "anchor text", "linking texts"},
                "count": {"links", "incoming links", "linking pages"}},
}
GSC_LABEL = ("one of: 'Site' + 'Linking pages' (top linking sites), 'Target page' + "
             "'Incoming links' (top linked pages), 'Linking text' + 'Links' (top linking text)")


class BacklinkError(PackError):
    """The export cannot be used; the message says what was needed and what was found."""


@dataclass(frozen=True)
class Link:
    domain: str | None
    page: str | None             # normalised source page (no scheme, no www), or None
    target: str | None
    anchor: str | None           # normalised anchor ("" = empty); None = column absent
    rel: frozenset | None        # None = the export has no rel information
    rel_unknown: bool
    weight: int


@dataclass
class ImportResult:
    path: str
    format: str
    kind: str                    # "links" or a GSC table kind
    links: list[Link] = field(default_factory=list)
    rows: int = 0
    duplicates: int = 0
    bad_rows: int = 0
    bad_sample: str = ""
    skipped_scheme: int = 0
    truncated: bool = False
    headers: list[str] = field(default_factory=list)
    has_rel: bool = False
    has_target: bool = False
    has_anchor: bool = False


# --- domains ------------------------------------------------------------------------------------


def registrable_domain(host: str) -> str:
    """The registrable domain, approximated. A leading ``www.`` is dropped; then the last two
    labels, three when a two-letter country TLD follows a common second-level label
    (co.uk, com.bd, pe.kr, co.id ...), and one extra label under a known multi-tenant hosting
    domain (x.blogspot.com). Not the public suffix list, so unlisted suffixes are treated as
    ordinary TLDs."""
    host = host.strip(".").casefold()
    if host.startswith("www.") and host.count(".") >= 2:
        host = host[4:]
    labels = host.split(".")
    if len(labels) <= 2 or all(lab.isdigit() for lab in labels):
        return host
    tld, sld = labels[-1], labels[-2]
    if len(tld) == 2 and tld.isascii() and sld in SECOND_LEVELS:
        return ".".join(labels[-3:])
    base = ".".join(labels[-2:])
    if base in MULTI_TENANT:
        return ".".join(labels[-3:])
    return base


def tld_of(domain: str) -> str:
    labels = domain.split(".")
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in SECOND_LEVELS:
        return ".".join(labels[-2:])
    return labels[-1]


_SCHEME = re.compile(r"([a-z][a-z0-9+.\-]*):", re.IGNORECASE)
SKIPPED = object()


def _unicode_host(host: str) -> str:
    out = []
    for label in host.split("."):
        if label.startswith("xn--"):
            try:
                label = label.encode("ascii").decode("idna")
            except (UnicodeError, ValueError):
                pass
        out.append(label)
    return ".".join(out)


def _parse_source(value: str):
    """(registrable domain, page key); ``SKIPPED`` for a non-http(s) scheme (javascript:,
    data:, mailto: ...); None when it is not a URL or host."""
    raw = clean(value, 2000)
    if not raw:
        return None
    m = _SCHEME.match(raw)
    if m and m.group(1).casefold() not in ("http", "https") \
            and not re.match(r"[^/:@\s]+:\d+(?:[/?#]|$)", raw):
        return SKIPPED
    try:
        parts = urlsplit(raw if "://" in raw or raw.startswith("//") else "//" + raw)
        host = _unicode_host((parts.hostname or "").casefold().strip("."))
    except ValueError:
        return None
    if not host or len(host) > 253 or _BAD_HOST.search(host):
        return None
    bare = host.removeprefix("www.")
    path = parts.path.rstrip("/")
    page = bare + path + (f"?{parts.query}" if parts.query else "")
    return registrable_domain(host), page


def norm_anchor(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", clean(text, 500)).casefold().split())


def _flag(text: str) -> bool | None:
    t = text.strip().casefold()
    if t in _TRUE:
        return True
    if t in _FALSE:
        return False
    return None


# --- reading ------------------------------------------------------------------------------------


def _roles(header: list[str], spec: dict) -> dict[str, int]:
    out: dict[str, int] = {}
    for i, h in enumerate(header):
        key = _header_key(h)
        for role, aliases in spec.items():
            if role in ("need", "label") or role in out:
                continue
            if key in aliases:
                out[role] = i
    return out


def _detect(header: list[str], fmt: str) -> tuple[str, str, dict[str, int]]:
    """(format, kind, column indexes) or a refusal that names the headers found."""
    found = ", ".join(repr(h.strip()) for h in header[:12])
    order = ("ahrefs-wmt", "bing", "gsc", "csv") if fmt == "auto" else (fmt,)
    for name in order:
        if name == "gsc":
            for kind, spec in GSC_TABLES.items():
                roles = _roles(header, {"key": spec["key"], "count": spec["count"]})
                if "key" in roles and "count" in roles:
                    return "gsc", kind, roles
            continue
        roles = _roles(header, COLUMNS[name])
        if all(n in roles for n in COLUMNS[name]["need"]):
            return name, "links", roles
    wanted = (GSC_LABEL if fmt == "gsc" else COLUMNS[fmt]["label"]) if fmt != "auto" else (
        "a recognisable Ahrefs Webmaster Tools, Bing, Search Console or generic CSV header")
    raise BacklinkError(f"cannot use this file as {fmt!r}: it needs {wanted}. "
                        f"Headers found: {found}. Column names for the vendor exports are "
                        "UNVERIFIED, so an unknown header is refused rather than guessed")


def import_links(path, fmt: str = "auto") -> ImportResult:
    if fmt not in FORMATS:
        raise BacklinkError(f"unknown --format {fmt!r}; choose one of {', '.join(FORMATS)}")
    path = Path(path)
    try:
        raw = open_regular(path, MAX_CSV_BYTES)
    except OSError as exc:
        raise BacklinkError(f"cannot open {path}: {exc.strerror or exc}") from exc
    old_limit = csv.field_size_limit(FIELD_LIMIT)
    try:
        with raw:
            head = raw.read(4)
            raw.seek(0)
            enc = "utf-16" if head[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
            text = io.TextIOWrapper(raw, encoding=enc, errors="strict", newline="")
            try:
                first = text.readline()
                text.seek(0)
                reader = csv.reader(text, delimiter=_sniff(first))
                header = next(reader, None)
                if not header or not any(h.strip() for h in header):
                    raise BacklinkError(f"{path} is empty")
                return _read(path, reader, header, fmt)
            except UnicodeDecodeError as exc:
                raise BacklinkError(f"{path} is not valid UTF-8 or UTF-16 text") from exc
            except csv.Error as exc:
                raise BacklinkError(f"{path} is not a readable CSV ({exc}); a field may "
                                    f"exceed {FIELD_LIMIT} characters") from exc
    finally:
        csv.field_size_limit(old_limit)


def _read(path: Path, reader, header: list[str], fmt: str) -> ImportResult:
    name, kind, cols = _detect(header, fmt)
    res = ImportResult(str(path), name, kind, headers=[h.strip() for h in header])
    ncols = len(header)
    has_rel = name != "gsc" and any(k in cols for k in ("rel", "nofollow", "ugc", "sponsored"))
    res.has_rel = has_rel
    res.has_target = "target" in cols
    res.has_anchor = "anchor" in cols
    seen: set = set()

    def bad(why: str) -> None:
        res.bad_rows += 1
        res.bad_sample = res.bad_sample or why

    for row in reader:
        if not row or all(not c.strip() for c in row):
            continue
        if res.rows >= MAX_ROWS:
            res.truncated = True
            break
        if len(row) < ncols:
            bad("a row has fewer columns than the header")
            continue
        if name == "gsc":
            weight = _int(row[cols["count"]])
            key = clean(row[cols["key"]], 2000)
            if weight is None or not key:
                bad(f"count {row[cols['count']][:20]!r} is not a whole number")
                continue
            if kind == "linking-sites":
                src = _parse_source(key)
                if src is SKIPPED:
                    res.skipped_scheme += 1
                    continue
                if src is None:
                    bad(f"{key[:40]!r} is not a host")
                    continue
                res.links.append(Link(src[0], None, None, None, None, False, weight))
            elif kind == "linked-pages":
                res.links.append(Link(None, None, norm_page(key), None, None, False, weight))
            else:
                res.links.append(Link(None, None, None, norm_anchor(key), None, False, weight))
            res.rows += 1
            continue
        src = _parse_source(row[cols["source"]])
        if src is SKIPPED:
            res.skipped_scheme += 1
            continue
        if src is None:
            bad(f"source {clean(row[cols['source']], 40)!r} is not a URL or host")
            continue
        target = (norm_page(clean(row[cols["target"]], 2000))
                  if "target" in cols and row[cols["target"]].strip() else None)
        anchor = norm_anchor(row[cols["anchor"]]) if "anchor" in cols else None
        rel: set[str] | None = None
        unknown = False
        if has_rel:
            rel = set()
            for flag in ("nofollow", "ugc", "sponsored"):
                if flag in cols:
                    v = _flag(row[cols[flag]])
                    if v is None:
                        unknown = True
                    elif v:
                        rel.add(flag)
            if "rel" in cols:
                tokens = set(re.split(r"[\s,;]+", row[cols["rel"]].casefold()))
                rel |= tokens & {"nofollow", "ugc", "sponsored"}
        res.rows += 1
        link = Link(src[0], src[1], target, anchor,
                    frozenset(rel) if rel is not None else None, unknown, 1)
        ident = (link.page, link.target, link.anchor, link.rel)
        if ident in seen:
            res.duplicates += 1
            continue
        seen.add(ident)
        res.links.append(link)
    return res


# --- summary ------------------------------------------------------------------------------------


def classify(anchor: str, brand: str | None) -> str:
    if not anchor:
        return "empty"
    if _NAKED.fullmatch(anchor):
        return "naked-url"
    if anchor in GENERIC_ANCHORS:
        return "generic"
    if brand and len(brand) >= 3 and brand in anchor:
        return "brand"
    return "other"


def _brand_from_targets(targets: dict[str, int]) -> str | None:
    best: dict[str, int] = {}
    for t, n in targets.items():
        host = urlsplit(t).hostname if "://" in t else None
        if host:
            d = registrable_domain(host)
            best[d] = best.get(d, 0) + n
    if not best:
        return None
    domain = min(best.items(), key=lambda kv: (-kv[1], kv[0]))[0]
    return domain.split(".")[0]


def _spam_term(anchor: str) -> str | None:
    for term in SPAM_TERMS:
        if re.search(rf"(?<!\w){re.escape(term)}(?!\w)", anchor):
            return term
    return None


def summarise(res: ImportResult, *, top: int = TOP_DEFAULT, brand: str | None = None) -> dict:
    links = res.links
    total = sum(link.weight for link in links)
    dom: dict[str, list] = {}
    pages: dict[str, int] = {}
    anchors: dict[str, int] = {}
    pair: dict[tuple[str, str], int] = {}
    rel = {"nofollow": 0, "ugc": 0, "sponsored": 0, "followed": 0, "unknown": 0}
    for link in links:
        if link.domain is not None:
            cell = dom.setdefault(link.domain, [0, set()])
            cell[0] += link.weight
            if link.page is not None:
                cell[1].add(link.page)
        if link.target is not None:
            pages[link.target] = pages.get(link.target, 0) + link.weight
        if link.anchor is not None:
            anchors[link.anchor] = anchors.get(link.anchor, 0) + link.weight
            if link.domain is not None and link.anchor:
                pair[(link.domain, link.anchor)] = pair.get((link.domain, link.anchor), 0) + 1
        if link.rel is not None:
            for f in link.rel:
                rel[f] += link.weight
            if not link.rel:
                rel["followed"] += link.weight
            if link.rel_unknown:
                rel["unknown"] += link.weight
    notes = [("This is an import: no link index, no network call. Counts cover only the "
              f"{res.rows} row(s) of {Path(res.path).name}; an export can itself be truncated "
              "by the tool that produced it."),
             (f"Column names for the {res.format} export are UNVERIFIED (see docs/backlinks.md); "
              "an unknown header is refused, not guessed.")]
    if res.duplicates:
        notes.append(f"{res.duplicates} exact duplicate row(s) removed.")
    if res.bad_rows:
        notes.append(f"{res.bad_rows} row(s) skipped ({res.bad_sample}).")
    if res.skipped_scheme:
        notes.append(f"{res.skipped_scheme} row(s) skipped: the source was not an http(s) URL "
                     "(javascript:, data:, mailto: ...); they are not counted as domains.")
    if res.truncated:
        notes.append(f"only the first {MAX_ROWS} rows were read.")
    section_rd = res.kind in ("links", "linking-sites")
    section_pg = res.kind == "linked-pages" or (res.kind == "links" and res.has_target)
    section_an = res.kind == "anchors" or (res.kind == "links" and res.has_anchor)
    for label, present in (("referring domains", section_rd), ("top linked pages", section_pg),
                           ("anchor text", section_an)):
        if not present:
            notes.append(f"{label}: not in this export.")
    brand_token = (norm_anchor(brand) if brand else _brand_from_targets(pages)) \
        if section_an else None
    out: dict = {
        "format": res.format, "kind": res.kind, "writes": False, "rows": res.rows,
        "links": total, "duplicatesRemoved": res.duplicates, "badRows": res.bad_rows,
        "skippedScheme": res.skipped_scheme,
        "truncated": res.truncated,
        "sections": {"referringDomains": section_rd, "topLinkedPages": section_pg,
                     "anchors": section_an},
        "referringDomains": None, "topLinkedPages": None, "anchors": None,
        "rel": rel if res.has_rel else None, "riskyAnchors": [], "notes": notes,
    }
    if section_rd:
        rows = sorted(dom.items(), key=lambda kv: (-kv[1][0], kv[0]))
        out["referringDomains"] = {
            "count": len(dom),
            "top": [{"domain": d, "links": c[0], "pages": len(c[1]) if c[1] else None}
                    for d, c in rows[:top]]}
        out["_allDomains"] = [{"domain": d, "links": c[0]} for d, c in rows]
    if section_pg:
        rows = sorted(pages.items(), key=lambda kv: (-kv[1], kv[0]))
        out["topLinkedPages"] = [{"page": p, "links": n} for p, n in rows[:top]]
    if section_an:
        classes: dict[str, int] = {}
        for a, n in anchors.items():
            c = classify(a, brand_token)
            classes[c] = classes.get(c, 0) + n
        ordered = {k: classes[k] for k in ("brand", "naked-url", "generic", "empty", "other")
                   if k in classes}
        total_a = sum(anchors.values())
        rows = sorted(anchors.items(), key=lambda kv: (-kv[1], kv[0]))
        out["anchors"] = {
            "total": total_a, "classes": ordered, "brandToken": brand_token,
            "top": [{"anchor": a, "class": classify(a, brand_token), "links": n,
                     "share": n / total_a if total_a else 0.0} for a, n in rows[:top]]}
        out["riskyAnchors"] = _risky(anchors, pair, brand_token)
    return out


def _risky(anchors: dict[str, int], pair: dict, brand: str | None) -> list[dict]:
    anchored = sum(n for a, n in anchors.items() if a)
    reasons: dict[str, list[str]] = {}
    links_of: dict[str, int] = {}
    for a, n in anchors.items():
        if not a:
            continue
        cls = classify(a, brand)
        why = []
        term = _spam_term(a)
        if term:
            why.append(f"contains the term {term!r} from a short heuristic list")
        if (cls == "other" and n >= EXACT_MATCH_MIN_LINKS
                and anchored >= EXACT_MATCH_MIN_ANCHORED
                and n / anchored >= EXACT_MATCH_SHARE):
            why.append(f"one repeated non-brand anchor makes up {round(100 * n / anchored)}% "
                       f"of anchored links ({n} of {anchored})")
        if why:
            reasons[a] = why
            links_of[a] = n
    for (domain, a), n in pair.items():
        if n >= SITEWIDE_MIN_LINKS and classify(a, brand) in ("other", "generic"):
            reasons.setdefault(a, []).append(
                f"{n} links with this anchor from one domain ({domain}): sitewide-style "
                "repetition")
            links_of[a] = anchors[a]
    return [{"anchor": a, "links": links_of[a], "reason": "; ".join(reasons[a]),
             "evidence": EXPERIMENTAL}
            for a in sorted(reasons, key=lambda k: (-links_of[k], k))]


# --- CSV output (formula-injection safe) -----------------------------------------------------------


def anchors_csv(summary: dict) -> str:
    risky = {r["anchor"] for r in summary["riskyAnchors"]}
    rows = [[a["anchor"], a["class"], a["links"], f"{a['share']:.4f}",
             "yes" if a["anchor"] in risky else ""]
            for a in (summary["anchors"] or {"top": []})["top"]]
    return to_csv(["anchor", "class", "links", "share", "heuristic_flag"], rows)
