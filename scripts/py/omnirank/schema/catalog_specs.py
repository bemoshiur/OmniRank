"""Declarative specs for the catalog types (spec section 6 generator table).

A spec lists the properties a generator may emit and where a missing page-level value
may fall back to (``fb``: a key of the page/config facts). Nothing here carries a value:
every value still has to come from a recorded source through the gate.

Property kinds: text, texts, url, urls, date, int, number, duration, time, enum.
"""
from __future__ import annotations

from dataclasses import dataclass

# Allowed values for enum properties: (names, written as a schema.org URL?)
ENUMS: dict[str, tuple[tuple[str, ...], bool]] = {
    "availability": (("InStock", "OutOfStock", "PreOrder", "BackOrder", "SoldOut",
                      "LimitedAvailability", "OnlineOnly", "InStoreOnly", "Discontinued",
                      "PreSale"), True),
    "itemCondition": (("NewCondition", "UsedCondition", "RefurbishedCondition",
                       "DamagedCondition"), True),
    "eventStatus": (("EventScheduled", "EventCancelled", "EventPostponed",
                     "EventRescheduled", "EventMovedOnline"), True),
    "eventAttendanceMode": (("OfflineEventAttendanceMode", "OnlineEventAttendanceMode",
                             "MixedEventAttendanceMode"), True),
    "bookFormat": (("Hardcover", "Paperback", "EBook", "AudiobookFormat", "GraphicNovel"),
                   True),
    "dayOfWeek": (("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday",
                   "Sunday"), True),
    "employmentType": (("FULL_TIME", "PART_TIME", "CONTRACTOR", "TEMPORARY", "INTERN",
                        "VOLUNTEER", "PER_DIEM", "OTHER"), False),
    "jobLocationType": (("TELECOMMUTE",), False),
}


@dataclass(frozen=True)
class P:
    """A scalar property."""

    name: str
    kind: str = "text"
    req: bool = False       # Google requires it: a missing one is a required gap
    fb: str | None = None   # page/config fact to fall back to (never a default value)
    vis: str | None = None  # "soft": must be in the page text when we have it; "strict": always


@dataclass(frozen=True)
class C:
    """A nested node."""

    name: str
    type: str
    props: tuple = ()
    many: bool = False
    needs: tuple = ()       # each entry "a" or "a|b": the node is dropped if none is present
    req: bool = False
    scalar: str | None = None  # a bare text value fills this property of the child


@dataclass(frozen=True)
class Spec:
    type: str
    members: tuple
    ident: tuple = ("name",)   # the node is not emitted without these
    evidence: str = "[standard]"
    notes: tuple = ()
    page_only: bool = False    # needs a rendered page, never frontmatter/data alone


POSTAL = C("address", "PostalAddress", (
    P("streetAddress", fb="site.address.street"), P("addressLocality", fb="site.address.city"),
    P("addressRegion", fb="site.address.region"), P("postalCode", fb="site.address.postalCode"),
    P("addressCountry", fb="site.address.country"),
), needs=("streetAddress|addressLocality|addressRegion|postalCode|addressCountry",), req=True)
# For places that are not the site's own business (an event venue, a job site) the config
# address is NOT a source: it would put the site's address on someone else's location.
POSTAL_OWN_DATA = C("address", "PostalAddress", (
    P("streetAddress"), P("addressLocality"), P("addressRegion"), P("postalCode"),
    P("addressCountry"),
), needs=("streetAddress|addressLocality|addressRegion|postalCode|addressCountry",), req=True)
GEO = C("geo", "GeoCoordinates", (P("latitude", "number"), P("longitude", "number")),
        needs=("latitude", "longitude"))
HOURS = C("openingHoursSpecification", "OpeningHoursSpecification", (
    P("dayOfWeek", "enum"), P("opens", "time"), P("closes", "time"),
    P("validFrom", "date"), P("validThrough", "date")),
    many=True, needs=("dayOfWeek", "opens", "closes"))
RATING = C("aggregateRating", "AggregateRating", (
    P("ratingValue", "number", vis="soft"), P("bestRating", "number"), P("worstRating", "number"),
    P("ratingCount", "int", vis="soft"), P("reviewCount", "int", vis="soft")),
    needs=("ratingValue", "ratingCount|reviewCount"))
REVIEW = C("review", "Review", (
    P("reviewBody", vis="soft"), P("datePublished", "date"),
    C("author", "Person", (P("name", vis="soft"), P("url", "url")), needs=("name",),
      scalar="name"),
    C("reviewRating", "Rating", (P("ratingValue", "number", vis="soft"),
                                 P("bestRating", "number"), P("worstRating", "number")),
      needs=("ratingValue",))),
    many=True, needs=("author", "reviewRating"))
OFFER = C("offers", "Offer", (
    P("price", "number", vis="soft"), P("priceCurrency"), P("availability", "enum"),
    P("url", "url"), P("priceValidUntil", "date"), P("itemCondition", "enum")),
    many=True, needs=("price",))
PERSON = lambda name, **kw: C(name, "Person", (P("name"), P("url", "url")),
                              needs=("name",), scalar="name", **kw)
ORG = lambda name, **kw: C(name, "Organization", (P("name"), P("url", "url")),
                           needs=("name",), scalar="name", **kw)
LOCATION = C("location", "Place", (P("name"), POSTAL_OWN_DATA), needs=("name|address",), req=True)

_BUSINESS = (
    P("name", req=True, fb="site.name"), P("description", fb="page.description"),
    P("url", "url", fb="page.url"), P("image", "urls", fb="page.image"),
    P("telephone", fb="site.phone"), P("email", fb="site.email"), P("priceRange"),
    P("servesCuisine"), P("menu", "url"), POSTAL, GEO, HOURS, RATING, REVIEW,
)

_SOFTWARE = (
    P("name", req=True, fb="article.headline"), P("description", fb="page.description"),
    P("image", "urls", fb="page.image"), P("url", "url"), P("applicationCategory"),
    P("operatingSystem"), P("softwareVersion"), P("downloadUrl", "url"),
    P("screenshot", "urls"), P("datePublished", "date", fb="article.datePublished"),
    P("license", "url"), P("featureList", "texts"), P("releaseNotes", "url"),
    OFFER, RATING, REVIEW, ORG("publisher"),
)

_Q_ANSWER = lambda: C("acceptedAnswer", "Answer", (
    P("text", vis="strict"), P("url", "url"), P("datePublished", "date"),
    P("upvoteCount", "int"), PERSON("author")), needs=("text",))
_Q_SUGGESTED = lambda: C("suggestedAnswer", "Answer", (
    P("text", vis="strict"), P("url", "url"), P("datePublished", "date"),
    P("upvoteCount", "int"), PERSON("author")), many=True, needs=("text",))

_STEP = C("step", "HowToStep", (P("text", vis="strict"), P("name", vis="strict"),
                                 P("url", "url"), P("image", "urls")),
          many=True, needs=("text",))

_ARTICLE_COMMON = (
    P("headline", req=True, fb="article.headline"), P("description", fb="page.description"),
    P("image", "urls", fb="page.image"), P("datePublished", "date", fb="article.datePublished"),
    P("dateModified", "date", fb="article.dateModified"),
    C("author", "Person", (P("name", fb="author.name"), P("url", "url", fb="author.url")),
      needs=("name",), scalar="name"),
    P("inLanguage", fb="page.language"), P("keywords"),
)


def _video_members():
    return (
        P("name", req=True, fb="article.headline"), P("description", fb="page.description"),
        P("thumbnailUrl", "urls", req=True),
        P("uploadDate", "date", req=True), P("contentUrl", "url"), P("embedUrl", "url"),
        P("duration", "duration"), P("expires", "date"), ORG("publisher"),
    )


SPECS: dict[str, Spec] = {}


def _add(spec: Spec) -> None:
    SPECS[spec.type] = spec


_add(Spec("Product", (
    P("name", req=True, fb="article.headline"), P("description", fb="page.description"),
    P("image", "urls", fb="page.image"), P("sku"), P("gtin"), P("mpn"), P("color"),
    P("category"), C("brand", "Brand", (P("name"),), needs=("name",), scalar="name"),
    OFFER, RATING, REVIEW,
), notes=(("Offer, AggregateRating and Review nodes are emitted only from price/rating/"
          "review data that exists in the source; none is ever created."),)))
for _t in ("SoftwareApplication", "WebApplication", "MobileApplication"):
    _add(Spec(_t, _SOFTWARE))
_add(Spec("SoftwareSourceCode", (
    P("name", req=True, fb="article.headline"), P("description", fb="page.description"),
    P("codeRepository", "url"), P("programmingLanguage"), P("runtimePlatform"),
    P("license", "url"), P("version"), P("datePublished", "date", fb="article.datePublished"),
    ORG("author"),
)))
for _t in ("LocalBusiness", "Restaurant", "Store", "Hotel", "Dentist", "LegalService",
           "RealEstateAgent", "AutoRepair", "HealthClub", "BeautySalon", "Physician",
           "ProfessionalService"):
    _add(Spec(_t, _BUSINESS))
_add(Spec("Service", (
    P("name", req=True, fb="article.headline"), P("description", fb="page.description"),
    P("serviceType"), P("areaServed"), P("image", "urls", fb="page.image"),
    ORG("provider"), OFFER,
)))
_add(Spec("Event", (
    P("name", req=True, fb="article.headline"), P("startDate", "date", req=True),
    P("endDate", "date"), P("previousStartDate", "date"), P("description", fb="page.description"),
    P("image", "urls", fb="page.image"), P("eventStatus", "enum"),
    P("eventAttendanceMode", "enum"), LOCATION, OFFER, ORG("organizer"),
    PERSON("performer", many=True),
), notes=(("startDate and endDate are never defaulted or inferred; an Event without a "
          "real date in the source gets a required gap."),)))
_add(Spec("VideoObject", _video_members()))
_add(Spec("AudioObject", (
    P("name", req=True, fb="article.headline"), P("description", fb="page.description"),
    P("contentUrl", "url"), P("embedUrl", "url"), P("duration", "duration"),
    P("uploadDate", "date"), P("encodingFormat"), P("transcript", vis="strict"),
)))
_add(Spec("ImageObject", (
    P("name", fb="article.headline"), P("contentUrl", "url", req=True),
    P("caption"), P("description", fb="page.description"), P("uploadDate", "date"),
    P("license", "url"), ORG("creator"),
), ident=("contentUrl",)))
_add(Spec("PodcastSeries", (
    P("name", req=True, fb="article.headline"), P("description", fb="page.description"),
    P("url", "url", fb="page.url"), P("webFeed", "url"), P("image", "urls", fb="page.image"),
    ORG("publisher"),
)))
_add(Spec("PodcastEpisode", (
    P("name", req=True, fb="article.headline"), P("description", fb="page.description"),
    P("url", "url", fb="page.url"), P("datePublished", "date", fb="article.datePublished"),
    P("duration", "duration"), P("episodeNumber", "int"),
    C("partOfSeries", "PodcastSeries", (P("name"), P("url", "url")), needs=("name",)),
    C("audio", "AudioObject", (P("contentUrl", "url"), P("duration", "duration")),
      needs=("contentUrl",)),
)))
_add(Spec("Course", (
    P("name", req=True, fb="article.headline"),
    P("description", req=True, fb="page.description"),
    ORG("provider"),
    P("courseCode"), P("educationalLevel"), P("teaches"), P("inLanguage", fb="page.language"),
)))
for _t in ("EducationalOrganization", "CollegeOrUniversity", "School"):
    _add(Spec(_t, (
        P("name", req=True, fb="site.name"), P("description", fb="page.description"),
        P("url", "url", fb="page.url"), P("telephone", fb="site.phone"),
        P("email", fb="site.email"), P("logo", "url"), P("sameAs", "urls", fb="site.sameAs"),
        POSTAL,
    )))
_add(Spec("Quiz", (
    P("name", req=True, fb="article.headline"), P("description", fb="page.description"),
    P("educationalLevel"), P("assesses"),
    C("hasPart", "Question", (
        P("name", vis="strict"), P("text", vis="strict"),
        C("acceptedAnswer", "Answer", (P("text", vis="strict"),), needs=("text",))),
      many=True, needs=("name", "acceptedAnswer")),
), page_only=True))
_add(Spec("JobPosting", (
    P("title", req=True, vis="soft"), P("description", req=True, vis="soft"),
    P("datePosted", "date", req=True),
    P("validThrough", "date"), P("employmentType", "enum"), P("jobLocationType", "enum"),
    C("hiringOrganization", "Organization", (P("name"), P("url", "url"), P("logo", "url")),
      needs=("name",), scalar="name", req=True),
    C("jobLocation", "Place", (POSTAL_OWN_DATA,), needs=("address",), req=True),
    C("baseSalary", "MonetaryAmount", (P("currency"), C("value", "QuantitativeValue", (
        P("value", "number"), P("minValue", "number"), P("maxValue", "number"),
        P("unitText")), needs=("value|minValue|maxValue", "unitText"))),
      needs=("currency", "value")),
), ident=("title",)))
_add(Spec("Recipe", (
    P("name", req=True, fb="article.headline"), P("image", "urls", req=True, fb="page.image"),
    P("description", fb="page.description"), P("datePublished", "date", fb="article.datePublished"),
    PERSON("author"), P("keywords"), P("prepTime", "duration"), P("cookTime", "duration"),
    P("totalTime", "duration"), P("recipeYield"), P("recipeCategory"), P("recipeCuisine"),
    P("recipeIngredient", "texts"),
    C("recipeInstructions", "HowToStep", (P("text"),), many=True, needs=("text",)),
    C("nutrition", "NutritionInformation", (P("calories"),), needs=("calories",)),
    RATING,
)))
_add(Spec("Book", (
    P("name", req=True, fb="article.headline"), P("description", fb="page.description"),
    P("url", "url", fb="page.url"), P("isbn"), P("bookFormat", "enum"), P("inLanguage"),
    P("numberOfPages", "int"), P("datePublished", "date"), P("bookEdition"),
    PERSON("author", many=True),
)))
_add(Spec("Movie", (
    P("name", req=True, fb="article.headline"), P("image", "urls", req=True, fb="page.image"),
    P("description", fb="page.description"), P("dateCreated", "date"),
    P("duration", "duration"), PERSON("director"), PERSON("actor", many=True),
    RATING, REVIEW,
)))
_add(Spec("Dataset", (
    P("name", req=True, fb="article.headline"),
    P("description", req=True, fb="page.description"), P("url", "url", fb="page.url"),
    P("license", "url"), P("keywords"), P("version"), P("temporalCoverage"),
    P("measurementTechnique"), P("sameAs", "urls"),
    P("variableMeasured", "texts"), ORG("creator"),
    C("distribution", "DataDownload", (P("contentUrl", "url"), P("encodingFormat")),
      many=True, needs=("contentUrl",)),
    C("includedInDataCatalog", "DataCatalog", (P("name"), P("url", "url")), needs=("name",)),
)))
_add(Spec("FAQPage", (
    P("name", fb="article.headline"), P("description", fb="page.description"),
    P("inLanguage", fb="page.language"),
    C("mainEntity", "Question", (
        P("name", vis="strict"),
        C("acceptedAnswer", "Answer", (P("text", vis="strict"),), needs=("text",))),
      many=True, needs=("name", "acceptedAnswer")),
), ident=("mainEntity",), page_only=True,
    notes=(("Google ended FAQ rich results on 7 May 2026; this markup describes the "
           "content only and is no rich-result promise (source: https://developers.google.com/search/docs/appearance/structured-data/faqpage, "
           "checked on 2026-11-29)."),)))
_add(Spec("HowTo", (
    P("name", fb="article.headline"), P("description", fb="page.description"),
    P("image", "urls", fb="page.image"), P("totalTime", "duration"), _STEP,
), ident=("step",), page_only=True,
    notes=(("Google's HowTo rich results are gone; this markup describes the content "
           "only and is no rich-result promise."),)))
_add(Spec("QAPage", (
    P("name", fb="article.headline"),
    C("mainEntity", "Question", (
        P("name", req=True, vis="strict"), P("text", vis="strict"),
        P("answerCount", "int", req=True), P("upvoteCount", "int"),
        P("datePublished", "date"), PERSON("author"), _Q_ANSWER(), _Q_SUGGESTED()),
      needs=("name", "acceptedAnswer|suggestedAnswer"), req=True),
), ident=("mainEntity",), page_only=True))
_add(Spec("DiscussionForumPosting", (
    P("headline", fb="article.headline"), P("text", req=True, vis="strict"),
    P("url", "url", fb="page.url"), P("datePublished", "date", req=True,
                                       fb="article.datePublished"),
    P("dateModified", "date", fb="article.dateModified"),
    C("author", "Person", (P("name", fb="author.name"), P("url", "url", fb="author.url")),
      needs=("name",), scalar="name", req=True),
    P("commentCount", "int"),
    C("comment", "Comment", (P("text", vis="strict"), P("datePublished", "date"),
                             PERSON("author"), P("url", "url")),
      many=True, needs=("text", "author")),
), ident=("text",), page_only=True))
_add(Spec("Review", (
    P("reviewBody", vis="soft"), P("datePublished", "date", fb="article.datePublished"),
    C("author", "Person", (P("name", fb="author.name", vis="soft"),
                           P("url", "url", fb="author.url")),
      needs=("name",), scalar="name", req=True),
    C("itemReviewed", "Thing", (P("name"), P("url", "url")), needs=("name",), req=True),
    C("reviewRating", "Rating", (P("ratingValue", "number", vis="soft"),
                                 P("bestRating", "number"), P("worstRating", "number")),
      needs=("ratingValue",), req=True),
), ident=("reviewRating", "author", "itemReviewed")))
_add(Spec("TechArticle", _ARTICLE_COMMON + (P("proficiencyLevel"),), ident=("headline",)))
_add(Spec("APIReference", _ARTICLE_COMMON + (
    P("programmingModel"), P("targetPlatform")), ident=("headline",)))
_add(Spec("WebAPI", (
    P("name", req=True, fb="article.headline"), P("description", fb="page.description"),
    P("documentation", "url"), P("termsOfService", "url"), P("serviceType"),
    ORG("provider"),
)))
_add(Spec("Speakable", (), ident=(), evidence="[experimental]", page_only=True,
          notes=(("Speakable is a beta Google feature limited to English content on Google "
                 "Home devices for U.S. users; it is [experimental] here and no "
                 "promise of any result."),)))

# Types the generators below build as nested nodes inside the specs above. They are part of
# the catalog (the spec table lists them) but are reached through their parent type.
NESTED_ONLY = {
    "Offer": "Product, SoftwareApplication, Event, Service",
    "AggregateRating": "Product, LocalBusiness, Recipe, Movie, SoftwareApplication",
    "OpeningHoursSpecification": "LocalBusiness and subtypes",
    "GeoCoordinates": "LocalBusiness and subtypes",
}
# Spec table names that are generated as an alias of another spec.
CATALOG_TYPES = frozenset(SPECS)
