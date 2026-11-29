"""Read a site or project directory for the entity and local packs. Read-only, bounded.

Reads ``.html``/``.htm`` and markdown pages plus ``omnirank.config.json`` under a root.
Symlinks are never followed, every file and the page count are capped, hidden elements
(``hidden``, ``aria-hidden``, ``display:none``, sr-only classes) are not evidence, and a
page that cannot be parsed becomes a note, never a crash. Nothing is fetched.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from bs4 import BeautifulSoup

from ..config import ConfigError, load_config
from ..html import find_ldjson_scripts
from ..schema.extract import HIDDEN_CLASSES as _EXTRACT_HIDDEN
from ..schema.extract import OPACITY0
from .frontmatter import split as split_frontmatter
from .mdscan import inline_refs, is_hidden_attrs, prose_lines
from .model import PackError
from .textsafe import clean, open_regular

SKIP_DIRS = {"node_modules", ".git", ".omnirank", "dist", "build", "out", "_site", ".next",
             ".astro", ".nuxt", "vendor", "venv", ".venv", "__pycache__", "target", "coverage",
             ".tox", ".mypy_cache", ".pytest_cache"}
HTML_SUFFIXES = {".html", ".htm"}
MD_SUFFIXES = {".md", ".mdx", ".markdown"}
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_PAGES = 5000
MAX_FILES = 50_000
MAX_DEPTH = 10
JSONLD_MAX_BYTES = 500_000
TEXT_CAP = 300_000
CONFIG_NAME = "omnirank.config.json"
_DROP_TAGS = ("script", "style", "template", "noscript", "head")


@dataclass
class Page:
    rel: str
    kind: str                                   # "html" | "md"
    title: str | None = None
    h1: list[str] = field(default_factory=list)
    description: str | None = None
    og_site_name: str | None = None
    canonical: str | None = None
    jsonld: list[dict] = field(default_factory=list)
    links: list[tuple[str, str]] = field(default_factory=list)      # (href, text), visible
    tel: list[str] = field(default_factory=list)
    addresses: list[str] = field(default_factory=list)              # <address> text
    footer: str = ""
    itemprops: dict[str, list[str]] = field(default_factory=dict)
    first_paragraph: str | None = None
    text: str = ""
    html: str | None = None                      # raw source (html pages only)


@dataclass
class Site:
    root: Path
    pages: list[Page] = field(default_factory=list)
    config: dict | None = None
    notes: list[str] = field(default_factory=list)

    def home(self) -> Page | None:
        """index.html at the shallowest level, else None."""
        cands = [p for p in self.pages
                 if p.kind == "html" and Path(p.rel).name.lower() in ("index.html", "index.htm")]
        return min(cands, key=lambda p: (p.rel.count("/"), p.rel), default=None)

    def about(self) -> Page | None:
        pat = re.compile(r"(^|/)about([-_][a-z0-9-_]*)?(/index)?\.(html?|md|mdx|markdown)$",
                         re.IGNORECASE)
        cands = [p for p in self.pages if pat.search(p.rel)]
        return min(cands, key=lambda p: (p.rel.count("/"), p.rel), default=None)


def _flatten_jsonld(data, out: list[dict]) -> None:
    items = data if isinstance(data, list) else [data]
    for item in items:
        if not isinstance(item, dict):
            continue
        graph = item.get("@graph")
        if isinstance(graph, list):
            out.extend(n for n in graph if isinstance(n, dict))
        if "@type" in item:
            out.append(item)


# Common schema.org LocalBusiness subtypes beyond the validator's bundled vocabulary. Not
# exhaustive: a type missing here is simply not recognised as a local business.
EXTRA_LOCAL_TYPES = frozenset({
    "Plumber", "Electrician", "HVACBusiness", "Locksmith", "MovingCompany", "RoofingContractor",
    "GeneralContractor", "HousePainter", "HomeAndConstructionBusiness", "AutoDealer",
    "AutomotiveBusiness", "AutoBodyShop", "AutoPartsStore", "AutoWash", "GasStation",
    "Bakery", "BarOrPub", "CafeOrCoffeeShop", "FastFoodRestaurant", "FoodEstablishment",
    "IceCreamShop", "Winery", "Brewery", "ChildCare", "DaySpa", "DryCleaningOrLaundry",
    "EmergencyService", "EntertainmentBusiness", "FinancialService", "AccountingService",
    "InsuranceAgency", "BankOrCreditUnion", "HealthAndBeautyBusiness", "HairSalon",
    "NailSalon", "TattooParlor", "MedicalBusiness", "Optician", "Pharmacy", "VeterinaryCare",
    "Notary", "ShoppingCenter", "SportsActivityLocation", "TravelAgency", "Library",
    "LodgingBusiness", "BedAndBreakfast", "Motel", "Hostel", "Resort", "SelfStorage",
    "PetStore", "FurnitureStore", "ClothingStore", "ElectronicsStore", "GroceryStore",
    "HardwareStore", "BookStore", "Florist", "JewelryStore", "LiquorStore", "ConvenienceStore",
})


def is_local_type(t: str) -> bool:
    from ..schema.vocab import is_subtype
    return is_subtype(t, "LocalBusiness") or t in EXTRA_LOCAL_TYPES


def is_org_type(t: str) -> bool:
    from ..schema.vocab import is_subtype
    return is_subtype(t, "Organization") or t in EXTRA_LOCAL_TYPES


def node_types(node: dict) -> list[str]:
    t = node.get("@type")
    return [x for x in (t if isinstance(t, list) else [t]) if isinstance(x, str)]


_OFFSCREEN = re.compile(r"(?:^|;)(?:left|top|right|bottom|text-indent|margin-left|margin-top)"
                        r":-\d{3,}(?:px|em|rem|vw|vh|%)?(?:;|!|$)")
_CLIP = re.compile(r"(?:^|;)clip:rect\((?:0(?:px)?[ ,]*){4}\)|clip-path:inset\((?:50|100)%\)")
_FONT0 = re.compile(r"(?:^|;)font-size:0(?:px|em|rem|pt|%)?(?:;|!|$)")


def _hidden(el) -> bool:
    """The same notion of hidden as the schema extractor (display/visibility/opacity/hidden/
    aria-hidden/sr-only classes) plus font-size:0, off-screen positioning and clipping."""
    attrs = {k: (" ".join(v) if isinstance(v, list) else str(v)) for k, v in (el.attrs or {}).items()}
    if is_hidden_attrs(attrs):
        return True
    style = attrs.get("style", "").replace(" ", "").lower()
    classes = {c.lower() for c in attrs.get("class", "").split()}
    return bool(OPACITY0.search(style) or _FONT0.search(style) or _OFFSCREEN.search(style)
                or _CLIP.search(style) or classes & _EXTRACT_HIDDEN)


def _meta(soup, attr: str, name: str) -> str | None:
    tag = soup.find("meta", attrs={attr: name})
    val = tag.get("content") if tag is not None else None
    return clean(val, 1000) if val and val.strip() else None


def parse_html(text: str, rel: str, notes: list[str]) -> Page | None:
    try:
        soup = BeautifulSoup(text, "lxml")
        page = Page(rel, "html", html=text)
        page.title = clean(soup.title.get_text(" "), 500) if soup.title else None
        page.description = _meta(soup, "name", "description")
        page.og_site_name = _meta(soup, "property", "og:site_name")
        for link in soup.find_all("link", attrs={"rel": True}):
            rels = link.get("rel")
            if "canonical" in [r.lower() for r in (rels if isinstance(rels, list) else [rels])]:
                page.canonical = clean(link.get("href") or "", 1000) or None
                break
        bad = 0
        for script in find_ldjson_scripts(soup):
            raw = script.string or script.get_text() or ""
            if len(raw) > JSONLD_MAX_BYTES:
                bad += 1
                continue
            try:
                _flatten_jsonld(json.loads(raw), page.jsonld)
            except (ValueError, RecursionError):
                bad += 1
        if bad:
            notes.append(f"{rel}: {bad} JSON-LD block(s) could not be read (invalid JSON or "
                         "too large); ignored")
        for el in [e for e in soup.find_all(True) if _hidden(e)]:
            if not getattr(el, "decomposed", False) and el.parent is not None:
                el.decompose()
        for tag in _DROP_TAGS:
            for el in soup.find_all(tag):
                if not getattr(el, "decomposed", False):
                    el.decompose()
        page.h1 = [clean(h.get_text(" "), 500) for h in soup.find_all("h1")
                   if clean(h.get_text(" "))]
        for a in soup.find_all("a", href=True):
            href = clean(a["href"], 2000)
            if href.lower().startswith("tel:"):
                page.tel.append(href[4:])
            elif href:
                page.links.append((href, clean(a.get_text(" "), 300)))
        page.addresses = [clean(a.get_text(" "), 500) for a in soup.find_all("address")
                          if clean(a.get_text(" "))]
        page.footer = clean(" ".join(f.get_text(" ") for f in soup.find_all("footer")),
                            TEXT_CAP)
        for el in soup.find_all(attrs={"itemprop": True}):
            prop = el.get("itemprop")
            prop = prop[0] if isinstance(prop, list) and prop else prop
            val = el.get("content") or el.get("href") or el.get_text(" ")
            if prop and val and clean(val):
                page.itemprops.setdefault(str(prop), []).append(clean(val, 500))
        for p in soup.find_all("p"):
            t = clean(p.get_text(" "), 1000)
            if len(t) >= 40:
                page.first_paragraph = t
                break
        page.text = clean(soup.get_text(" "), TEXT_CAP)
        return page
    except (RecursionError, ValueError, TypeError, AttributeError) as exc:
        notes.append(f"{rel}: could not be parsed ({exc.__class__.__name__}); skipped")
        return None


def parse_markdown(text: str, rel: str, notes: list[str]) -> Page | None:
    fm = split_frontmatter(text)
    lines, _ = prose_lines(fm.body, fm.body_line)
    page = Page(rel, "md")
    data = fm.data if isinstance(fm.data, dict) else {}
    title = data.get("title")
    page.title = clean(title, 500) if isinstance(title, str) and title.strip() else None
    desc = data.get("description")
    page.description = clean(desc, 1000) if isinstance(desc, str) and desc.strip() else None
    body = []
    for ln in lines:
        s = ln.text.strip()
        m = re.match(r"^#\s+(.+?)\s*#*$", s)
        if m and not page.h1:
            page.h1.append(clean(m.group(1), 500))
        for ref in inline_refs(ln.text):
            if ref.kind == "link":
                page.links.append((clean(ref.target, 2000), clean(ref.text, 300)))
        if s and not s.startswith("#") and not page.first_paragraph and len(s) >= 40:
            page.first_paragraph = clean(s, 1000)
        body.append(s)
    page.title = page.title or (page.h1[0] if page.h1 else None)
    page.text = clean(" ".join(body), TEXT_CAP)
    return page


def scan_site(root) -> Site:
    root = Path(root)
    if not root.is_dir():
        raise PackError(f"--root {root} is not a directory")
    site = Site(root)
    cfg = root / CONFIG_NAME
    if cfg.is_symlink():
        site.notes.append(f"{CONFIG_NAME} is a symlink and was ignored")
    elif cfg.exists():
        try:
            with open_regular(cfg, 1_000_000, follow_symlinks=False):
                pass                       # refuses FIFOs/devices before load_config reads
            site.config = load_config(cfg).raw
        except (ConfigError, OSError, ValueError) as exc:
            site.notes.append(f"{CONFIG_NAME} is not usable and was ignored: {clean(exc, 300)}")
    real_root = root.resolve()
    count = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        depth = len(Path(dirpath).relative_to(root).parts)
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS
                             and not d.startswith(".") and depth < MAX_DEPTH)
        for name in sorted(filenames):
            count += 1
            if count > MAX_FILES:
                site.notes.append(f"scan stopped after {MAX_FILES} files")
                return site
            suffix = Path(name).suffix.lower()
            if suffix not in HTML_SUFFIXES | MD_SUFFIXES:
                continue
            p = Path(dirpath) / name
            rel = p.relative_to(root).as_posix()
            if p.is_symlink():
                site.notes.append(f"{rel} is a symlink and was not read")
                continue
            try:
                if not p.resolve().is_relative_to(real_root):
                    continue
                with open_regular(p, MAX_FILE_BYTES, follow_symlinks=False) as fh:
                    raw = fh.read(MAX_FILE_BYTES + 1)
            except (OSError, RuntimeError) as exc:
                site.notes.append(f"{rel} was not read: {clean(exc.strerror or exc, 100)}")
                continue
            if len(site.pages) >= MAX_PAGES:
                site.notes.append(f"only the first {MAX_PAGES} pages were read")
                return site
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                site.notes.append(f"{rel} is not valid UTF-8 and was not read")
                continue
            text = text.replace("\x00", "")
            page = (parse_html if suffix in HTML_SUFFIXES else parse_markdown)(
                text, rel, site.notes)
            if page is not None:
                site.pages.append(page)
    return site
