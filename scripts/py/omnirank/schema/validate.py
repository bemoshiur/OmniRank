"""JSON-LD validator: ``invalid`` (structure/vocabulary) vs ``not_eligible``.

A document is *valid* when it has no ``invalid`` issues. ``not_eligible`` issues list
properties that Google's rich-result documentation requires or recommends for the type
and that are missing; valid markup that lacks them is "valid but not eligible". The
tables below were transcribed by hand on ELIGIBILITY_CHECKED_ON and are NOT
re-verified at runtime. Eligible markup is never a promise of a rich result.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from bs4 import BeautifulSoup

from ..html import find_ldjson_scripts
from .vocab import (
    KNOWN_TYPES,
    PARENTS,
    SCHEMA_CONTEXTS,
    ancestors,
    is_http_url,
    is_iso_date,
    is_subtype,
    props_for,
    rating_problem,
)

ELIGIBILITY_CHECKED_ON = "2026-11-29"

# Transcribed from Google Search Central structured-data pages on ELIGIBILITY_CHECKED_ON.
# A leading "a|b" means either property satisfies the entry. Dotted paths follow nodes.
ELIGIBILITY: dict[str, dict] = {
    "Article": {  # https://developers.google.com/search/docs/appearance/structured-data/article
        "required": [],
        "recommended": ["headline", "image", "datePublished", "dateModified", "author",
                        "author.name", "author.url|author.sameAs"],
    },
    "Organization": {  # .../structured-data/organization (subset of the recommended list)
        "required": [],
        "recommended": ["name", "url", "logo", "sameAs", "address", "contactPoint"],
    },
    "WebSite": {  # https://developers.google.com/search/docs/appearance/site-names
        "required": ["name", "url"],
        "recommended": ["alternateName"],
    },
    "ProfilePage": {  # .../structured-data/profile-page
        "required": ["mainEntity", "mainEntity.name"],
        "recommended": ["dateCreated", "dateModified"],
    },
}

_SD = "https://developers.google.com/search/docs/appearance/structured-data/"
# Catalog types, transcribed from the same pages on the same date (see ELIGIBILITY_SOURCES).
# Book (partner-only, Work/Edition split) and Quiz/Service/Podcast/media types without a
# Google page are deliberately NOT tabulated.
ELIGIBILITY.update({
    "Product": {  # .../structured-data/product-snippet
        "required": ["name", "review|aggregateRating|offers"],
        "recommended": ["aggregateRating", "offers", "review"],
    },
    "SoftwareApplication": {  # .../structured-data/software-app
        "required": ["name", "offers.price", "aggregateRating|review"],
        "recommended": ["applicationCategory", "operatingSystem"],
    },
    "LocalBusiness": {  # .../structured-data/local-business
        "required": ["name", "address"],
        "recommended": ["geo", "geo.latitude", "geo.longitude", "openingHoursSpecification",
                        "openingHoursSpecification.dayOfWeek",
                        "openingHoursSpecification.opens", "openingHoursSpecification.closes",
                        "priceRange", "telephone", "url"],
    },
    "Event": {  # .../structured-data/event
        "required": ["name", "startDate", "location", "location.address|location.name"],
        "recommended": ["description", "endDate", "eventStatus", "image", "offers",
                        "offers.availability", "offers.price", "offers.priceCurrency",
                        "offers.url", "organizer", "organizer.name", "performer",
                        "performer.name", "previousStartDate"],
    },
    "VideoObject": {  # .../structured-data/video
        "required": ["name", "thumbnailUrl", "uploadDate"],
        "recommended": ["contentUrl|embedUrl", "description", "duration",
                        "creator|author", "expires"],
    },
    "JobPosting": {  # .../structured-data/job-posting
        "required": ["datePosted", "description", "hiringOrganization", "jobLocation",
                     "title"],
        "recommended": ["baseSalary", "employmentType", "identifier", "jobLocationType",
                        "validThrough"],
    },
    "Recipe": {  # .../structured-data/recipe
        "required": ["image", "name"],
        "recommended": ["aggregateRating", "author", "cookTime", "datePublished",
                        "description", "keywords", "nutrition.calories", "prepTime",
                        "recipeCategory", "recipeCuisine", "recipeIngredient",
                        "recipeInstructions", "recipeYield", "totalTime", "video"],
    },
    "Movie": {  # .../structured-data/movie (carousel)
        "required": ["image", "name"],
        "recommended": ["aggregateRating", "dateCreated", "director", "review"],
    },
    "Dataset": {  # .../structured-data/dataset
        "required": ["description", "name"],
        "recommended": ["alternateName", "citation", "creator", "funder",
                        "hasPart|isPartOf", "identifier", "isAccessibleForFree", "keywords",
                        "license", "measurementTechnique", "sameAs", "spatialCoverage",
                        "temporalCoverage", "variableMeasured", "version", "url",
                        "includedInDataCatalog", "distribution", "distribution.contentUrl",
                        "distribution.encodingFormat"],
    },
    "QAPage": {  # .../structured-data/qapage
        "required": ["mainEntity", "mainEntity.name", "mainEntity.answerCount",
                     "mainEntity.acceptedAnswer|mainEntity.suggestedAnswer",
                     "mainEntity.acceptedAnswer.text|mainEntity.suggestedAnswer.text"],
        "recommended": ["mainEntity.author", "mainEntity.datePublished",
                        "mainEntity.text", "mainEntity.upvoteCount"],
    },
    "DiscussionForumPosting": {  # .../structured-data/discussion-forum
        "required": ["author", "author.name", "datePublished", "text|image|video"],
        "recommended": ["author.url", "comment", "commentCount", "creativeWorkStatus",
                        "dateModified", "headline", "image", "interactionStatistic",
                        "isPartOf", "sharedContent", "url", "video"],
    },
    "Review": {  # .../structured-data/review-snippet (a standalone Review)
        "required": ["author", "itemReviewed", "itemReviewed.name", "reviewRating",
                     "reviewRating.ratingValue"],
        "recommended": ["datePublished", "reviewRating.bestRating",
                        "reviewRating.worstRating"],
    },
})
# Nodes checked where they are nested (Product > Offer ...). Keyed by the nested type; the
# optional "parents" limits which parent types the rule applies to.
ELIGIBILITY_NESTED: dict[str, dict] = {
    "Offer": {  # .../structured-data/product-snippet (Offer)
        "parents": ("Product",),
        "required": ["price|priceSpecification.price"],
        "recommended": ["availability", "priceCurrency|priceSpecification.priceCurrency",
                        "priceValidUntil"],
    },
    "AggregateRating": {  # .../structured-data/review-snippet
        "required": ["ratingValue", "ratingCount|reviewCount"],
        "recommended": ["bestRating", "worstRating"],
    },
    "Review": {  # .../structured-data/review-snippet (nested: itemReviewed is the parent)
        "required": ["author", "reviewRating", "reviewRating.ratingValue"],
        "recommended": ["datePublished", "reviewRating.bestRating",
                        "reviewRating.worstRating"],
    },
}
# Google's June 2025 post lists these among the structured data features it phased out
# (Course info, Book actions, ...); its September 2025 update says the Course info page was
# removed. Verified on ELIGIBILITY_CHECKED_ON; no requirements are embedded for them.
RETIRED_SOURCE = "https://developers.google.com/search/blog/2025/06/simplifying-search-results"
ELIGIBILITY_RETIRED: dict[str, str] = {"Course": RETIRED_SOURCE, "Book": RETIRED_SOURCE}
RICH_RESULTS_ENDED = (
    "FAQPage and HowTo: Google ended FAQ rich results on 7 May 2026 and HowTo rich results "
    "are gone. This markup describes content structure only and is no rich-result promise. "
    "Sources, checked on 2026-11-29: https://developers.google.com/search/docs/appearance/structured-data/faqpage (FAQ), https://developers.google.com/search/blog/2023/08/howto-faq-changes (HowTo).")
ELIGIBILITY_SOURCES = {
    "Product": _SD + "product-snippet", "SoftwareApplication": _SD + "software-app",
    "LocalBusiness": _SD + "local-business", "Event": _SD + "event",
    "VideoObject": _SD + "video", "JobPosting": _SD + "job-posting",
    "Recipe": _SD + "recipe", "Movie": _SD + "movie",
    "Dataset": _SD + "dataset", "QAPage": _SD + "qapage",
    "DiscussionForumPosting": _SD + "discussion-forum", "Review": _SD + "review-snippet",
    "FAQPage": _SD + "faqpage (feature removed)",
    "Article": "https://developers.google.com/search/docs/appearance/structured-data/article",
    "Organization": "https://developers.google.com/search/docs/appearance/structured-data/organization",
    "WebSite": "https://developers.google.com/search/docs/appearance/site-names",
    "ProfilePage": "https://developers.google.com/search/docs/appearance/structured-data/profile-page",
    "BreadcrumbList": "https://developers.google.com/search/docs/appearance/structured-data/breadcrumb",
}


@dataclass(frozen=True)
class Issue:
    code: str
    path: str
    message: str
    property: str | None = None
    level: str | None = None  # "required" | "recommended" for not_eligible

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v is not None}


@dataclass
class ValidationReport:
    invalid: list[Issue] = field(default_factory=list)
    not_eligible: list[Issue] = field(default_factory=list)
    unrecognised: list[Issue] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    checked_on: str = ELIGIBILITY_CHECKED_ON

    @property
    def is_valid(self) -> bool:
        return not self.invalid

    def to_dict(self) -> dict:
        return {"valid": self.is_valid, "invalid": [i.to_dict() for i in self.invalid],
                "notEligible": [i.to_dict() for i in self.not_eligible],
                "unrecognised": [i.to_dict() for i in self.unrecognised],
                "notes": self.notes, "eligibilityCheckedOn": self.checked_on}


# --- extraction ----------------------------------------------------------------------


@dataclass
class Extracted:
    blocks: list = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def extract_jsonld(html: str) -> Extracted:
    out = Extracted()
    scripts = find_ldjson_scripts(BeautifulSoup(html, "lxml"))
    for n, tag in enumerate(scripts, start=1):
        try:
            out.blocks.append(json.loads(tag.string or tag.get_text() or ""))
        except (json.JSONDecodeError, RecursionError) as exc:
            out.errors.append(f"script {n} is not valid JSON: {exc}")
    return out


# --- structural validation ---------------------------------------------------------------


def _types(node: dict) -> list[str]:
    t = node.get("@type")
    return [t] if isinstance(t, str) else [x for x in t if isinstance(x, str)] \
        if isinstance(t, list) else []


KNOWN_BY_LOWER = {t.lower(): t for t in KNOWN_TYPES}


class _Checker:
    def __init__(self):
        self.report = ValidationReport()
        self.unchecked: set[str] = set()

    def bad(self, code, path, message, prop=None):
        self.report.invalid.append(Issue(code, path, message, prop))

    def context(self, ctx, path):
        values = ctx if isinstance(ctx, list) else [ctx]
        if ctx is None:
            self.bad("context.missing", path, "@context is missing; use https://schema.org")
        elif not any((isinstance(v, str) and v in SCHEMA_CONTEXTS)
                     or (isinstance(v, dict) and v.get("@vocab") in SCHEMA_CONTEXTS)
                     for v in values):
            self.bad("context.bad", path, f"@context {ctx!r} is not schema.org")

    def node(self, node, path, depth=0):
        if depth > 50:
            return
        types = _types(node)
        if not types:
            if set(node) != {"@id"}:
                self.bad("type.missing", path, "node has no @type")
            return
        for t in types:
            if t not in KNOWN_TYPES:
                fixed = KNOWN_BY_LOWER.get(t.lower())
                if fixed:
                    self.bad("type.case", path, f"unknown type {t!r}; did you mean {fixed!r}?")
                else:
                    self.report.unrecognised.append(Issue(
                        "type.unrecognised", path,
                        f"type {t!r} is not in OmniRank's bundled subset of schema.org, so it "
                        "was not checked (not treated as an error; verify at https://schema.org)"))
        modelled = next((t for t in types if t in PARENTS or t == "Thing"), None)
        if modelled is None:
            return
        if is_subtype(modelled, "Rating") and (why := rating_problem(node)):
            self.bad("value.range", f"{path}.ratingValue", why, "ratingValue")
        table = props_for(modelled)
        by_lower = {k.lower(): k for k in table}
        for prop, value in node.items():
            if prop.startswith("@"):
                continue
            where = f"{path}.{prop}"
            if prop not in table:
                if by_lower.get(prop.lower()):
                    self.bad("property.case", where,
                             f"unknown property {prop!r}; did you mean "
                             f"{by_lower[prop.lower()]!r}?", prop)
                else:
                    self.unchecked.add(prop)
                continue
            items = value if isinstance(value, list) else [value]
            for k, item in enumerate(items):
                self.value(item, table[prop], f"{where}[{k}]" if isinstance(value, list)
                           else where, prop, depth)

    def value(self, item, kinds, path, prop, depth):
        if isinstance(item, dict):
            wanted = [k[5:] for k in kinds if k.startswith("node:")]
            if not wanted:
                self.bad("value.type", path, f"{prop} must not be an object", prop)
                return
            if set(item) == {"@id"}:
                if not isinstance(item["@id"], str) or not item["@id"].strip():
                    self.bad("value.type", path, "@id reference must be a non-empty string", prop)
                return
            item_types = _types(item)
            modelled = [t for t in item_types if t in PARENTS]
            if modelled and not any(is_subtype(t, w) for t in modelled for w in wanted):
                self.bad("value.type", path, f"{prop} expects {' or '.join(wanted)}, got "
                         f"{', '.join(item_types)}", prop)
            self.node(item, path, depth + 1)
            return
        if isinstance(item, bool) or item is None or isinstance(item, list):
            self.bad("value.type", path, f"{prop} has an unusable value {item!r}", prop)
        elif isinstance(item, (int, float)):
            if "int" in kinds and isinstance(item, int) or "number" in kinds:
                return
            self.bad("value.type", path, f"{prop} expects {self.expect(kinds)}, got a number",
                     prop)
        elif isinstance(item, str):
            self.string(item, kinds, path, prop)

    @staticmethod
    def expect(kinds):
        return " or ".join(k.removeprefix("node:") for k in kinds)

    def string(self, item, kinds, path, prop):
        if "date" in kinds and "text" not in kinds:
            if not is_iso_date(item):
                self.bad("value.date", path, f"{prop} {item!r} is not an ISO 8601 date", prop)
        elif "url" in kinds and "text" not in kinds:
            if is_http_url(item):
                return
            if "node:" in "".join(kinds) and item.startswith("#"):
                return
            self.bad("value.url", path, f"{prop} {item!r} is not an absolute http(s) URL", prop)
        elif "text" in kinds:
            if not item.strip():
                self.bad("value.type", path, f"{prop} is empty", prop)
        elif "int" in kinds or "number" in kinds:
            self.bad("value.type", path, f"{prop} expects a number, got text", prop)
        else:
            self.bad("value.type", path, f"{prop} expects {self.expect(kinds)}, got text", prop)


# --- eligibility -----------------------------------------------------------------------------


def _resolve(value, by_id):
    if isinstance(value, dict) and set(value) == {"@id"}:
        return by_id.get(value["@id"])
    return value


def _lookup(node: dict, dotted: str, by_id: dict):
    current = [node]
    for part in dotted.split("."):
        nxt = []
        for n in current:
            n = _resolve(n, by_id)
            if not isinstance(n, dict):
                continue
            v = n.get(part)
            for item in (v if isinstance(v, list) else [v]):
                resolved = _resolve(item, by_id)
                if resolved not in (None, "", [], {}):
                    nxt.append(resolved)
        current = nxt
    return current


def _eligibility(checker: _Checker, nodes: list[tuple[dict, str]], by_id: dict):
    report = checker.report
    for node, path in nodes:
        for t in _types(node):
            chain = ancestors(t)
            key = next((c for c in chain if c in ELIGIBILITY or c == "BreadcrumbList"), None)
            if t in ("FAQPage", "HowTo") and RICH_RESULTS_ENDED not in report.notes:
                report.notes.append(RICH_RESULTS_ENDED)
            _nested(report, node, path, t, by_id)
            if t in ELIGIBILITY_RETIRED:
                note = (f"{t}: Google retired this rich result (see {ELIGIBILITY_RETIRED[t]}, "
                        f"checked on {ELIGIBILITY_CHECKED_ON}); the markup is still valid "
                        "schema.org and nothing was checked for eligibility")
                if note not in report.notes:
                    report.notes.append(note)
                continue
            if key is None:
                if t in PARENTS or t in KNOWN_TYPES:
                    note = (f"no Google rich-result requirements are embedded for {t}; "
                            "nothing was checked for eligibility")
                    if note not in report.notes:
                        report.notes.append(note)
                continue
            if key == "BreadcrumbList":
                _breadcrumb(report, node, path, by_id)
                continue
            for level in ("required", "recommended"):
                for entry in ELIGIBILITY[key][level]:
                    if not any(_lookup(node, alt, by_id) for alt in entry.split("|")):
                        report.not_eligible.append(Issue(
                            "eligibility.missing", path,
                            f"{t} is missing {entry!r} ({level} by Google's {key} "
                            f"documentation)", entry, level))


def _nested(report, node, path, parent_type, by_id, depth=0):
    """Check Offer/AggregateRating/Review nodes where they sit inside another node."""
    if depth > 10:
        return
    for prop, value in node.items():
        if prop.startswith("@"):
            continue
        for k, item in enumerate(value if isinstance(value, list) else [value]):
            if not isinstance(item, dict) or set(item) == {"@id"}:
                continue
            here = f"{path}.{prop}[{k}]" if isinstance(value, list) else f"{path}.{prop}"
            for t in _types(item):
                rule = ELIGIBILITY_NESTED.get(t)
                if rule and (not rule.get("parents")
                             or any(p in ancestors(parent_type) for p in rule["parents"])):
                    for level in ("required", "recommended"):
                        for entry in rule[level]:
                            if not any(_lookup(item, alt, by_id) for alt in entry.split("|")):
                                report.not_eligible.append(Issue(
                                    "eligibility.missing", here,
                                    f"{t} is missing {entry!r} ({level} by Google's "
                                    f"documentation for {t} inside {parent_type})",
                                    entry, level))
            nested_type = next(iter(_types(item)), parent_type)
            _nested(report, item, here, nested_type, by_id, depth + 1)


def _breadcrumb(report, node, path, by_id):
    items = _lookup(node, "itemListElement", by_id)
    if len(items) < 2:
        report.not_eligible.append(Issue(
            "eligibility.missing", path, "BreadcrumbList needs at least two ListItem "
            "entries (required by Google's breadcrumb documentation)", "itemListElement",
            "required"))
    for k, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        last = k == len(items) - 1
        for prop in ("position", "name") + (() if last else ("item",)):
            if prop == "name" and _lookup(item, "item.name", by_id):
                continue
            if not _lookup(item, prop, by_id):
                report.not_eligible.append(Issue(
                    "eligibility.missing", f"{path}.itemListElement[{k}]",
                    f"ListItem is missing {prop!r} (required by Google's breadcrumb "
                    "documentation)", prop, "required"))


# --- entry point ---------------------------------------------------------------------------------


def validate(jsonld: dict | list) -> ValidationReport:
    checker = _Checker()
    docs = jsonld if isinstance(jsonld, list) else [jsonld]
    nodes: list[tuple[dict, str]] = []
    by_id: dict = {}
    for n, doc in enumerate(docs):
        base = f"$[{n}]" if isinstance(jsonld, list) else "$"
        if not isinstance(doc, dict):
            checker.bad("structure.root", base, "JSON-LD must be an object")
            continue
        checker.context(doc.get("@context"), f"{base}.@context")
        if "@graph" in doc:
            graph = doc["@graph"]
            if not isinstance(graph, list):
                checker.bad("graph.type", f"{base}.@graph", "@graph must be an array")
                continue
            if not graph:
                checker.bad("graph.empty", f"{base}.@graph", "@graph has no nodes")
            members = [(g, f"{base}.@graph[{k}]") for k, g in enumerate(graph)]
        else:
            members = [(doc, base)]
        for member, path in members:
            if not isinstance(member, dict):
                checker.bad("structure.node", path, "graph entries must be objects")
                continue
            checker.node(member, path)
            nodes.append((member, path))
    seen: set[str] = set()
    for node, path in nodes:
        ident = node.get("@id")
        if isinstance(ident, str) and ident:
            if ident in seen:
                checker.bad("id.duplicate", path, f"duplicate @id {ident!r} in the document")
            seen.add(ident)
            by_id.setdefault(ident, node)
    if checker.report.is_valid or nodes:
        _eligibility(checker, nodes, by_id)
    report = checker.report
    if checker.unchecked:
        report.notes.append("properties outside OmniRank's bundled vocabulary subset were not "
                            "checked: " + ", ".join(sorted(checker.unchecked)))
    report.notes.append(
        f"Eligibility tables were transcribed on {ELIGIBILITY_CHECKED_ON} from Google's "
        "documentation and were not re-verified at runtime; meeting them does not promise a "
        "rich result.")
    return report
