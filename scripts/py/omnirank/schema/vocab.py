"""Bundled, minimal schema.org vocabulary used by the validator.

This is a SUBSET of schema.org, not the full vocabulary. It models the types this
package generates (with their property value types) plus a list of other common
type names so that real-world markup is not rejected for using them. Properties
outside the table are never called invalid (they are noted as unchecked), with
one exception: a wrong-case spelling of a known property.
"""
from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import urlparse

SCHEMA_CONTEXTS = frozenset({
    "https://schema.org", "http://schema.org", "https://schema.org/", "http://schema.org/"})

# child -> parent, for the types whose properties are modelled below.
PARENTS: dict[str, str] = {
    "Organization": "Thing", "Person": "Thing", "CreativeWork": "Thing",
    "Intangible": "Thing", "Action": "Thing",
    "Corporation": "Organization", "NGO": "Organization", "LocalBusiness": "Organization",
    "NewsMediaOrganization": "Organization", "EducationalOrganization": "Organization",
    "MedicalOrganization": "Organization", "ProfessionalService": "LocalBusiness",
    "WebSite": "CreativeWork", "WebPage": "CreativeWork", "Article": "CreativeWork",
    "MediaObject": "CreativeWork", "ImageObject": "MediaObject",
    "AboutPage": "WebPage", "ContactPage": "WebPage", "CollectionPage": "WebPage",
    "ProfilePage": "WebPage", "FAQPage": "WebPage",
    "BlogPosting": "Article", "NewsArticle": "Article", "TechArticle": "Article",
    "ItemList": "Intangible", "BreadcrumbList": "ItemList", "ListItem": "Intangible",
    "StructuredValue": "Intangible", "ContactPoint": "StructuredValue",
    "PostalAddress": "ContactPoint", "EntryPoint": "Intangible",
    "SearchAction": "Action",
}

T, U, D, I, N = "text", "url", "date", "int", "number"
IMG = (U, "node:ImageObject")

# Property -> accepted value kinds, declared on the type that introduces it.
PROPS: dict[str, dict[str, tuple[str, ...]]] = {
    "Thing": {
        "name": (T,), "url": (U,), "description": (T,), "alternateName": (T,),
        "image": IMG, "sameAs": (U,), "identifier": (T, U, "node:Thing"),
        "potentialAction": ("node:Action",), "mainEntityOfPage": ("node:CreativeWork", U),
    },
    "CreativeWork": {
        "inLanguage": (T,), "datePublished": (D,), "dateModified": (D,), "dateCreated": (D,),
        "headline": (T,), "author": ("node:Person", "node:Organization", T),
        "publisher": ("node:Organization", "node:Person"),
        "isPartOf": ("node:CreativeWork", U), "about": ("node:Thing", T),
        "keywords": (T,), "thumbnailUrl": (U,), "license": (U, "node:CreativeWork"),
        "breadcrumb": ("node:BreadcrumbList", T), "mainEntity": ("node:Thing",),
        "primaryImageOfPage": ("node:ImageObject",), "articleSection": (T,),
        "wordCount": (I,),
    },
    "Organization": {
        "legalName": (T,), "logo": IMG, "address": ("node:PostalAddress", T),
        "contactPoint": ("node:ContactPoint",), "email": (T,), "telephone": (T,),
        "foundingDate": (D,), "parentOrganization": ("node:Organization",),
        "employee": ("node:Person",),
    },
    "Person": {
        "jobTitle": (T,), "worksFor": ("node:Organization",), "email": (T,),
        "telephone": (T,), "address": ("node:PostalAddress", T), "givenName": (T,),
        "familyName": (T,), "affiliation": ("node:Organization",),
    },
    "ItemList": {"itemListElement": ("node:ListItem", T, "node:Thing"), "numberOfItems": (I,)},
    "ListItem": {"position": (I,), "item": ("node:Thing", U)},
    "ContactPoint": {"contactType": (T,), "areaServed": (T,), "availableLanguage": (T,),
                     "email": (T,), "telephone": (T,)},
    "PostalAddress": {"streetAddress": (T,), "addressLocality": (T,), "addressRegion": (T,),
                      "postalCode": (T,), "addressCountry": (T,)},
    "SearchAction": {"target": ("node:EntryPoint", U, T),
                     "query-input": (T, "node:Thing")},
    "EntryPoint": {"urlTemplate": (T,), "actionPlatform": (T, U)},
    "MediaObject": {"contentUrl": (U,), "width": (I, N, "node:Thing"),
                    "height": (I, N, "node:Thing"), "caption": (T,)},
}

# Other well-known schema.org type names: accepted as "known", properties unchecked.
_OTHER_TYPE_NAMES = """
Product Offer AggregateOffer AggregateRating Review Rating Brand Event Place LocalBusiness
Restaurant Store Hotel Recipe Book Movie Course Dataset VideoObject AudioObject
SoftwareApplication WebApplication MobileApplication SoftwareSourceCode JobPosting Service
Question Answer QAPage HowTo HowToStep HowToSection FAQPage DiscussionForumPosting Comment
Thing Intangible Action CreativeWork ImageGallery MusicRecording PodcastSeries PodcastEpisode
Quiz EducationalOrganization CollegeOrUniversity School GovernmentOrganization
OnlineBusiness OnlineStore Airline Corporation NGO ProfessionalService MedicalOrganization
NewsMediaOrganization SportsOrganization Country City AdministrativeArea GeoCoordinates
GeoShape OpeningHoursSpecification PropertyValue QuantitativeValue MonetaryAmount
PriceSpecification Duration Language Audience WebAPI APIReference SpeakableSpecification
Clip Photograph Article Report ScholarlyArticle Blog Series Episode CreativeWorkSeries
TVSeries Game VideoGame Painting Sculpture Map Menu MenuItem Occupation Role
Date DateTime Text URL Number Integer Boolean Time ContactPoint PostalAddress
"""
OTHER_TYPES = frozenset(re.findall(r"\w+", _OTHER_TYPE_NAMES))

KNOWN_TYPES = frozenset(PARENTS) | frozenset(OTHER_TYPES) | {"Thing"}


def ancestors(type_name: str) -> list[str]:
    """The type followed by its modelled ancestors, nearest first."""
    chain = [type_name]
    while chain[-1] in PARENTS:
        chain.append(PARENTS[chain[-1]])
    return chain


def is_subtype(type_name: str, parent: str) -> bool:
    return parent in ancestors(type_name)


def props_for(type_name: str) -> dict[str, tuple[str, ...]]:
    merged: dict[str, tuple[str, ...]] = {}
    for t in reversed(ancestors(type_name)):
        merged.update(PROPS.get(t, {}))
    return merged


_DATE = re.compile(
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}"
    r"(T[0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]+)?)?(Z|[+-][0-9]{2}:[0-9]{2})?)?$")


def is_iso_date(value: object) -> bool:
    """ISO 8601 date or date-time (ASCII digits only), with a real calendar value."""
    if not isinstance(value, str) or not _DATE.match(value):
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def is_http_url(value: object) -> bool:
    if not isinstance(value, str) or not value or value != value.strip():
        return False
    if any(ch.isspace() or ord(ch) < 32 for ch in value):
        return False
    parts = urlparse(value)
    return parts.scheme in ("http", "https") and bool(parts.netloc)
