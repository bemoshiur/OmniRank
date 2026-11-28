"""Readers that turn a page, the project config or markdown frontmatter into Facts.

Fact keys (dotted names) are the only interface between the readers and ``core``:
``site.*`` (name, legalName, url, logo, sameAs, phone, email, address,
searchUrlTemplate), ``page.*`` (url, name, description, image, language,
breadcrumbs), ``article.*`` (headline, datePublished, dateModified) and
``author.*`` (name, url, jobTitle, sameAs, worksFor).
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from .gate import Fact
from .vocab import is_http_url, is_iso_date

Facts = dict[str, Fact]
_WS = re.compile(r"\s+")
OPACITY0 = re.compile(r"opacity:0(?:\.0+)?(?:;|!|$)")
HIDDEN_CLASSES = frozenset({"sr-only", "visually-hidden", "screen-reader-text"})
_MODIFIED_WORDS = re.compile(r"updated|modified|edit|revised", re.IGNORECASE)


def _clean(text: str | None) -> str:
    return _WS.sub(" ", text or "").strip()


def merge_facts(*layers: Mapping[str, Fact]) -> Facts:
    """Combine fact layers; the first layer that has a key wins."""
    out: Facts = {}
    for layer in layers:
        for key, fact in layer.items():
            out.setdefault(key, fact)
    return out


def origin(url: str) -> str | None:
    parts = urlparse(url)
    if parts.scheme in ("http", "https") and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}"
    return None


# --- config ---------------------------------------------------------------------


def facts_from_config(config) -> Facts:
    raw = config.raw if hasattr(config, "raw") else dict(config)
    facts: Facts = {}
    site = raw.get("site", {})
    for key, name in (("name", "site.name"), ("legalName", "site.legalName"),
                      ("url", "site.url")):
        if site.get(key):
            facts[name] = Fact(site[key].rstrip("/") if key == "url" else site[key],
                               f"config:site.{key}")
    same = [v for v in (raw.get("sameAs") or {}).values() if v]
    if same:
        facts["site.sameAs"] = Fact(same, "config:sameAs")
    nap = raw.get("nap", {})
    if nap.get("phone"):
        facts["site.phone"] = Fact(nap["phone"], "config:nap.phone")
    if nap.get("email"):
        facts["site.email"] = Fact(nap["email"], "config:nap.email")
    address = {k: nap[k] for k in ("street", "city", "region", "postalCode", "country")
               if nap.get(k)}
    if address:
        facts["site.address"] = Fact(address, "config:nap")
    return facts


# --- frontmatter ------------------------------------------------------------------


def _scalar(text: str):
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        return text[1:-1]
    if text.startswith("[") and text.endswith("]"):
        return [_scalar(p) for p in text[1:-1].split(",") if p.strip()]
    return text


_KEY = re.compile(r"^(\s*)([A-Za-z0-9_-]+):(?:\s+(.*)|\s*)$")


def _parse_block(lines: list[str], i: int, indent: int):
    """Parse a mapping or a ``- item`` list at ``indent``. Returns (value, next index)."""
    if i < len(lines) and lines[i].lstrip().startswith("- "):
        items = []
        while i < len(lines) and lines[i].lstrip().startswith("- ") \
                and len(lines[i]) - len(lines[i].lstrip()) >= indent:
            items.append(_scalar(lines[i].lstrip()[2:]))
            i += 1
        return items, i
    out: dict = {}
    while i < len(lines):
        m = _KEY.match(lines[i])
        if not m or len(m.group(1)) < indent:
            break
        if len(m.group(1)) > indent:
            i += 1
            continue
        key, rest = m.group(2), m.group(3)
        i += 1
        if rest is None or rest == "":
            nxt_indent = len(lines[i]) - len(lines[i].lstrip()) if i < len(lines) else 0
            if i < len(lines) and nxt_indent > indent - (1 if indent else 0) \
                    and (nxt_indent > indent or lines[i].lstrip().startswith("- ")):
                out[key], i = _parse_block(lines, i, nxt_indent)
            else:
                out[key] = ""
        else:
            out[key] = _scalar(rest)
    return out, i


def parse_frontmatter(text: str) -> dict:
    """A small YAML subset: scalars, quoted strings, inline/dash lists, one nested map."""
    if not text.startswith("---"):
        return {}
    body = text.split("\n", 1)[1] if "\n" in text else ""
    end = re.search(r"^---\s*$", body, re.MULTILINE)
    if not end:
        return {}
    lines = [ln for ln in body[:end.start()].splitlines() if ln.strip()
             and not ln.lstrip().startswith("#")]
    data, _ = _parse_block(lines, 0, 0)
    return data if isinstance(data, dict) else {}


_FM_ALIASES = {
    "page.name": ("title",),
    "article.headline": ("title",),
    "page.description": ("description", "summary", "excerpt"),
    "article.datePublished": ("datePublished", "date", "published", "publishDate", "pubDate"),
    "article.dateModified": ("dateModified", "updated", "lastmod", "modified",
                             "last_modified_at"),
    "page.image": ("image", "cover", "featured_image", "thumbnail"),
    "page.url": ("canonical", "url"),
    "page.language": ("lang", "language"),
}


def facts_from_frontmatter(text: str) -> Facts:
    data = parse_frontmatter(text)
    facts: Facts = {}
    for fact_key, aliases in _FM_ALIASES.items():
        for alias in aliases:
            value = data.get(alias)
            if isinstance(value, str) and value.strip():
                facts[fact_key] = Fact(value.strip(), f"frontmatter:{alias}")
                break
    author = data.get("author")
    if isinstance(author, str) and author.strip():
        facts["author.name"] = Fact(author.strip(), "frontmatter:author")
    elif isinstance(author, dict):
        for sub, key in (("name", "author.name"), ("url", "author.url"),
                         ("jobTitle", "author.jobTitle"), ("worksFor", "author.worksFor"),
                         ("sameAs", "author.sameAs")):
            value = author.get(sub)
            if isinstance(value, str):
                value = value.strip()
            if value:
                if sub == "sameAs" and isinstance(value, str):
                    value = [value]
                facts[key] = Fact(value, f"frontmatter:author.{sub}")
    return facts


# --- html -----------------------------------------------------------------------------


def _visible(tag: Tag) -> bool:
    """False for markup inside hidden containers (we never mark up what users cannot see)."""
    for el in [tag, *tag.parents]:
        if not isinstance(el, Tag):
            continue
        if el.name in ("script", "style", "template", "noscript", "head"):
            return False
        if el.has_attr("hidden") or el.get("aria-hidden") == "true":
            return False
        style = (el.get("style") or "").replace(" ", "").lower()
        if "display:none" in style or "visibility:hidden" in style \
                or OPACITY0.search(style) \
                or HIDDEN_CLASSES & {c.lower() for c in el.get("class") or []}:
            return False
    return True


def _meta(soup: BeautifulSoup, attr: str, name: str) -> str | None:
    tag = soup.find("meta", attrs={attr: lambda v: v and v.strip().lower() == name})
    content = _clean(tag.get("content")) if tag else ""
    return content or None


def _absolute(base: str | None, href: str | None) -> str | None:
    if not href or not href.strip():
        return None
    value = urljoin(base, href.strip()) if base else href.strip()
    return value if is_http_url(value) else None


def _breadcrumbs(soup: BeautifulSoup, base: str | None, page_url: str | None):
    nav = None
    for cand in soup.find_all(["nav", "ol", "ul", "div"]):
        label = (cand.get("aria-label") or "").lower()
        classes = " ".join(cand.get("class") or []).lower()
        if ("breadcrumb" in label or "breadcrumb" in classes
                or "breadcrumb" in (cand.get("id") or "").lower()) and _visible(cand):
            nav = cand
            break
    if nav is None:
        return None
    items = nav.find_all("li") or nav.find_all("a")
    crumbs = []
    fell_back = False
    for pos, li in enumerate(items):
        name = _clean(li.get_text(" "))
        link = li if li.name == "a" else li.find("a")
        url = _absolute(base, link.get("href")) if link else None
        if not name:
            continue
        if url is None and pos == len(items) - 1 and page_url:
            url = page_url
            fell_back = url is not None
        crumbs.append({"name": name, "url": url})
    if not crumbs or any(c["url"] is None for c in crumbs):
        return None
    where = "html:breadcrumb nav"
    if fell_back:
        where += " (last item has no link; its URL is the page URL)"
    return Fact(crumbs, where)


def _dates(soup: BeautifulSoup) -> Facts:
    facts: Facts = {}

    def put(key, value, where):
        if key not in facts and value and is_iso_date(value.strip()):
            facts[key] = Fact(value.strip(), where)

    for t in soup.find_all("time", attrs={"datetime": True}):
        if not _visible(t):
            continue
        prop = (t.get("itemprop") or "").strip()
        classes = " ".join(t.get("class") or []).lower()
        if prop == "datePublished" or "published" in classes or "entry-date" in classes:
            put("article.datePublished", t["datetime"], "html:time[datetime] (datePublished)")
        elif prop == "dateModified" or "updated" in classes or "modified" in classes:
            put("article.dateModified", t["datetime"], "html:time[datetime] (dateModified)")
    meta_dates = (("article.datePublished", "article:published_time"),
                  ("article.dateModified", "article:modified_time"),
                  ("article.dateModified", "og:updated_time"))
    for key, prop in meta_dates:
        put(key, _meta(soup, "property", prop), f"html:meta[{prop}]")
    if "article.datePublished" not in facts:
        scope = soup.find("article") or soup
        found = facts.get("article.dateModified")

        def unclassified(t) -> bool:
            classes = " ".join(t.get("class") or []).lower()
            marked = any(w in classes for w in ("published", "entry-date", "updated",
                                                "modified"))
            return (_visible(t) and not t.get("itemprop") and not marked
                    and not (found and t["datetime"].strip() == found.value))

        times = [t for t in scope.find_all("time", attrs={"datetime": True})
                 if unclassified(t)]
        if len(times) == 1:
            t = times[0]
            context = _clean(t.parent.get_text(" ")) if t.parent else ""
            if not _MODIFIED_WORDS.search(context):
                put("article.datePublished", t["datetime"],
                    "html:time[datetime] (the only <time> in the article)")
    return facts


def _author(soup: BeautifulSoup, base: str | None) -> Facts:
    facts: Facts = {}
    for a in soup.find_all(["a", "link"], attrs={"rel": True}):
        rel = a.get("rel")
        rels = rel if isinstance(rel, list) else [rel]
        if "author" in [r.lower() for r in rels] and _visible(a):
            name = _clean(a.get_text(" "))
            if name:
                facts["author.name"] = Fact(name, "html:a[rel=author]")
                url = _absolute(base, a.get("href"))
                if url:
                    facts["author.url"] = Fact(url, "html:a[rel=author]@href")
                return facts
    holder = soup.find(attrs={"itemprop": "author"})
    if holder is not None and _visible(holder):
        name_el = holder.find(attrs={"itemprop": "name"}) or holder
        name = _clean(name_el.get_text(" "))
        if name:
            facts["author.name"] = Fact(name, "html:[itemprop=author]")
            link = holder.find("a", href=True)
            url = _absolute(base, link["href"]) if link else None
            if url:
                facts["author.url"] = Fact(url, "html:[itemprop=author] a@href")
            return facts
    name = _meta(soup, "name", "author")
    if name:
        facts["author.name"] = Fact(name, "html:meta[name=author]")
    return facts


def _search_template(soup: BeautifulSoup, base: str | None) -> Fact | None:
    for form in soup.find_all("form"):
        if not _visible(form):
            continue
        role = (form.get("role") or "").lower()
        field = form.find("input", attrs={"type": lambda v: v and v.lower() == "search"})
        if role != "search" and field is None:
            continue
        field = field or form.find("input", attrs={"name": True})
        name = field.get("name") if field else None
        action = _absolute(base, form.get("action"))
        if name and action and (form.get("method") or "get").lower() == "get" \
                and "?" not in action:
            return Fact(f"{action}?{name}={{search_term_string}}", "html:form[role=search]")
    return None


def facts_from_html(html: str, page_url: str | None = None) -> Facts:
    soup = BeautifulSoup(html, "lxml")
    facts: Facts = {}

    canonical = None
    for link in soup.find_all("link", attrs={"rel": True}):
        rel = link.get("rel")
        if "canonical" in [r.lower() for r in (rel if isinstance(rel, list) else [rel])]:
            canonical = _absolute(page_url, link.get("href"))
            break
    if canonical:
        facts["page.url"] = Fact(canonical, "html:link[rel=canonical]")
    elif page_url and is_http_url(page_url):
        facts["page.url"] = Fact(page_url, "input:page-url")
    url = facts["page.url"].value if "page.url" in facts else None
    base = url or page_url

    title = _clean(soup.title.get_text()) if soup.title else ""
    og_title = _meta(soup, "property", "og:title")
    h1 = next((_clean(h.get_text(" ")) for h in soup.find_all("h1")
               if _visible(h) and _clean(h.get_text(" "))), "")
    if title:
        facts["page.name"] = Fact(title, "html:title")
    elif og_title:
        facts["page.name"] = Fact(og_title, "html:meta[og:title]")
    if h1:
        facts["article.headline"] = Fact(h1, "html:h1")
    elif title:
        facts["article.headline"] = Fact(title, "html:title")

    desc = _meta(soup, "name", "description")
    if desc:
        facts["page.description"] = Fact(desc, "html:meta[description]")

    image = _absolute(base, _meta(soup, "property", "og:image"))
    where = "html:meta[og:image]"
    if not image:
        art = soup.find("article")
        img = art.find("img", src=True) if art else None
        image = _absolute(base, img["src"]) if img is not None and _visible(img) else None
        where = "html:article img"
    if image:
        facts["page.image"] = Fact(image, where)

    html_tag = soup.find("html")
    lang = _clean(html_tag.get("lang")) if html_tag else ""
    if lang:
        facts["page.language"] = Fact(lang, "html:html[lang]")

    crumbs = _breadcrumbs(soup, base, url)
    if crumbs:
        facts["page.breadcrumbs"] = crumbs
    facts.update(_dates(soup))
    facts.update(_author(soup, base))

    site_name = _meta(soup, "property", "og:site_name")
    if site_name:
        facts["site.name"] = Fact(site_name, "html:meta[og:site_name]")
    logo = _absolute(base, _meta(soup, "property", "og:logo"))
    if not logo:
        el = soup.find(attrs={"itemprop": "logo"})
        logo = _absolute(base, (el.get("src") or el.get("href") or el.get("content"))
                         if el is not None else None)
    if logo:
        facts["site.logo"] = Fact(logo, "html:og:logo/itemprop=logo")
    template = _search_template(soup, base)
    if template:
        facts["site.searchUrlTemplate"] = template
    return facts
