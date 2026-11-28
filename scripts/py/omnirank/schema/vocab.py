"""Bundled, minimal schema.org vocabulary used by the validator.

This is a SUBSET of schema.org, not the full vocabulary. It models the types this
package generates (with their property value types) plus a list of other common
type names so that real-world markup is not rejected for using them. Properties
outside the table are never called invalid (they are noted as unchecked), with
one exception: a wrong-case spelling of a known property.
"""
from __future__ import annotations

import math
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

PARENTS.update({
    "Product": "Thing", "Offer": "Intangible", "AggregateOffer": "Offer",
    "Rating": "Intangible", "AggregateRating": "Rating", "Brand": "Intangible",
    "Review": "CreativeWork", "Place": "Thing", "GeoCoordinates": "StructuredValue",
    "OpeningHoursSpecification": "StructuredValue", "VirtualLocation": "Intangible",
    "Event": "Thing", "Service": "Intangible", "WebAPI": "Service",
    "SoftwareApplication": "CreativeWork", "WebApplication": "SoftwareApplication",
    "MobileApplication": "SoftwareApplication", "SoftwareSourceCode": "CreativeWork",
    "Restaurant": "LocalBusiness", "Store": "LocalBusiness", "Hotel": "LocalBusiness",
    "Dentist": "LocalBusiness", "LegalService": "LocalBusiness",
    "RealEstateAgent": "LocalBusiness", "AutoRepair": "LocalBusiness",
    "HealthClub": "LocalBusiness", "BeautySalon": "LocalBusiness",
    "Physician": "LocalBusiness",
    "VideoObject": "MediaObject", "AudioObject": "MediaObject", "DataDownload": "MediaObject",
    "PodcastSeries": "CreativeWork", "PodcastEpisode": "CreativeWork", "Course": "CreativeWork",
    "CollegeOrUniversity": "EducationalOrganization", "School": "EducationalOrganization",
    "Quiz": "CreativeWork", "JobPosting": "Intangible", "MonetaryAmount": "StructuredValue",
    "QuantitativeValue": "StructuredValue", "PropertyValue": "StructuredValue",
    "HowTo": "CreativeWork", "Recipe": "HowTo", "HowToStep": "CreativeWork",
    "HowToSection": "CreativeWork", "NutritionInformation": "StructuredValue",
    "Book": "CreativeWork", "Movie": "CreativeWork", "Dataset": "CreativeWork",
    "DataCatalog": "CreativeWork", "QAPage": "WebPage", "Question": "CreativeWork",
    "Answer": "CreativeWork", "Comment": "CreativeWork",
    "DiscussionForumPosting": "CreativeWork", "APIReference": "TechArticle",
    "SpeakableSpecification": "Intangible",
})

PROPS["Thing"].update({
    "offers": ("node:Offer",), "aggregateRating": ("node:AggregateRating",),
    "review": ("node:Review",),
})
PROPS["CreativeWork"].update({
    "text": (T,), "creator": ("node:Person", "node:Organization"),
    "speakable": ("node:SpeakableSpecification",), "version": (T, N),
    "educationalLevel": (T,), "teaches": (T,), "provider": ("node:Organization", "node:Person"),
    "citation": (T, "node:CreativeWork"), "funder": ("node:Organization", "node:Person"),
    "position": (I,),
})
PROPS["MediaObject"].update({
    "uploadDate": (D,), "duration": (T,), "embedUrl": (U,), "expires": (D,),
    "transcript": (T,), "encodingFormat": (T,),
})
PROPS.update({
    "Product": {"sku": (T,), "gtin": (T,), "mpn": (T,), "brand": ("node:Brand", T),
                "color": (T,), "category": (T,)},
    "Offer": {"price": (N, T), "priceCurrency": (T,), "availability": (U,),
              "priceValidUntil": (D,), "itemCondition": (U,), "seller": ("node:Organization",)},
    "Rating": {"ratingValue": (N, T), "bestRating": (N, T), "worstRating": (N, T),
               "ratingCount": (I,), "reviewCount": (I,)},
    "Review": {"reviewRating": ("node:Rating",), "itemReviewed": ("node:Thing",),
               "reviewBody": (T,)},
    "Place": {"address": ("node:PostalAddress", T), "geo": ("node:GeoCoordinates",),
              "telephone": (T,)},
    "GeoCoordinates": {"latitude": (N, T), "longitude": (N, T)},
    "OpeningHoursSpecification": {"dayOfWeek": (U,), "opens": (T,), "closes": (T,),
                                  "validFrom": (D,), "validThrough": (D,)},
    "LocalBusiness": {"geo": ("node:GeoCoordinates",),
                      "openingHoursSpecification": ("node:OpeningHoursSpecification",),
                      "priceRange": (T,), "servesCuisine": (T,), "menu": (U, T),
                      "areaServed": (T,)},
    "VirtualLocation": {},
    "Event": {"startDate": (D,), "endDate": (D,), "previousStartDate": (D,),
              "location": ("node:Place", "node:VirtualLocation", T), "eventStatus": (U,),
              "eventAttendanceMode": (U,), "organizer": ("node:Organization", "node:Person"),
              "performer": ("node:Person", "node:Organization")},
    "Service": {"provider": ("node:Organization", "node:Person"), "serviceType": (T,),
                "areaServed": (T,)},
    "WebAPI": {"documentation": (U, "node:CreativeWork"), "termsOfService": (U,)},
    "SoftwareApplication": {"applicationCategory": (T,), "operatingSystem": (T,),
                            "softwareVersion": (T,), "downloadUrl": (U,),
                            "screenshot": (U, "node:ImageObject"), "fileSize": (T,),
                            "softwareRequirements": (T,), "featureList": (T,),
                            "releaseNotes": (U, T)},
    "SoftwareSourceCode": {"codeRepository": (U,), "programmingLanguage": (T,),
                           "runtimePlatform": (T,)},
    "PodcastSeries": {"webFeed": (U,)},
    "PodcastEpisode": {"partOfSeries": ("node:PodcastSeries",), "duration": (T,),
                       "audio": ("node:AudioObject",), "episodeNumber": (I,),
                       "associatedMedia": ("node:MediaObject",)},
    "Course": {"courseCode": (T,)},
    "Quiz": {"hasPart": ("node:Question",), "assesses": (T,)},
    "JobPosting": {"title": (T,), "datePosted": (D,), "validThrough": (D,),
                   "hiringOrganization": ("node:Organization",),
                   "jobLocation": ("node:Place",), "employmentType": (T,),
                   "baseSalary": ("node:MonetaryAmount",), "jobLocationType": (T,)},
    "MonetaryAmount": {"currency": (T,), "value": (N, T, "node:QuantitativeValue")},
    "QuantitativeValue": {"value": (N, T), "unitText": (T,), "minValue": (N,), "maxValue": (N,)},
    "PropertyValue": {"value": (N, T), "propertyID": (T,), "unitText": (T,)},
    "HowTo": {"step": ("node:HowToStep", "node:HowToSection"), "totalTime": (T,)},
    "Recipe": {"recipeIngredient": (T,),
               "recipeInstructions": (T, "node:HowToStep", "node:HowToSection"),
               "recipeYield": (T,), "prepTime": (T,), "cookTime": (T,),
               "recipeCategory": (T,), "recipeCuisine": (T,),
               "nutrition": ("node:NutritionInformation",), "video": ("node:VideoObject",)},
    "NutritionInformation": {"calories": (T,)},
    "HowToStep": {},
    "HowToSection": {"itemListElement": ("node:HowToStep",)},
    "Book": {"isbn": (T,), "bookFormat": (U,), "numberOfPages": (I,), "bookEdition": (T,),
             "workExample": ("node:Book",)},
    "Movie": {"director": ("node:Person",), "actor": ("node:Person",), "duration": (T,),
              "trailer": ("node:VideoObject",)},
    "Dataset": {"variableMeasured": (T, "node:PropertyValue"), "measurementTechnique": (T,),
                "temporalCoverage": (T,), "spatialCoverage": (T, "node:Place"),
                "distribution": ("node:DataDownload",),
                "includedInDataCatalog": ("node:DataCatalog",)},
    "Question": {"acceptedAnswer": ("node:Answer",), "suggestedAnswer": ("node:Answer",),
                 "answerCount": (I,), "upvoteCount": (I,)},
    "Answer": {"upvoteCount": (I,)},
    "DiscussionForumPosting": {"comment": ("node:Comment",), "commentCount": (I,)},
    "Comment": {"upvoteCount": (I,)},
    "TechArticle": {"proficiencyLevel": (T,)},
    "APIReference": {"programmingModel": (T,), "targetPlatform": (T,)},
    "SpeakableSpecification": {"cssSelector": (T,), "xpath": (T,)},
})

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


_NUM = re.compile(r"^-?[0-9]+(\.[0-9]+)?$")
_DURATION = re.compile(
    r"^P(?=[0-9T])([0-9]+Y)?([0-9]+M)?([0-9]+W)?([0-9]+D)?(T(?=[0-9])([0-9]+H)?([0-9]+M)?"
    r"([0-9]+(\.[0-9]+)?S)?)?$")
_TIME = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9])?$")


def is_number(value: object) -> bool:
    """A finite real number, or text holding one (``"19.99"``). Never a bool."""
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return math.isfinite(value)
    return isinstance(value, str) and bool(_NUM.match(value))


def is_duration(value: object) -> bool:
    """ISO 8601 duration such as ``PT1H30M`` or ``P1DT2H``."""
    return isinstance(value, str) and bool(_DURATION.match(value))


def is_time(value: object) -> bool:
    """24-hour ``HH:MM`` (optionally ``:SS``)."""
    return isinstance(value, str) and bool(_TIME.match(value))


def rating_problem(node: dict) -> str | None:
    """Why a Rating node's ``ratingValue`` is out of range, or None.

    The range is ``worstRating``..``bestRating`` with schema.org's defaults of 1 and 5.
    Values that are not numbers are left to the type checks.
    """
    def num(key, default):
        raw = node.get(key, default)
        if isinstance(raw, bool) or not is_number(raw):
            return None
        return float(raw)

    value, worst, best = num("ratingValue", None), num("worstRating", 1), num("bestRating", 5)
    if value is None or worst is None or best is None:
        return None
    if worst > best or not worst <= value <= best:
        return (f"ratingValue {node['ratingValue']} is outside the range {node.get('worstRating', 1)}"
                f" to {node.get('bestRating', 5)} (worstRating and bestRating default to 1 and 5)")
    return None
