# Schema.org generator and validator

`omnirank schema generate` builds JSON-LD from facts that really exist. `omnirank schema
validate` checks JSON-LD you already have. Neither command writes a file: output goes to
stdout, and you decide where it lives.

## Evidence tags and what we do not claim

- Valid JSON-LD against the schema.org vocabulary is `[standard]`.
- Eligibility for a Google rich result is `[guideline]`: it follows Google's documentation,
  which changes. FAQ rich results ended on 7 May 2026 (Google's
  [FAQ documentation changelog](https://developers.google.com/search/docs/appearance/structured-data/faqpage),
  checked on 2026-11-29: "no longer appear in Google Search results starting May 7, 2026") and
  HowTo rich results are gone (Google's
  [2023 announcement](https://developers.google.com/search/blog/2023/08/howto-faq-changes),
  checked on 2026-11-29), so FAQPage and HowTo are offered as content structure only, and
  every FAQPage/HowTo result carries a fixed note saying so.
- Speakable is `[experimental]`: Google documents it as a beta limited to English content on
  Google Home devices for U.S. users.
- Structured data correlates with AI citation in observational data `[correlational]`: an
  Ahrefs study found AI-cited pages were almost three times more likely to carry JSON-LD,
  while a matched before/after test of 1,885 pages found no demonstrable citation lift from
  adding schema ([Ahrefs, 11 May 2026](https://ahrefs.com/blog/schema-ai-citations/), checked
  on 2026-11-29; a vendor study, not peer reviewed, on pages that were already cited).
  OmniRank does not say schema increases AI citations, and it promises no ranking, rich
  result or citation. The goal is accurate machine-readable facts, nothing more.

## The no-fabrication gate

Every property goes through one gate. A value is emitted only if it has a recorded source:

| Source | Where it is read from |
|---|---|
| `html:...` | the page's visible text, `<title>`, meta tags, `<time datetime>`, `rel=author`, breadcrumb nav, images, a visible search form |
| `config:...` | `omnirank.config.json`: `site`, `nap`, `sameAs` |
| `frontmatter:...` | a markdown file's frontmatter (`title`, `description`, `date`, `updated`, `author`, `image`, `canonical`, `lang`, and keys named like a type's properties) |
| `input:data:...` | a JSON file you pass with `--data`: real records such as events, jobs, prices or reviews |
| `derived:...` | structure computed from sourced facts: `@id` links, breadcrumb order, the SearchAction shape |

If a value is missing, malformed (a date that is not ISO 8601, a URL that is not absolute
http/https) or has no source, the property is left out and a gap is reported. Ratings,
reviews, prices, availability, author credentials, event dates and FAQ answers are never
produced. Content inside `hidden`, `aria-hidden` or `display:none` containers is ignored.
Dates come only from real values: `<time datetime>` (with `itemprop`/class hints, or, as a heuristic, the only
unclassified `<time>` in an article: it is skipped when its value equals an already-found
modified date or the surrounding text says updated/modified/edit/revised, and one `<time>`
never fills both dates), `article:published_time` style meta tags or frontmatter. A page with
no date gets no `datePublished`.

## `omnirank schema generate`

```bash
omnirank schema generate <type> [--page URL | --file PATH] [--config PATH] [--data PATH] [--json]
omnirank schema list [--json]
```

Core types: `Organization`, `Corporation`, `NGO`, `WebSite`, `WebPage`, `AboutPage`,
`ContactPage`, `CollectionPage`, `ProfilePage`, `Article`, `BlogPosting`, `NewsArticle`,
`Person`, `BreadcrumbList`. The catalog types are listed under
[The catalog](#the-catalog). `omnirank schema list` prints every type with its evidence tag
and eligibility status; an unknown type exits 2.

- `--page URL` fetches the page (redirects are not followed); `--file PATH` reads a local
  HTML file, or the frontmatter of a `.md`/`.markdown`/`.mdx` file. They are mutually
  exclusive. Without either, only config facts are used.
- A local file has no URL unless it has `<link rel="canonical">` or a `canonical:` key; a page
  without a URL gets a required gap instead of a guessed one.
- Output is one `@graph`: for an article that is Organization, WebSite, WebPage, Article,
  Person and BreadcrumbList, linked by stable `@id`s (`https://site/#organization`,
  `https://site/#website`, `<page>#webpage`, `<page>#article`, `<author-url>#person`,
  `<page>#breadcrumb`). A link is added only when its target node was emitted.
- `SearchAction` is emitted only when the page has a visible search form.
- `BreadcrumbList` comes from visible breadcrumb navigation, or from a `page.breadcrumbs`
  fact supplied by a caller using the Python API. Names are never derived from URL segments.
- One author per article; extra authors are not emitted.
- Text mode prints the JSON-LD then a Gaps section. `--json` prints
  `{jsonld, omitted, sources, script, notes, evidence}`, where `sources` maps `Type.property`
  to where the value came from, `notes` holds fixed notes (FAQPage/HowTo, Speakable) and
  visibility warnings, `evidence` is the type's tag, and `script` is a ready `<script type="application/ld+json">` block (`<` is
  written as the JSON escape `\u003c`, so no value can close the tag; text mode applies the same escape).
- Exit codes: `0` done, `1` required gaps remain, `2` a page that could not be fetched or
  usage error (unknown type, missing file, config or data file, conflicting flags, `--data`
  with a core type).

## The catalog

Catalog types share the gate and the validator with the core types. Each one reads its
facts, in this order, from `--data`, frontmatter keys named like the properties, schema.org
microdata (`itemscope`/`itemprop`) on visible elements, a few visible patterns, and finally
page or config facts (title, meta description, `og:image`, dates, the business address in
`nap`). A page fact fills only the one property it is mapped to, and one page element never
fills two properties.

| Type | Source of truth | Notes |
|---|---|---|
| Product, with Offer, AggregateRating, Review | microdata or `--data` | ratings and reviews only when the source has them; a price must be visible on the page when a page is given |
| SoftwareApplication, WebApplication, MobileApplication, SoftwareSourceCode | microdata, `--data` | repository and language only from data; SoftwareApplication also takes `license` (URL), `featureList` and `releaseNotes` (URL) from real sources. `omnirank pack product` feeds it from a project manifest |
| LocalBusiness and subtypes (Restaurant, Store, Hotel, Dentist, LegalService, RealEstateAgent, AutoRepair, HealthClub, BeautySalon, Physician), OpeningHoursSpecification, GeoCoordinates | microdata, `--data`, config `nap` | the business address comes from `omnirank.config.json` (only here and for educational organizations) |
| Service, ProfessionalService | `--data`, page title and description | ProfessionalService is a LocalBusiness subtype |
| Event | `--data` or microdata | `startDate`, `endDate` and `location` are never defaulted, inferred or repaired |
| VideoObject, AudioObject, ImageObject | `<video>`, `<audio>`, `<figure>`, `--data` | upload dates come only from data; a video thumbnail comes only from the video's poster or data, never the page's `og:image` |
| PodcastSeries, PodcastEpisode | `--data`, page | |
| Course (rich result retired), EducationalOrganization (CollegeOrUniversity, School), Quiz | `--data`, config | Quiz is refused without a rendered page |
| JobPosting | `--data` | title and description must be visible on the page when one is given |
| Recipe, Book, Movie, Dataset | microdata, `--data` | |
| FAQPage, HowTo, QAPage, DiscussionForumPosting | visible `<details>`/`<dl>`, an ordered step list, `--data` | refused without a rendered page; text must appear in the visible text |
| Review | microdata, `--data` | |
| TechArticle, APIReference, WebAPI | page, frontmatter, `--data` | |
| Speakable `[experimental]` | CSS selectors in `--data` | selectors must match visible content; it emits a WebPage with a SpeakableSpecification |

How the contract applies:

- **Gaps.** A missing value is omitted and listed. A node that cannot stand without a value
  (an Offer without a price, a Review without a rating or author, a Question without an
  answer) is left out whole, with a gap that says why. Required gaps exit 1.
- **Visibility.** With `--data` or frontmatter, a value that is also a claim about the page
  is checked against the page's visible text, compared after whitespace and case
  normalisation. `--data` takes priority over the page as a source, but content properties
  (prices, ratings, review text and authors, job title and description) must appear as
  whole words or numbers (555-1212 never confirms 1212), and FAQ, QA, HowTo and quiz text
  must equal the full text of a visible block, not a fragment of one. A review's author must
  also be visible near its rating and text. Values read from visible page elements are
  visible by construction. Content inside `hidden`, `aria-hidden`, `display:none`,
  `visibility:hidden`, `opacity:0`, `.sr-only`, `<textarea>`, `<option>` and SVG `<title>`
  is not visible. Without a page (`--data` only) prices, ratings and reviews cannot be
  checked, and the result says so in `notes` ("Visibility not confirmed"). The types that
  describe page content (FAQPage, HowTo, QAPage, DiscussionForumPosting, Quiz, Speakable)
  are not produced from `--data` or frontmatter alone; pass `--page` or `--file <html>`.
- **Ratings.** A `ratingValue` must lie between `worstRating` and `bestRating` (defaults 1
  and 5); otherwise the rating, and any review or aggregate rating built on it, is left out
  with a gap. The validator reports the same problem as invalid (`value.range`).
- **Addresses.** The site address in `omnirank.config.json` fills only LocalBusiness
  subtypes and EducationalOrganization. Event `location` and JobPosting `jobLocation` are
  never taken from it: they come from `--data` or the page, or they are a required gap.
- **Enums.** `availability`, `eventStatus` and similar values must be a real schema.org
  value (a bare name or a `schema.org` URL); anything else is refused.
- **Unknown data.** A `--data` key the generator does not read is ignored and listed as a gap.
- **Microdata on `<meta>`/`<link>`.** Only for enumerations, durations and `priceCurrency`;
  other properties are read from visible elements.
- **One graph.** A catalog result is the entity (with its nested nodes) with an `@id` of
  `<page URL>#<type>`. It is not wrapped in Organization/WebSite nodes; generate those with
  the core types.
- **Limits.** Boolean properties (for example JobPosting `directApply`) are not generated.
  Book is generated as a single Work; Google's Work/Edition split for books is not.
  JobPosting `identifier`, `applicantLocationRequirements` and similar are not generated.

### FAQPage and HowTo

Every FAQPage and HowTo result carries this note: Google ended FAQ rich results on
7 May 2026 and HowTo rich results are gone, so the markup describes content structure only
and makes no promise of a rich result, ranking or AI citation. `omnirank schema validate`
adds the same note when it meets either type.

### JobPosting and the Indexing API

Google's JobPosting page recommends the Indexing API for job posting URLs. The API is meant
for JobPosting (and livestream) pages only; OmniRank does not call it, and later connect
work must refuse it for other page types. This is a docs note: nothing in `schema generate`
touches the API.

### Eligibility tables

`omnirank schema validate` embeds required/recommended properties for the types Google
documents, transcribed by hand from the Search Central pages on `checked_on` 2026-11-29. The
pages were read through a summarising fetch tool (the development reports for these tables
record the fetch on that date), not diffed against the raw HTML. They are not re-verified at
runtime and Google changes them. The Organization list is a subset of Google's recommended
properties. Sources:

| Type | Google page |
|---|---|
| Article | https://developers.google.com/search/docs/appearance/structured-data/article |
| Organization | https://developers.google.com/search/docs/appearance/structured-data/organization |
| WebSite (site names) | https://developers.google.com/search/docs/appearance/site-names |
| ProfilePage | https://developers.google.com/search/docs/appearance/structured-data/profile-page |
| BreadcrumbList | https://developers.google.com/search/docs/appearance/structured-data/breadcrumb |
| Product (Offer, AggregateRating, Review nested) | https://developers.google.com/search/docs/appearance/structured-data/product-snippet |
| Review, AggregateRating | https://developers.google.com/search/docs/appearance/structured-data/review-snippet |
| SoftwareApplication (and subtypes) | https://developers.google.com/search/docs/appearance/structured-data/software-app |
| LocalBusiness (and subtypes) | https://developers.google.com/search/docs/appearance/structured-data/local-business |
| Event | https://developers.google.com/search/docs/appearance/structured-data/event |
| VideoObject | https://developers.google.com/search/docs/appearance/structured-data/video |
| JobPosting | https://developers.google.com/search/docs/appearance/structured-data/job-posting |
| Recipe | https://developers.google.com/search/docs/appearance/structured-data/recipe |
| Movie (carousel) | https://developers.google.com/search/docs/appearance/structured-data/movie |
| Dataset | https://developers.google.com/search/docs/appearance/structured-data/dataset |
| QAPage | https://developers.google.com/search/docs/appearance/structured-data/qapage |
| DiscussionForumPosting | https://developers.google.com/search/docs/appearance/structured-data/discussion-forum |

`eligibility: rich result retired (checked_on 2026-11-29, <url>)` marks Course (Course info)
and Book (Book actions): Google's June 2025 post
(https://developers.google.com/search/blog/2025/06/simplifying-search-results) lists them
among the features it is phasing out, and the Course info documentation was removed in
September 2025. The markup is still valid schema.org; no requirements are embedded. A
Course list carousel exists in Google's gallery but is not tabulated here.

`eligibility: not tabulated` means no table is embedded, so nothing is checked: Quiz, Service, WebAPI,
ProfessionalService beyond LocalBusiness, the media types without a Google page, PodcastSeries,
PodcastEpisode, SoftwareSourceCode, EducationalOrganization beyond Organization, Speakable
(beta) and FAQPage/HowTo (rich results ended).

## `omnirank schema validate`

```bash
omnirank schema validate <path|url> [--json]
```

Reads a `.json`/`.jsonld` file, an HTML file or a URL, and checks every
`application/ld+json` script. Exit codes: `0` valid, `1` invalid (or no JSON-LD found), `2`
usage error or a URL that could not be fetched (the message names the reason; same as `aeo`).

Two separate lists are reported:

- **Invalid**: wrong or missing `@context`, a wrong-case spelling of a known type, a value of the wrong type, a
  malformed date or URL, a duplicate `@id`, an empty `@graph`, or a property written in the
  wrong case.
- **Not eligible**: the markup is valid but lacks properties Google's documentation requires
  or recommends for that type (Article, Organization, WebSite, ProfilePage, BreadcrumbList and
  the catalog types listed under [Eligibility tables](#eligibility-tables)).

Limits to know about:

- The vocabulary is a bundled subset of schema.org. A type outside the subset (for example
  `Volcano`) is listed separately as **unrecognised**: it is not invalid and does not change the
  exit code. `"@context": {"@vocab": "https://schema.org/"}` is accepted. Properties outside it are listed as unchecked rather than
  rejected.
- The eligibility tables are embedded data (`ELIGIBILITY` in `omnirank/schema/validate.py`),
  transcribed by hand from Google Search Central pages on `2026-11-29`. They are not re-checked
  at runtime and can go stale. Meeting them does not promise a rich result.

## Not built yet

Writing markup into a site (framework injection, a typed `schema.ts` helper); boolean
properties; Book Work/Edition; multiple authors. Everything in the plan's catalog table has a
generator.
