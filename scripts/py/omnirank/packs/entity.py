"""``omnirank pack entity``: an entity-footprint checklist (spec B9). Read-only, offline.

What it does with the files under ``--root`` (HTML/markdown pages and ``omnirank.config.json``):

* compares Organization ``sameAs`` (page JSON-LD and config) with the profile URLs the site
  itself links to (LinkedIn, GitHub, X, Facebook, Instagram, YouTube, Crunchbase, Wikipedia,
  Wikidata, a few directories), and reports the differences;
* compares the organization name and description across title, H1, schema, og:site_name,
  footer and the About page;
* lists the presence checks that need a person (Wikidata, Wikipedia, Crunchbase, LinkedIn,
  GitHub, directories) as MANUAL steps. There are NO live lookups, so nothing is ever
  reported as "found" or "missing" on a platform;
* from an imported link export (``--backlinks``), prints a starting list of the referring
  domains grouped by TLD. It is not contact data, nothing is scraped, and no quality is
  judged.

Everything carries ``[correlational]``: an entity footprint is associated with how search
and AI systems recognise an organization, and no outcome is promised.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from ..schema.vocab import is_http_url
from . import backlinks as bl
from .model import ADVICE, WARNING, PackError, PackFinding
from .sitescan import Page, Site, is_org_type, node_types, scan_site
from .textsafe import clean, to_csv

EVIDENCE = "[correlational]"
DESCRIPTION_OVERLAP = 0.15
NO_LOOKUPS = ("This pack makes no live lookups: a platform is never reported as having, or "
              "lacking, a profile. 'linked on the site' only says what your own pages link to.")
OUTREACH_LABEL = ("A starting list only: domains that already link to you in the export you "
                  "supplied, grouped by TLD. Not contact data, nothing was scraped, and no "
                  "quality or relevance is judged; look at each site yourself.")
LEGAL_SUFFIXES = {"inc", "llc", "ltd", "limited", "co", "corp", "corporation", "pvt", "plc",
                  "gmbh", "llp", "company"}

# platform id -> (label, hosts, path pattern, reserved first path segments)
PLATFORMS: dict[str, tuple] = {
    "linkedin": ("LinkedIn", ("linkedin.com",), r"/(?:company|school|showcase)/[^/]+(?:/.*)?",
                 ()),
    "github": ("GitHub", ("github.com",), r"/[^/]+/?",
               ("about", "features", "pricing", "login", "join", "orgs", "sponsors", "topics",
                "marketplace", "explore", "settings", "collections", "sharer")),
    "x": ("X (Twitter)", ("x.com", "twitter.com"), r"/[^/]+/?",
          ("intent", "share", "home", "search", "i", "hashtag", "explore", "login")),
    "facebook": ("Facebook", ("facebook.com", "fb.com"), r"/[^/]+/?",
                 ("sharer", "sharer.php", "share.php", "dialog", "plugins", "tr", "login",
                  "login.php", "home.php", "watch", "events", "marketplace")),
    "instagram": ("Instagram", ("instagram.com",), r"/[^/]+/?",
                  ("p", "reel", "explore", "accounts", "stories", "reels")),
    "youtube": ("YouTube", ("youtube.com",), r"/(?:@[^/]+|c/[^/]+|channel/[^/]+|user/[^/]+)/?.*",
                ()),
    "tiktok": ("TikTok", ("tiktok.com",), r"/@[^/]+/?", ()),
    "crunchbase": ("Crunchbase", ("crunchbase.com",), r"/organization/[^/]+/?.*", ()),
    "wikipedia": ("Wikipedia", ("wikipedia.org",), r"/wiki/.+", ()),
    "wikidata": ("Wikidata", ("wikidata.org",), r"/(?:wiki|entity)/Q\d+/?", ()),
    "g2": ("G2", ("g2.com",), r"/products/[^/]+(?:/.*)?", ()),
    "capterra": ("Capterra", ("capterra.com",), r"/p/\d+/.*", ()),
    "trustpilot": ("Trustpilot", ("trustpilot.com",), r"/review/[^/]+/?", ()),
    "yelp": ("Yelp", ("yelp.com",), r"/biz/[^/]+/?", ()),
    "clutch": ("Clutch", ("clutch.co",), r"/profile/[^/]+/?", ()),
    "producthunt": ("Product Hunt", ("producthunt.com",), r"/products/[^/]+/?", ()),
}
DIRECTORY_IDS = ("g2", "capterra", "trustpilot", "yelp", "clutch", "producthunt")

CHECKLIST = (
    ("wikidata", "Wikidata item",
     ("Search wikidata.org yourself for an item describing the organization; OmniRank did not "
      "look it up. If one exists, its URL belongs in Organization.sameAs. If none exists, read "
      "Wikidata's notability policy before creating one."),
     "https://www.wikidata.org/wiki/Wikidata:Notability"),
    ("wikipedia", "Wikipedia article",
     ("Search Wikipedia yourself; OmniRank did not look it up. An article is appropriate only "
      "if the organization meets Wikipedia's notability guideline, and writing about your own "
      "organization is subject to Wikipedia's conflict-of-interest guidance."),
     "https://en.wikipedia.org/wiki/Wikipedia:Notability"),
    ("crunchbase", "Crunchbase profile",
     ("Search crunchbase.com for an organization profile; OmniRank did not look it up. "
      "Claiming or editing one is done by you in your own account."),
     "https://www.crunchbase.com/"),
    ("linkedin", "LinkedIn company page",
     ("Check that a company page exists and that its name and description match your site; "
      "OmniRank did not look it up."), "https://www.linkedin.com/"),
    ("github", "GitHub organization or user page",
     ("Relevant if you publish code: check the organization page's name, description and "
      "website link; OmniRank did not look it up."), "https://github.com/"),
    ("directories", "Industry or local directories",
     ("Choose the directories that fit your category and region by hand, and check each "
      "listing's name and link; OmniRank did not look them up."), None),
)
_UNVERIFIED = "UNVERIFIED (source not fetched; this tool makes no live lookups)"


# --- helpers ------------------------------------------------------------------------------------


def _tokens(text: str) -> list[str]:
    """Casefolded word tokens: runs of letters, marks (Bengali vowel signs) and digits."""
    out, cur = [], []
    for ch in unicodedata.normalize("NFKC", text).casefold():
        if unicodedata.category(ch)[0] in "LMN":
            cur.append(ch)
        elif cur:
            out.append("".join(cur))
            cur = []
    if cur:
        out.append("".join(cur))
    return out


def _name_tokens(text: str) -> list[str]:
    toks = _tokens(text)
    trimmed = [t for t in toks if t not in LEGAL_SUFFIXES]
    return trimmed or toks


def _contains(hay: list[str], needle: list[str]) -> bool:
    n = len(needle)
    return n > 0 and any(hay[i:i + n] == needle for i in range(len(hay) - n + 1))


def names_match(a: str, b: str) -> bool:
    ta, tb = _name_tokens(a), _name_tokens(b)
    return bool(ta) and bool(tb) and (_contains(ta, tb) or _contains(tb, ta))


def url_key(url: str) -> str:
    try:
        p = urlsplit(url)
    except ValueError:
        return url
    host = (p.hostname or "").removeprefix("www.")
    return host + p.path.rstrip("/") + (f"?{p.query}" if p.query else "")


def platform_of(url: str) -> str | None:
    try:
        p = urlsplit(url)
    except ValueError:
        return None
    if p.scheme not in ("http", "https") or not p.hostname:
        return None
    host = p.hostname.casefold().removeprefix("www.")
    for pid, (_label, hosts, pattern, reserved) in PLATFORMS.items():
        if not any(host == h or host.endswith("." + h) for h in hosts):
            continue
        if not re.fullmatch(pattern, p.path or "/"):
            return None
        first = (p.path.strip("/").split("/") or [""])[0].casefold()
        if first in reserved:
            return None
        return pid
    return None


def _org_nodes(page: Page) -> list[dict]:
    return [n for n in page.jsonld if any(is_org_type(t) for t in node_types(n))]


def _str(value) -> str | None:
    return clean(value, 1000) if isinstance(value, str) and value.strip() else None


def tld_category(domain: str) -> str:
    tld = bl.tld_of(domain)
    parts = tld.split(".")
    if len(parts) == 2 and parts[0] in ("edu", "ac"):
        return "education"
    if len(parts) == 2 and parts[0] == "gov":
        return "government"
    last = parts[-1]
    if last in ("edu",):
        return "education"
    if last in ("gov", "mil"):
        return "government"
    if last == "org":
        return "organisation"
    if last in ("com", "net", "biz", "info", "io", "co", "app", "dev", "ai"):
        return "commercial/generic"
    if len(last) == 2 and last.isascii():
        return f"country: {last}"
    return "other"


# --- report -------------------------------------------------------------------------------------


@dataclass
class EntityReport:
    root: str
    findings: list[PackFinding] = field(default_factory=list)
    profiles: list[dict] = field(default_factory=list)
    sameas: dict = field(default_factory=dict)
    consistency: dict = field(default_factory=dict)
    checklist: list[dict] = field(default_factory=list)
    outreach: dict | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"root": self.root, "writes": False, "network": False, "evidence": EVIDENCE,
                "findings": [f.to_dict() for f in self.findings], "profiles": self.profiles,
                "sameAs": self.sameas, "consistency": self.consistency,
                "checklist": self.checklist, "outreach": self.outreach, "notes": self.notes}

    def outreach_csv(self) -> str:
        rows = []
        for g in (self.outreach or {"groups": []})["groups"]:
            rows += [[g["category"], d["tld"], d["domain"], d["links"]] for d in g["domains"]]
        return to_csv(["category", "tld", "domain", "links"], rows)

    def to_text(self) -> str:
        out = [f"omnirank pack entity: {clean(self.root)}",
               f"  reads files, writes nothing; no live lookups; everything is {EVIDENCE}"]
        out.append(f"  profile links on the site: {len(self.profiles)}")
        out += [f"    {p['label']}: {clean(p['url'])}" for p in self.profiles]
        s = self.sameas
        out.append(f"  Organization sameAs in page markup: {len(s.get('schema', []))}; "
                   f"in config: {len(s.get('config', []))}")
        n = sum(1 for f in self.findings if f.severity in ("error", "warning"))
        out.append(f"  findings: {n} warning(s)/error(s), "
                   f"{sum(1 for f in self.findings if f.severity == ADVICE)} advice")
        for f in self.findings:
            where = f"  {f.location}" if f.location else ""
            out += [f"  [{f.severity}] {f.evidence} {f.id}{where}", f"      {clean(f.message, 600)}"]
        out.append("  presence checklist (MANUAL steps; nothing below was looked up):")
        for c in self.checklist:
            out.append(f"    - {c['label']}: {c['status']}")
            out.append(f"        {c['step']}")
            if c["source"]:
                out.append(f"        guidance: {c['source']} (checked_on: {c['checkedOn']})")
        if self.outreach:
            out.append(f"  outreach starting list ({self.outreach['domainCount']} domain(s)):")
            out.append(f"    {self.outreach['label']}")
            for g in self.outreach["groups"]:
                out.append(f"    {g['category']}: "
                           + ", ".join(f"{clean(d['domain'])} ({d['links']})"
                                       for d in g["domains"][:10])
                           + (" ..." if len(g["domains"]) > 10 else ""))
        out += [f"  note: {clean(x, 400)}" for x in self.notes]
        return "\n".join(out)


class _Run:
    def __init__(self, site: Site):
        self.site = site
        self.rep = EntityReport(str(site.root), notes=list(site.notes))

    def add(self, id_, severity, message, path=None):
        self.rep.findings.append(PackFinding(id_, severity, message, EVIDENCE, path))


# --- sameAs and profiles --------------------------------------------------------------------------


def _profiles(run: _Run) -> dict[str, dict]:
    found: dict[str, dict] = {}
    for page in run.site.pages:
        for href, _text in page.links:
            pid = platform_of(href)
            if pid is None:
                continue
            key = url_key(href)
            entry = found.setdefault(key, {"platform": pid, "label": PLATFORMS[pid][0],
                                           "url": clean(href, 500), "pages": []})
            if page.rel not in entry["pages"]:
                entry["pages"].append(page.rel)
    run.rep.profiles = sorted(found.values(), key=lambda p: (p["platform"], p["url"]))
    return found


def _sameas(run: _Run, on_site: dict[str, dict]) -> None:
    schema: list[str] = []
    invalid: list[str] = []
    dups: list[str] = []
    org_seen = False
    where_by: dict[str, str] = {}
    for page in run.site.pages:
        for node in _org_nodes(page):
            org_seen = True
            raw = node.get("sameAs")
            for v in (raw if isinstance(raw, list) else [] if raw is None else [raw]):
                s = _str(v)
                if s is None or not is_http_url(s):
                    invalid.append(clean(v if isinstance(v, str) else repr(v), 200))
                    continue
                if s in schema:
                    dups.append(s)
                    continue
                schema.append(s)
                where_by[s] = page.rel
    cfg = []
    for v in ((run.site.config or {}).get("sameAs") or {}).values():
        s = _str(v)
        if s and is_http_url(s) and s not in cfg:
            cfg.append(s)
    run.rep.sameas = {"schema": schema, "config": cfg}
    if not org_seen:
        run.add("entity.sameas.no-organization", ADVICE,
                "no Organization (or LocalBusiness/Corporation...) JSON-LD found on any page, "
                "so there is no sameAs to check; the schema generator can produce one from "
                "real data (`omnirank schema generate Organization`)")
    elif not schema and not invalid:
        run.add("entity.sameas.none", ADVICE,
                "Organization markup exists but lists no sameAs URLs"
                + (f"; the site links to {len(on_site)} recognised profile(s) you could list"
                   if on_site else ""))
    if invalid:
        run.add("entity.sameas.invalid", WARNING,
                "sameAs values that are not absolute http(s) URLs: "
                + ", ".join(repr(i) for i in invalid[:10]))
    if dups:
        run.add("entity.sameas.duplicate", ADVICE,
                "sameAs lists the same URL more than once: " + ", ".join(dups[:10]))
    schema_keys = {url_key(u) for u in schema}
    for key, p in sorted(on_site.items()):
        if org_seen and key not in schema_keys:
            run.add("entity.sameas.missing-linked-profile", ADVICE,
                    f"{p['platform']} profile {p['url']} is linked on the site but is not in "
                    "any Organization sameAs; add it only if it is your organization's own "
                    "profile", p["pages"][0])
    on_keys = set(on_site)
    for url in schema + [u for u in cfg if url_key(u) not in {url_key(s) for s in schema}]:
        if url_key(url) not in on_keys:
            src = "page markup" if url in schema else "config"
            run.add("entity.sameas.not-linked-on-site", ADVICE,
                    f"{url} is in {src} sameAs but no page links to it (may be intentional)")
    for url in cfg:
        if org_seen and url_key(url) not in schema_keys:
            run.add("entity.sameas.config-not-in-schema", ADVICE,
                    f"{url} is in the config sameAs but not in any page's Organization sameAs")


# --- name and description consistency --------------------------------------------------------------

_COPY = re.compile(r"(?:©|\(c\)|copyright)\s*(?:\d{4}(?:\s*[-–]\s*\d{4})?\s*)?(.{2,80}?)"
                   r"(?:[.|—–·•,]|\ball rights\b|$)", re.IGNORECASE)


def collect_names(site: Site) -> list[tuple[str, str]]:
    """(source label, value) for every place an organization name is stated."""
    out: list[tuple[str, str]] = []
    cfg_name = _str(((site.config or {}).get("site") or {}).get("name"))
    if cfg_name:
        out.append(("config:site.name", cfg_name))
    for page in site.pages:
        for node in _org_nodes(page):
            if (name := _str(node.get("name"))):
                out.append((f"{page.rel} (schema)", name))
        if page.og_site_name:
            out.append((f"{page.rel} (og:site_name)", page.og_site_name))
        for m in list(_COPY.finditer(page.footer))[:3]:
            val = clean(m.group(1).strip(" .,:;-–—|"), 120)
            if len(val) >= 2:
                out.append((f"{page.rel} (footer copyright)", val))
    return out


def _consistency(run: _Run) -> None:
    site = run.site
    names = collect_names(site)
    clusters: list[dict] = []
    for src, val in names:
        for c in clusters:
            if names_match(val, c["value"]):
                c["sources"].append(src)
                break
        else:
            clusters.append({"value": val, "sources": [src]})
    cons: dict = {"name": {"variants": clusters, "homepage": None, "brand": None},
                  "description": {"threshold": DESCRIPTION_OVERLAP, "sources": [], "pairs": []}}
    run.rep.consistency = cons
    if len(clusters) > 1:
        detail = "; ".join(f"{c['value']!r} in {', '.join(c['sources'][:4])}" for c in clusters)
        first_other = clusters[1]["sources"][0].split(" (")[0]
        run.add("entity.name.variants", WARNING,
                f"the organization name is written {len(clusters)} different ways: {detail}. "
                "Pick one form and use it everywhere", first_other)
    brand = clusters[0]["value"] if clusters else None
    cons["name"]["brand"] = brand
    home, about = site.home(), site.about()
    if brand and home:
        surfaces = {
            "title": bool(home.title and names_match(home.title, brand)
                          and _contains(_name_tokens(home.title), _name_tokens(brand))),
            "h1": any(_contains(_name_tokens(h), _name_tokens(brand)) for h in home.h1),
            "schema": any(src.startswith(home.rel + " (schema") for src, _ in names),
            "about": bool(about and _contains(
                _name_tokens(" ".join([about.title or "", *about.h1, about.text])),
                _name_tokens(brand))),
        }
        cons["name"]["homepage"] = surfaces
        if not surfaces["title"]:
            run.add("entity.name.not-in-title", ADVICE,
                    f"the name {brand!r} does not appear in the home page <title>", home.rel)
        if not surfaces["h1"]:
            run.add("entity.name.not-in-h1", ADVICE,
                    f"the name {brand!r} does not appear in the home page H1 (a tagline H1 "
                    "can be deliberate)", home.rel)
    if brand and about is None:
        run.add("entity.about.missing", ADVICE,
                "no About page found (about.html, about/index.html, about.md ...), so the "
                "name and description cannot be compared with one")
    elif brand and about and home and not cons["name"]["homepage"]["about"]:
        run.add("entity.name.not-on-about", ADVICE,
                f"the name {brand!r} does not appear in the About page", about.rel)
    desc: list[tuple[str, str]] = []
    for page in site.pages:
        for node in _org_nodes(page):
            if (d := _str(node.get("description"))):
                desc.append(("schema", d))
                break
        if desc:
            break
    if home and home.description:
        desc.append(("meta", home.description))
    if about and about.first_paragraph:
        desc.append(("about", about.first_paragraph))
    cons["description"]["sources"] = [{"source": s, "value": clean(v, 300)} for s, v in desc]
    for i in range(len(desc)):
        for j in range(i + 1, len(desc)):
            a = {t for t in _tokens(desc[i][1]) if len(t) >= 3}
            b = {t for t in _tokens(desc[j][1]) if len(t) >= 3}
            union = a | b
            overlap = len(a & b) / len(union) if union else 0.0
            cons["description"]["pairs"].append(
                {"a": desc[i][0], "b": desc[j][0], "overlap": round(overlap, 4)})
            if union and overlap < DESCRIPTION_OVERLAP:
                run.add("entity.description.divergent", ADVICE,
                        f"the {desc[i][0]} description and the {desc[j][0]} description share "
                        f"only {overlap:.0%} of their words (threshold {DESCRIPTION_OVERLAP:.0%},"
                        " a heuristic); check they describe the same organization")


# --- checklist and outreach --------------------------------------------------------------------------


def _checklist(run: _Run, on_site: dict[str, dict]) -> None:
    by_platform: dict[str, str] = {}
    for p in run.rep.profiles:
        by_platform.setdefault(p["platform"], p["url"])
    for id_, label, step, source in CHECKLIST:
        if id_ == "directories":
            url = next((by_platform[d] for d in DIRECTORY_IDS if d in by_platform), None)
        else:
            url = by_platform.get(id_)
        run.rep.checklist.append({
            "id": id_, "label": label, "manual": True, "checked": False, "onSite": url,
            "status": "linked on the site" if url else
                      "not linked on the site (this does not mean there is no profile)",
            "step": step, "source": source, "checkedOn": _UNVERIFIED, "evidence": EVIDENCE})


def _outreach(run: _Run, path: str, fmt: str) -> None:
    res = bl.import_links(path, fmt)
    summ = bl.summarise(res, top=1)
    domains = summ.get("_allDomains")
    if domains is None:
        raise PackError("the link export has no referring-domain column, so no outreach "
                        "starting list can be built from it")
    groups: dict[str, list[dict]] = {}
    for d in domains:
        groups.setdefault(tld_category(d["domain"]), []).append(
            {"domain": d["domain"], "links": d["links"], "tld": bl.tld_of(d["domain"])})
    run.rep.outreach = {
        "label": OUTREACH_LABEL, "source": clean(Path(path).name), "domainCount": len(domains),
        "groups": [{"category": c, "domains": sorted(ds, key=lambda x: (-x["links"], x["domain"]))}
                   for c, ds in sorted(groups.items())]}


def run_entity(root, *, backlinks: str | None = None,
               backlinks_format: str = "auto") -> EntityReport:
    site = scan_site(root)
    run = _Run(site)
    if not site.pages:
        run.add("entity.site.no-pages", ADVICE,
                "no HTML or markdown pages found under --root; nothing to compare")
    on_site = _profiles(run)
    if site.pages:
        _sameas(run, on_site)
        _consistency(run)
    _checklist(run, on_site)
    if backlinks:
        _outreach(run, backlinks, backlinks_format)
    run.rep.findings.sort(key=lambda f: (f.id, f.path or "", f.message))
    return run.rep
