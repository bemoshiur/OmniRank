# `omnirank pack blog`: blog content checks

```bash
omnirank pack blog --root content/                       # frontmatter, dates, links, feeds, images
omnirank pack blog --root . --json                       # the same, as JSON
omnirank pack blog --root . --gsc-csv gsc/now.csv --gsc-prev-csv gsc/before.csv
omnirank pack blog --root . --no-git                     # skip the git-history refresh check
```

New in v0.5.0. The pack reads a directory of markdown posts (`.md`, `.mdx`, `.markdown`) plus the
feeds, sitemaps and HTML archive pages it finds under `--root`, and reports findings with
`file:line`, an evidence tag (`[standard]`, `[guideline]`, `[correlational]`,
`[experimental]`) and a severity. **It writes no file and makes no network call.**

Exit codes: `0` no errors or warnings (advice never counts), `1` errors or warnings reported,
`2` usage or configuration error (missing `--root`, an unusable Search Console CSV).

None of these checks is claimed to raise rankings or AI citations. They find inconsistencies
and omissions in your own files.

## The rules every check follows

- **Nothing is defaulted.** A missing author, date or description is a finding. It is never
  filled from the file's mtime, a git date, the directory, the heading or the first paragraph.
- **Hidden content is not evidence.** Fenced code, HTML comments and elements hidden from
  readers (`hidden`, `aria-hidden`, `display:none`, `sr-only` and similar classes) are ignored
  for dates, links and images.
- **Undecidable means a note, not a guess.** An ambiguous sitemap match, a repository without
  git, a header the CSV reader does not know: the result says so.
- **Hostile input costs time proportional to its size.** Frontmatter is read by a small safe
  YAML-subset reader (no PyYAML, no `eval`; `!!python/...` tags are reported, never run);
  XML containing a DOCTYPE or ENTITY declaration is refused unparsed; every scan has limits.

## What it checks

| Area | Finding ids | Notes |
|---|---|---|
| Frontmatter parse | `blog.fm.unterminated`, `.binary`, `.too-large`, `.toml-unsupported`, `.plain-colon`, `.bad-scalar`, `.unsupported`, `.duplicate-key`, `.bad-indent`, `.bad-line`, `.missing` | An unterminated or hostile block is a finding and the post is skipped; it never crashes the run. |
| Fields | `blog.field.title-missing`, `.description-missing`, `.date-missing`, `.author-missing`, `.tags-type`, `.canonical-url`, `.language-code`, `.slug-format` | `title`, `description`, `date`, `updated`, `author`, `tags`, `canonical`, `image`, `language`, `slug` (aliases such as `summary`, `lang`, `dateModified` are understood). |
| Dates | `blog.date.format`, `.updated-before-published`, `.future` | Extended ISO 8601 only (`2026-03-01` or with a time); `03/04/2026` is rejected as ambiguous. |
| Duplicate slugs | `blog.slug.duplicate` | The file stem is used for comparison only when `slug` is absent; it is never written. |
| Date consistency | `blog.dates.visible-mismatch`, `.schema-mismatch`, `.sitemap-mismatch`, `.feed-mismatch` | Frontmatter vs a visible "Updated on ..." line, JSON-LD `datePublished`/`dateModified` in the post body, sitemap `lastmod`, feed dates. |
| Links | `blog.links.orphan`, `.no-outbound`, `blog.related.unknown` | Advice only (orphans, unlinked posts); `related:` entries must name a real post. |
| Anchors, TOC | `blog.anchors.broken`, `.duplicate`, `blog.toc.missing` | Heading anchors are slugified GitHub-style (Unicode letters and Bengali combining marks are kept). |
| Images | `blog.image.no-alt`, `.generic-alt`, `.filename`, `.no-dimensions`, `.missing-file` | Local files are looked up under the root, `public/`, `static/`, `assets/`, `src/`. Remote URLs are not fetched. |
| Archives | `blog.tags.thin-archive-indexable`, `blog.tags.case-variants`, `blog.pagination.canonical-to-first`, `.canonical-not-self` | Tag/category pages under `tags/`, `tag/`, `categories/`, `category/` (markdown with `type: tag`, or HTML). |
| Feeds, sitemap | `blog.feed.*`, `blog.sitemap.*` | RSS 2.0 and Atom structure; relative item links; a draft listed in a feed; unsafe XML refused. |
| Refresh | `blog.refresh.no-content-change`, `.trivial-change` | See below. |
| Search Console | `blog.gsc.cannibalization`, `.decay`, `.absent-from-current` | Optional; see below. |

The report also carries a **topic-cluster map** (tag, hub, spokes) and **internal-link
suggestions**. A suggestion connects two published posts that share a tag and are not already
linked. Its anchor text is a phrase that is already in the source post (the other post's exact
title); when there is none, the suggestion carries no anchor and you choose the words. The hub
of a cluster is the post marked `pillar: true` or `hub: true`, else the one with the most
inbound links, then the longest. Reading time is `ceil(words / 200)` and is left empty for
languages written without spaces (`zh`, `ja`, `ko`, `th`, ...), because a word count is not
meaningful there.

### The refresh check: no fake freshness

`updated` should move only when the content really changed. The check walks the file's git
history (working tree plus the last eight commits that touched it), finds the version whose
`updated` differed from today's, and compares the **body text** now with the body then:

- identical apart from whitespace: `blog.refresh.no-content-change` (warning). The date claims
  a change that did not happen. Revert the date, or make the update real.
- differs by five or fewer words: `blog.refresh.trivial-change` (advice).

Only a date that is **later** than both the previous `updated` and the publish `date` counts as
a bump, and dates are compared as parsed calendar dates, so a same-day reformat
(`2024-02-01` to `"2024-02-01T00:00:00Z"`), adding `updated` equal to `date`, or moving it
backwards are not flagged. Renames are followed. Shallow clones and posts with a single version
in git get a note ("history too short"), not silence. It never suggests a new date, and any larger body change passes: the check cannot judge whether
an edit mattered, only whether there was one. It is skipped with a note when git is missing,
the directory is not in a work tree, or `--no-git` is given.

### Search Console CSV (optional, no API)

`--gsc-csv` takes a Search Console performance export. The Search Console web UI exports one
dimension per table (Queries, Pages, Dates), so a file with both `Query` and `Page` columns
needs the Search Console API, Looker Studio or the bulk data export; a Pages table alone is
enough for decay. The reader accepts a UTF-8 BOM, UTF-16
(Excel) exports, `,` `;` or tab delimiters, quoted commas, thousands separators and decimal
commas, and caps the file at 500,000 rows and any field at 131,072 characters.

Columns (case-insensitive; Spanish, French, German and Portuguese header names are accepted on
a best-effort basis and **not verified** against real exports):

| Column | Needed for |
|---|---|
| `Clicks` | always (required) |
| `Query` and `Page` | cannibalization |
| `Page` | decay and mapping results to posts |
| `Impressions` | the noise floor and shares (optional) |
| `Date` (ISO `YYYY-MM-DD`) | decay from a single export (optional) |

A file with no `Clicks` column, or with neither `Query` nor `Page`, is refused with exit code 2
and a message listing what was found.

- **Cannibalization** (`[experimental]`): one query with at least 10 impressions on each of two
  or more distinct pages (the floor filters noise; with no `Impressions` column, at least
  one click on each). Several pages ranking for one query is not an error in itself, so this is
  a list of candidates to check for overlapping intent.
- **Decay** (`[correlational]`): a page whose clicks fell by at least 30% (an exact, inclusive
  integer test: 90 to 63 is flagged, 90 to 64 is not) and at least 10 clicks
  between two periods, counting only pages that had at least 20 clicks before. Give a second,
  earlier export with `--gsc-prev-csv`, or one export with a `Date` column covering two 90-day
  windows. The tool cannot see the date range of a CSV, so it assumes two exports cover
  equal-length ranges. A page present before and **absent now** is not called decayed (exports
  are cut off at a row limit, 1,000 in the web UI); it is listed as advice.

Neither finding says why traffic moved; the decay finding tells you to review the post for stale
facts and bump `updated` only if the content really changes.

## Limits you should know

- It reads source files. Built HTML is only read for archives and pagination; dates in the
  rendered page are not compared (JSON-LD is read from the post body, so it works for
  MDX/HTML-in-markdown only).
- A markdown file without frontmatter under `--root` is reported (`blog.fm.missing`), so point
  `--root` at the content directory, not at a whole repository with docs and READMEs.
  `README`, `CHANGELOG`, `LICENSE` and similar names are skipped.
- Setext headings (`Title` + `====`) are not read as headings; anchors follow GitHub's scheme,
  so a generator that slugifies differently will show `blog.anchors.broken` false positives.
- Empty alt text on a markdown image is reported even if the image is decorative (markdown has
  no way to say so); use `<img alt="">` for decorative images.
- The OG-image generation hook in the plan is not built. The pack only checks that the
  frontmatter `image` points to a file that exists.
- Dates are compared as written, by calendar date, without time-zone conversion.
