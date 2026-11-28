"""JSON-LD generators. Every property goes through :class:`~omnirank.schema.gate.Gate`."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field

from .gate import Fact, Gap, Gate
from .vocab import is_http_url

CONTEXT = "https://schema.org"
ORG_TYPES = ("Organization", "Corporation", "NGO")
PAGE_TYPES = ("WebPage", "AboutPage", "ContactPage", "CollectionPage", "ProfilePage")
ARTICLE_TYPES = ("Article", "BlogPosting", "NewsArticle")
TYPES = frozenset({*ORG_TYPES, "WebSite", *PAGE_TYPES, *ARTICLE_TYPES, "Person",
                   "BreadcrumbList"})


@dataclass
class SchemaResult:
    jsonld: dict
    omitted: list[Gap] = field(default_factory=list)
    sources: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    evidence: str = "[standard]"

    @property
    def required_gaps(self) -> list[Gap]:
        return [g for g in self.omitted if g.required]

    def to_dict(self) -> dict:
        return {"jsonld": self.jsonld, "omitted": [g.to_dict() for g in self.omitted],
                "sources": self.sources, "script": render_script_tag(self.jsonld),
                "notes": self.notes, "evidence": self.evidence}


def dump_jsonld(jsonld: dict) -> str:
    """Pretty JSON with ``<`` escaped as ``\\u003c`` (and U+2028/9), safe to paste into HTML."""
    body = json.dumps(jsonld, ensure_ascii=False, indent=2)
    return body.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace(
        "\u2029", "\\u2029")


def render_script_tag(jsonld: dict) -> str:
    """One ``<script type="application/ld+json">`` block, safe to inline in HTML.

    ``<`` is written as the JSON escape ``\\u003c`` so no string value can close the
    tag; any JSON parser reads it back unchanged. Non-ASCII text stays literal.
    """
    body = dump_jsonld(jsonld)
    return f'<script type="application/ld+json">\n{body}\n</script>'


def _slug(name: str) -> str:
    name = unicodedata.normalize("NFC", name)
    ascii_slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if ascii_slug and name.isascii():
        return ascii_slug
    return "p" + hashlib.sha1(name.encode("utf-8")).hexdigest()[:10]


class _Build:
    def __init__(self, facts: Mapping[str, Fact]):
        self.f = dict(facts)
        self.g = Gate()
        self.ids: dict[str, str] = {}

    # -- shared facts -----------------------------------------------------------
    def root_fact(self) -> Fact | None:
        if "site.url" in self.f:
            return self.f["site.url"]
        page = self.f.get("page.url")
        if page:
            from .extract import origin
            o = origin(page.value)
            if o:
                return Fact(o, f"derived:origin of page.url ({page.where})")
        return None

    def root(self) -> str | None:
        fact = self.root_fact()
        return fact.value.rstrip("/") + "/" if fact and is_http_url(fact.value) else None

    def ref(self, node: dict, scope: str, prop: str, key: str, from_: str) -> None:
        if key in self.ids:
            self.g.derive(node, scope, prop, {"@id": self.ids[key]}, from_=from_)

    # -- nodes ------------------------------------------------------------------
    def organization(self, scope: str, required: bool) -> dict | None:
        root_fact, root = self.root_fact(), self.root()
        node: dict = {"@type": scope}
        ok = self.g.emit(node, scope, "name", self.f.get("site.name"), required=required)
        url_ok = self.g.emit(node, scope, "url", root_fact, required=required, kind="url")
        if not (ok and url_ok and root):
            return None
        node["@id"] = root + "#organization"
        self.g.emit(node, scope, "legalName", self.f.get("site.legalName"))
        self.g.emit(node, scope, "logo", self.f.get("site.logo"), kind="url")
        self.g.emit(node, scope, "sameAs", self.f.get("site.sameAs"), kind="urls")
        addr = self.f.get("site.address")
        if addr:
            names = {"street": "streetAddress", "city": "addressLocality",
                     "region": "addressRegion", "postalCode": "postalCode",
                     "country": "addressCountry"}
            sub: dict = {"@type": "PostalAddress"}
            for key, prop in names.items():
                self.g.emit(sub, scope, prop, Fact(addr.value[key], addr.where)
                            if key in addr.value else None, path=f"address.{prop}")
            if len(sub) > 1:
                node["address"] = sub
        else:
            self.g.gap(f"{scope}.address", "no address in the config (nap) or on the page")
        contact: dict = {"@type": "ContactPoint"}
        self.g.emit(contact, scope, "telephone", self.f.get("site.phone"),
                    path="contactPoint.telephone")
        self.g.emit(contact, scope, "email", self.f.get("site.email"),
                    path="contactPoint.email")
        if len(contact) > 1:
            node["contactPoint"] = contact
        self.ids["organization"] = node["@id"]
        return node

    def website(self, required: bool) -> dict | None:
        scope, root = "WebSite", self.root()
        node: dict = {"@type": scope}
        name_ok = self.g.emit(node, scope, "name", self.f.get("site.name"), required=required)
        url_ok = self.g.emit(node, scope, "url", self.root_fact(), required=required,
                             kind="url")
        if not (name_ok and url_ok and root):
            return None
        node["@id"] = root + "#website"
        self.ref(node, scope, "publisher", "organization", "site.name")
        template = self.f.get("site.searchUrlTemplate")
        if template:
            target: dict = {"@type": "EntryPoint"}
            if self.g.emit(target, scope, "urlTemplate", template, kind="url",
                           path="potentialAction.target.urlTemplate"):
                action = {"@type": "SearchAction", "target": target}
                self.g.derive(action, scope, "query-input",
                              "required name=search_term_string", from_="site.searchUrlTemplate",
                              path="potentialAction.query-input")
                node["potentialAction"] = action
        else:
            self.g.gap("WebSite.potentialAction",
                       "no site-search form found, so no SearchAction is emitted")
        self.ids["website"] = node["@id"]
        return node

    def person(self, scope: str, required: bool) -> dict | None:
        node: dict = {"@type": scope}
        if not any(k.startswith("author.") for k in self.f):
            self.g.gap("Person.name", "no author found on the page, config or frontmatter",
                       required)
            return None
        if not self.g.emit(node, scope, "name", self.f.get("author.name"), required=True):
            return None
        base = self.f["author.url"].value if "author.url" in self.f else None
        if base and is_http_url(base):
            node["@id"] = base.split("#")[0] + "#person"
        else:
            page = self.f.get("page.url")
            anchor = page.value if page and is_http_url(page.value) else self.root()
            if not anchor:
                self.g.gap("Person.@id", "no author URL, page URL or site URL to build a "
                           "stable @id from", True)
                return None
            node["@id"] = f"{anchor.split('#')[0]}#person-{_slug(node['name'])}"
        self.g.emit(node, scope, "url", self.f.get("author.url"), kind="url")
        self.g.emit(node, scope, "jobTitle", self.f.get("author.jobTitle"))
        self.g.emit(node, scope, "sameAs", self.f.get("author.sameAs"), kind="urls")
        works = self.f.get("author.worksFor")
        site_name = self.f.get("site.name")
        if works and isinstance(works.value, str) and works.value.strip():
            if site_name and works.value.strip() == site_name.value and \
                    "organization" in self.ids:
                self.ref(node, scope, "worksFor", "organization", "author.worksFor")
            else:
                org: dict = {"@type": "Organization"}
                if self.g.emit(org, scope, "name", works, path="worksFor.name"):
                    node["worksFor"] = org
        self.ids["person"] = node["@id"]
        return node

    def breadcrumb(self, required: bool) -> dict | None:
        scope, page = "BreadcrumbList", self.f.get("page.url")
        node: dict = {"@type": scope}
        crumbs = self.f.get("page.breadcrumbs")
        if not page or not is_http_url(page.value):
            self.g.gap("BreadcrumbList.url", "no page URL to build the @id from", required)
            return None
        if not crumbs:
            self.g.gap("BreadcrumbList.itemListElement",
                       "no visible breadcrumb navigation found on the page", required)
            return None
        items = []
        for pos, crumb in enumerate(crumbs.value, start=1):
            item: dict = {"@type": "ListItem"}
            self.g.derive(item, scope, "position", pos, from_="breadcrumb order",
                          path="itemListElement.position")
            name = self.g.emit(item, scope, "name", Fact(crumb.get("name"), crumbs.where),
                               path="itemListElement.name")
            link = self.g.emit(item, scope, "item", Fact(crumb.get("url"), crumbs.where),
                               kind="url", path="itemListElement.item")
            if not (name and link):
                self.g.gap("BreadcrumbList.itemListElement",
                           "trail dropped: an entry lacks a visible name or link", required)
                return None
            items.append(item)
        node["@id"] = page.value + "#breadcrumb"
        node["itemListElement"] = items
        self.g.sources["BreadcrumbList.itemListElement"] = crumbs.where
        self.ids["breadcrumb"] = node["@id"]
        return node

    def webpage(self, scope: str, required: bool) -> dict | None:
        node: dict = {"@type": scope}
        if not self.g.emit(node, scope, "url", self.f.get("page.url"), required=True,
                           kind="url"):
            return None
        node["@id"] = node["url"].split("#")[0] + "#webpage"
        self.g.emit(node, scope, "name", self.f.get("page.name"))
        self.g.emit(node, scope, "description", self.f.get("page.description"))
        self.g.emit(node, scope, "inLanguage", self.f.get("page.language"))
        self.ref(node, scope, "isPartOf", "website", "site.name")
        self.ref(node, scope, "breadcrumb", "breadcrumb", "page.breadcrumbs")
        if scope == "ProfilePage":
            self.g.emit(node, scope, "dateCreated", self.f.get("article.datePublished"),
                        kind="date")
            self.g.emit(node, scope, "dateModified", self.f.get("article.dateModified"),
                        kind="date")
            if "person" in self.ids:
                self.ref(node, scope, "mainEntity", "person", "author.name")
            else:
                self.g.gap("ProfilePage.mainEntity", "no person on the page to be the "
                           "subject of the profile", True)
        self.ids["webpage"] = node["@id"]
        return node

    def article(self, scope: str) -> dict | None:
        node: dict = {"@type": scope}
        scratch: dict = {}
        url_ok = self.g.emit(scratch, scope, "url", self.f.get("page.url"), required=True,
                             kind="url")
        head_ok = self.g.emit(node, scope, "headline", self.f.get("article.headline"),
                              required=True)
        if not (url_ok and head_ok):
            return None
        node["@id"] = scratch["url"].split("#")[0] + "#article"
        self.g.sources.pop(f"{scope}.url", None)  # url only seeded the @id
        self.g.emit(node, scope, "description", self.f.get("page.description"))
        self.g.emit(node, scope, "image", self.f.get("page.image"), kind="url")
        self.g.emit(node, scope, "datePublished", self.f.get("article.datePublished"),
                    kind="date")
        self.g.emit(node, scope, "dateModified", self.f.get("article.dateModified"),
                    kind="date")
        if "person" in self.ids:
            self.ref(node, scope, "author", "person", "author.name")
        else:
            self.g.gap("Article.author", "no author found on the page, config or frontmatter")
        self.ref(node, scope, "publisher", "organization", "site.name")
        self.ref(node, scope, "isPartOf", "webpage", "page.url")
        self.ref(node, scope, "mainEntityOfPage", "webpage", "page.url")
        self.ids["article"] = node["@id"]
        return node


def generate(type_: str, source: Mapping[str, Fact]) -> SchemaResult:
    """Build one ``@graph`` of linked entities for ``type_`` from sourced facts.

    ``source`` maps fact keys to :class:`Fact`; nothing outside it can reach the output.
    """
    from .catalog import CATALOG_TYPES, generate_catalog

    if type_ in CATALOG_TYPES:
        return generate_catalog(type_, source)
    if type_ not in TYPES:
        raise ValueError(f"unsupported type {type_!r}; choose one of {sorted(TYPES)}")
    b = _Build(source)
    nodes: dict[str, dict | None] = {}

    if type_ in ORG_TYPES:
        nodes["org"] = b.organization(type_, required=True)
    elif type_ == "WebSite":
        nodes["org"] = b.organization("Organization", required=False)
        nodes["site"] = b.website(required=True)
    elif type_ == "Person":
        nodes["org"] = None
        nodes["person"] = b.person("Person", required=True)
    else:  # page, article and breadcrumb graphs link to the whole site entity
        nodes["org"] = b.organization("Organization", required=True)
        nodes["site"] = b.website(required=True)
        if type_ in ARTICLE_TYPES or type_ == "ProfilePage":
            nodes["person"] = b.person("Person", required=type_ == "ProfilePage")
        nodes["crumbs"] = b.breadcrumb(required=type_ == "BreadcrumbList")
        if type_ != "BreadcrumbList":
            nodes["page"] = b.webpage("WebPage" if type_ in ARTICLE_TYPES else type_,
                                      required=True)
        if type_ in ARTICLE_TYPES:
            nodes["article"] = b.article(type_)

    order = ("org", "site", "page", "article", "person", "crumbs")
    graph = [nodes[k] for k in order if nodes.get(k)]
    return SchemaResult({"@context": CONTEXT, "@graph": graph}, b.g.omitted, b.g.sources)
