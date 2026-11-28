# Schema.org generator and validator

`omnirank schema generate` builds JSON-LD from facts that really exist. `omnirank schema
validate` checks JSON-LD you already have. Neither command writes a file: output goes to
stdout, and you decide where it lives.

## Evidence tags and what we do not claim

- Valid JSON-LD against the schema.org vocabulary is `[standard]`.
- Eligibility for a Google rich result is `[guideline]`: it follows Google's documentation,
  which changes. FAQ rich results ended on 7 May 2026 and HowTo rich results are gone, so
  FAQPage and HowTo are not generated here; when they arrive they will be offered as content
  structure only.
- Structured data correlates with AI citation in observational studies `[correlational]`.
  OmniRank does not say schema increases AI citations, and it promises no ranking, rich
  result or citation. The goal is accurate machine-readable facts, nothing more.

## The no-fabrication gate

Every property goes through one gate. A value is emitted only if it has a recorded source:

| Source | Where it is read from |
|---|---|
| `html:...` | the page's visible text, `<title>`, meta tags, `<time datetime>`, `rel=author`, breadcrumb nav, images, a visible search form |
| `config:...` | `omnirank.config.json`: `site`, `nap`, `sameAs` |
| `frontmatter:...` | a markdown file's frontmatter (`title`, `description`, `date`, `updated`, `author`, `image`, `canonical`, `lang`) |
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
omnirank schema generate <type> [--page URL | --file PATH] [--config PATH] [--json]
```

Types: `Organization`, `Corporation`, `NGO`, `WebSite`, `WebPage`, `AboutPage`,
`ContactPage`, `CollectionPage`, `ProfilePage`, `Article`, `BlogPosting`, `NewsArticle`,
`Person`, `BreadcrumbList`.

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
  `{jsonld, omitted, sources, script}`, where `sources` maps `Type.property` to where the value
  came from and `script` is a ready `<script type="application/ld+json">` block (`<` is
  written as the JSON escape `\u003c`, so no value can close the tag; text mode applies the same escape).
- Exit codes: `0` done, `1` required gaps remain (or the page could not be fetched), `2`
  usage error (unknown type, missing file or config, conflicting flags).

## `omnirank schema validate`

```bash
omnirank schema validate <path|url> [--json]
```

Reads a `.json`/`.jsonld` file, an HTML file or a URL, and checks every
`application/ld+json` script. Exit codes: `0` valid, `1` invalid (or no JSON-LD found, or the
URL could not be fetched), `2` usage error.

Two separate lists are reported:

- **Invalid**: wrong or missing `@context`, a wrong-case spelling of a known type, a value of the wrong type, a
  malformed date or URL, a duplicate `@id`, an empty `@graph`, or a property written in the
  wrong case.
- **Not eligible**: the markup is valid but lacks properties Google's documentation requires
  or recommends for that type (Article, Organization, WebSite, ProfilePage, BreadcrumbList).

Limits to know about:

- The vocabulary is a bundled subset of schema.org. A type outside the subset (for example
  `Dentist`) is listed separately as **unrecognised**: it is not invalid and does not change the
  exit code. `"@context": {"@vocab": "https://schema.org/"}` is accepted. Properties outside it are listed as unchecked rather than
  rejected.
- The eligibility tables are embedded data (`ELIGIBILITY` in `omnirank/schema/validate.py`),
  transcribed by hand from Google Search Central pages on `2026-11-29`. They are not re-checked
  at runtime and can go stale. Meeting them does not promise a rich result.

## Not built yet

Product, SoftwareApplication, LocalBusiness, Service, Event, media, Course, JobPosting and
the other catalogue types; FAQPage/HowTo as content structure; writing markup into a site.
