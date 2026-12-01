# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- Updated the security policy for the 0.5.x release line and its authenticated connectors.

## [0.5.0] - 2026-11-29

Large feature release. `audit` and `fix` are renamed `sweep` and `prescribe` (old names
kept as deprecated aliases for one more release), `apply` / `undo` write the `mechanical`
fixes behind hash-checked, journaled, all-or-nothing writes, and many new read-only
commands arrive (`schema`, `aeo`, the packs, `crawl`, `keywords`, `brief`, `logs`, `track`,
`connect`, `mcp`). Scores can shift: the llms.txt [experimental] (not a ranking or citation lever) gates are now `info`. Several connectors
and the `--render` path were tested only against mocks or fakes; see
[docs/RELEASE_NOTES_0.5.0.md](docs/RELEASE_NOTES_0.5.0.md) for what is NOT verified and
for upgrade notes.

### Added

- `omnirank sweep` gains the `crawler-policy` finding family and an "AI crawler policy"
  section: what `robots.txt` does per category (training / search / user-triggered fetch:
  allowed, blocked, partially, not mentioned), shown with each category's tradeoff and
  per-token verification, as `info` findings that never fail a build and never recommend
  blocking or allowing. New config key `crawlerPolicy` (`training`, `search`, `userFetch`:
  `allow` | `block`; added to both config schema copies): when set, a robots.txt that
  contradicts it is a `warning` (`geo.crawler-policy.mismatch`) for that category only.
  `sweep --crawler-snippet` prints a robots.txt snippet for your choices to stdout (never
  writes a file). The JSON report gains an additive `crawlerPolicy` block.
  robots.txt evaluation is pure Python (RFC 9309: groups, longest match, `*`/`$`) and identical on
  Python 3.11 to 3.14; the allow snippet never repeats a `*` rule that disallows the whole site and
  warns that existing groups for the same crawlers merge with it. `crawlers.allowAI` is deprecated
  (never read) in favour of `crawlerPolicy`. See
  [docs/crawler-policy.md](docs/crawler-policy.md).
- `omnirank/data/ai_crawlers.json`: the dated AI-crawler taxonomy by purpose (20 entries,
  checked 2026-11-29, each with operator, purpose, documentation URL, `verified` and
  `source_note`); 19 were read on official pages that day, Bingbot is UNVERIFIED. It replaces
  the unverified minimal table of `omnirank pack product`, which now shares it. Classic
  search crawlers are reference-only and never written into a snippet.

- `omnirank sweep` — the new primary name for the site-scoring command (formerly `audit`).
  Same flags, same output, same exit codes.
- `omnirank prescribe` — the new primary name for the diff-preview command (formerly
  `fix`). Same flags, same output, same exit codes. It still writes nothing.
- `omnirank sweep --sarif PATH` and `--junit PATH` (also accepted by the deprecated
  `audit`) write the report as SARIF 2.1.0 and JUnit XML after the normal output. Without
  the flags nothing changes.
- A composite GitHub Action (`action.yml`, name `OmniRank Sweep`) that installs OmniRank
  from the action's own checkout, runs `sweep` and exposes `sarif-path` and `junit-path`.
  See [docs/github-action.md](docs/github-action.md). It is not published to the GitHub
  Marketplace, and the SARIF display in the GitHub Security tab has not been verified on a
  real repository.
- `omnirank schema generate <type>` and `omnirank schema validate <path|url>`: a
  no-fabrication Schema.org JSON-LD generator and validator. Generators cover Organization
  (Corporation, NGO), WebSite, WebPage (About, Contact, Collection, Profile), Article
  (BlogPosting, NewsArticle), Person and BreadcrumbList, built as one linked `@graph` with
  stable `@id`s. A value is emitted only when it has a recorded source (page HTML,
  `omnirank.config.json` or markdown frontmatter); anything else is listed as a gap. The
  validator separates `invalid` from `valid but not eligible`; its eligibility tables are
  hand-transcribed and dated, not checked live. Neither command writes files. See
  [docs/schema-generator.md](docs/schema-generator.md).
- The schema generator now covers the rest of the catalog: Product (Offer, AggregateRating and
  Review only from real data), SoftwareApplication/WebApplication/MobileApplication/
  SoftwareSourceCode, LocalBusiness and subtypes (OpeningHoursSpecification, GeoCoordinates),
  Service/ProfessionalService, Event, VideoObject/ImageObject/AudioObject/PodcastSeries/
  PodcastEpisode, Course/EducationalOrganization/Quiz, JobPosting, Recipe, Book, Movie,
  Dataset, FAQPage, HowTo, QAPage, DiscussionForumPosting, Review, TechArticle/APIReference/
  WebAPI and Speakable (`[experimental]`). `schema generate` gains `--data PATH` (a JSON file
  of real records) and `schema list` prints the catalog with an evidence tag and eligibility
  status per type. Content that users cannot see is refused (checked against the page's
  visible text), FAQPage and HowTo results carry a fixed note that their rich results ended,
  and the validator gained dated eligibility tables for the types Google documents.
- The SoftwareApplication generator now also accepts `license` (a URL), `featureList` and
  `releaseNotes` (a URL) from real sources.
- `omnirank aeo <url|--file PATH> [--root .] [--json]`: checks one page against the twelve
  on-page answer-engine rules (answer first under the H1 and question headings, question
  headings that are never all of them, self-contained passages, sourced facts, real
  lists and tables, definition sentences, entity consistency, freshness, author and
  provenance, semantic HTML, quote-ability, language incl. mixed Bengali/English). Each
  finding has `file:line` (via the locator when `--root` is given), before/after text and
  an evidence tag; the edits it can make safely are one unified diff in the format
  `omnirank apply` parses. It never invents copy or statistics: rewrites only move, trim
  or restate text already on the page, and a missing fact becomes an
  `<!-- OMNIRANK-TODO: ... -->` block. It writes nothing; applying the diff through
  `omnirank apply` is not built. See [docs/aeo-onpage.md](docs/aeo-onpage.md).
- `omnirank pack blog [--root .] [--gsc-csv PATH] [--gsc-prev-csv PATH] [--no-git] [--json]`:
  read-only checks for a blog content directory: frontmatter validation by a small safe
  YAML-subset reader (hostile or unterminated frontmatter becomes a finding), ISO date rules,
  duplicate slugs, date consistency across frontmatter, visible dates, JSON-LD in the post
  body, sitemap and feeds, internal-link suggestions and a tag-based topic-cluster map
  (anchor text only when the phrase is already in the post), orphan posts, TOC/anchor/
  reading-time checks, image SEO, tag and category archive policy (thin indexable archives,
  spelling variants), pagination canonicals, RSS/Atom structure (feeds with a DOCTYPE are
  refused unparsed), and a refresh warning when `updated` was bumped with no real change to
  the body (git history; skipped with a note without git; never suggests a new date). An
  optional Search Console CSV export (no API) drives a cannibalization list and a content-decay
  list; the required columns are documented and anything else is refused with exit code 2.
  It writes nothing. See [docs/blog-pack.md](docs/blog-pack.md).
- `omnirank pack product [--root .] [--robots-snippet CATEGORY=allow|block ...] [--llms-preview]
  [--json]`: read-only checks for an AI/software product repository. SoftwareApplication
  JSON-LD is built through the schema generator only from `package.json`, `pyproject.toml`,
  the README and `pricing.json`, with each value's source file recorded and everything else
  listed as a gap; docs-site health (stable URLs, versioned-docs canonicals, `<pre><code>`
  blocks, changelog), `llms.txt` (not a ranking or citation lever) treated as an `[experimental]` developer convenience,
  agent-discovery checks (`AGENTS.md`, OpenAPI, RFC 9727 `/.well-known/api-catalog`, MCP
  manifest), trust pages and pricing clarity, and an AI-crawler policy view of training vs
  search vs user-triggered fetch that shows the tradeoff and never recommends blocking or
  allowing. The minimal crawler token table is marked unverified. Any robots.txt snippet is
  printed to stdout only. See [docs/ai-product-pack.md](docs/ai-product-pack.md).
- `omnirank connect gsc ...`: a Google Search Console connector over the REST API (httpx,
  no new dependency). Reads: `sites`, `sitemaps list|get`, `query` (Search Analytics with
  query/page/country/device/date/searchAppearance dimensions, paginated with `startRow`,
  malformed rows skipped and counted), `inspect` (URL Inspection with a local per-property
  daily count that stops before Google's documented 2,000/day and paces 600/minute), offline
  `report` over saved rows (striking distance at position 8-20, low CTR against the
  property's own position-band median `[heuristic]`, several pages per query via the blog
  pack's analysis, top countries/devices, index coverage by URL template) and `verify-token`
  (exact DNS TXT / HTML file / meta tag instructions from a Google-issued token; it never
  reports a property as verified). Writes: `sitemaps submit|delete` are dry runs unless
  `--send`, print the exact request first, need `y/N` or `--yes`, refuse with exit 2 on a
  non-interactive stdin without `--yes`, and are logged to `.omnirank/connect-log.jsonl`
  without secrets. `connect gsc indexing-api` refuses every content type except JobPosting
  and BroadcastEvent (exit 2), and Indexing API publishing is not built. See
  [docs/connect/gsc.md](docs/connect/gsc.md).
- `omnirank connect gsc login|logout`: Desktop-app OAuth login (loopback redirect on
  127.0.0.1, PKCE, state check) that saves the refresh token outside the project
  (`~/.config/omnirank/google-oauth.json`, mode 0600; refused inside the project or any git
  work tree). Other credential sources: `OMNIRANK_GOOGLE_ACCESS_TOKEN`,
  `GOOGLE_APPLICATION_CREDENTIALS` (`authorized_user`, or `service_account` with the optional
  `cryptography` package) and an opt-in OS keychain read. The OAuth device flow is
  implemented but refused for Search Console, because Google's device flow does not accept
  its scopes. One `redact()` covers every message, log and report. See
  [docs/connect/README.md](docs/connect/README.md).
- `omnirank connect google-cloud` prints the guided Google Cloud setup (APIs to enable,
  Desktop OAuth client or service account, credentials outside the repository); see
  [docs/connect/google-cloud.md](docs/connect/google-cloud.md).
- `omnirank doctor [--root .] [--config PATH] [--offline] [--json]`: Python and dependency
  versions, config validity, `.omnirank/` in `.gitignore`, where each credential would come
  from (never its value) and, only with credentials and without `--offline`, a
  `sites.list` call to report whether the Search Console API works. Exit 1 when a check
  finds a problem.
- `omnirank doctor --fix-gitignore [--yes]` appends the single line `.omnirank/` to
  `.gitignore` (newline and CRLF preserved) only after printing the change and a `y/N`
  (refused on a non-interactive stdin without `--yes`), logged to the connect log. A missing
  entry is a warning, not a failure, outside a git repository or without a `.gitignore`.
- Connector hardening after a security review: redirects are never followed (tested), the
  OAuth `state` must match exactly (prefix, empty and missing are refused), the loopback
  login handler never logs and has a socket timeout, one request including retries has a
  120 s budget, URL Inspection is never retried and stops at the first 429, redaction also
  covers `Authorization:`/`Proxy-Authorization:`/`Cookie:` headers of any scheme,
  URL-encoded, escaped-JSON and Python-repr values and encrypted PEM keys, a
  `GOOGLE_APPLICATION_CREDENTIALS` value that is not an absolute path is refused and shown as
  `<set, not a path>`, a write that was sent but could not be logged says so and exits 1,
  the quota count is written atomically under a lock, `--max-rows` is capped at 1,000,000,
  `--max` at 2,000 and a negative `--top` is refused. `verify-token --method
  ANALYTICS|TAG_MANAGER` prints Google's requirements as guidance only.
- Google endpoints, scopes and quotas the connectors rely on are in
  `scripts/py/omnirank/connect/constants.py` with source URLs and a `checked_on` date
  (2026-11-29). No connector was run against a real Google account; each doc page has a
  manual smoke test marked "not run".
- `omnirank connect ga4 ...` (read-only): `tags` checks the gtag.js / Google Tag Manager
  snippets in your HTML files offline (duplicate tags, GTM plus gtag on one page, missing or
  non-GA4 or unexpected measurement IDs, page_view missing or switched off, Consent Mode
  default missing or after `config`), with evidence tags; it reads only executable script
  code, so tags in comments, `<template>`, JSON-LD or JS strings are ignored, and it never
  measures traffic. `report --preset channels|organic-landing|countries|devices|ai-referrals`
  calls the Data API `runReport` (sessions, engaged sessions, key events; `offset`
  pagination, malformed rows skipped and counted, thresholding reported, e-mail-like values
  removed). `ai-referrals` matches the packaged `data/ai_referrers.json` (dated and sourced
  per entry) and is always reported as a lower bound, because referrers are often stripped.
  `streams` and `key-events` read the Admin API; `search-console-link` is guidance only (no
  documented Admin API method was found). `ga4 login` and `gsc login --analytics-scope` add
  `analytics.readonly`. Measurement Protocol is not built. See
  [docs/connect/ga4.md](docs/connect/ga4.md).
- `omnirank connect bing ...`: Bing Webmaster Tools with the API key from
  `OMNIRANK_BING_API_KEY` only. Reads `sites`, `crawl-stats`, `query-stats`, `page-stats`,
  `crawl-issues`, `backlinks` (paged inbound-link counts) and `quota`. Writes
  `submit-sitemap` and `submit-urls` follow the same dry-run/y-N/log rules; `submit-urls`
  reads the live quota first and refuses more than the daily or monthly quota or one
  500-URL batch. Bing documents the key only as the `apikey` query parameter: it is added
  at send time, sent only to `ssl.bing.com`, and redacted everywhere. `import-gsc` prints
  the Search Console import steps. See [docs/connect/bing.md](docs/connect/bing.md).
- `omnirank connect indexnow key|key-file|submit`: a random 32-hex key; `key-file` creates
  `<dir>/<key>.txt` only inside the project, never through a symlink or over another file,
  dry run unless `--send`; `submit` POSTs `{host, key, keyLocation, urlList}` to
  `api.indexnow.org` in chunks of 10,000, only for URLs on `--host`, refuses more than
  `--max` (default 100) without `--all-confirmed`, and with `--changed-since REF --sitemap
  PATH` submits only pages whose files changed in `git diff REF..HEAD`, mapped through the
  locator (unmappable, shared and deleted files are listed and skipped). Every run says
  Google does not use IndexNow. See [docs/connect/indexnow.md](docs/connect/indexnow.md).
- Every connector's HTTP client now has a host allow-list (HTTPS, default port, no user
  info) checked before the credential is read: the Search Console token only goes to
  Google's Search Console hosts, the GA4 token to the Analytics API hosts.
- Review fixes for the GA4, Bing and IndexNow connectors: `indexnow submit --changed-since`
  now works when `--root` is a subdirectory of the repository (`git diff --relative`, files
  outside the root ignored) and its git call is hardened like `apply`'s; the GA4 tag scan is
  bounded (2,000 calls and 2 MB of script per page, 50 M characters or 60 s per run, with a
  `ga4.scan.truncated` warning) after a 1 MB page could take tens of seconds; every
  `^...$` validator in the connectors now refuses a trailing newline; URLs with control
  characters or an empty user-info part are rejected; Bing and IndexNow writes are never
  retried; the key file is written through `dir_fd`/`O_NOFOLLOW` per directory; GA4
  pagination stops after 200 requests or a page with no usable row; the write prompt shows
  the public IndexNow key and notes how many values it masked; the IndexNow participant
  wording now cites indexnow.org; docs/connect/ga4.md has Google's IP-handling statement.
- `omnirank connect yandex user|hosts|summary|sitemaps|verification|add-host|verify|add-sitemap`:
  the official Yandex Webmaster API v4 with the OAuth token from `OMNIRANK_YANDEX_TOKEN`
  only (sent in the `Authorization` header to `api.webmaster.yandex.net` only). Reads are
  validated against the documented shapes. `verification` prints the exact meta tag, HTML
  file and DNS TXT placement and quotes the state Yandex reports; it never claims the site is
  verified. `add-host`, `verify` (meta tag, HTML file or DNS) and `add-sitemap` are writes:
  dry run unless `--send`, y/N or `--yes`, logged before sending, never retried, sitemap
  must be on the host. The `OAuth` scheme word and the OAuth permission names are UNVERIFIED
  (not on the Webmaster pages read). `ApiClient` gained `auth_scheme`/`auth_hint` and reads
  Yandex's `error_code`/`error_message` bodies. See [docs/connect/yandex.md](docs/connect/yandex.md).
- `omnirank connect naver checklist|check`: no official Naver API for verification or
  sitemap/RSS submission was found (and Naver's pages could not be fetched), so this is a
  guided checklist (HTML tag/file verification, sitemap, RSS, robots.txt) plus an offline
  readiness report: sitemap well-formedness and the 50,000-URL / 50 MB limits (sitemaps.org),
  what robots.txt says for the names `Yeti` and `NaverBot` (third-party names, UNVERIFIED, tagged `[experimental]` with `token_verified: false`; reported, never advised; an `info` finding), feed links and
  Korean-language signals, all evidence-tagged and bounded. It calls no Naver service. Naver
  specifics are marked UNVERIFIED. See [docs/connect/naver.md](docs/connect/naver.md).
- Review fixes for Yandex/Naver: the Naver crawler names are marked UNVERIFIED everywhere
  (no longer attributed to the spec); the sitemap check refuses a DOCTYPE/ENTITY in UTF-16
  (shared `packs/xmlsafe.check_untrusted`; UTF-32 and undecodable bytes refused) and streams
  with bounded memory (finished elements released, 2,000,000-element cap; a 40 MB hostile file
  used about 1.1 GB before); control characters are stripped from every server error text
  (`ApiClient`); a blocked token is an `info` finding and no longer makes `naver check` exit
  1; `connect yandex hosts` reports how many entries it skipped; `naver check --confine`
  (and `readiness(confine=True)`) refuses paths outside the root or through symlinks; the
  shared URL validators moved to `connect/urlcheck.py`; `facts.hreflang_ko` includes the
  sitemap.
- `omnirank doctor` also reports `OMNIRANK_YANDEX_TOKEN` presence (never the value).
- `omnirank doctor` also reports `OMNIRANK_BING_API_KEY` and `OMNIRANK_INDEXNOW_KEY`
  presence (never values), calls Bing `GetUserSites` when a key is set and `--offline` is
  not, and notes when the saved Google login lacks `analytics.readonly`.
- `omnirank apply [url] [--config PATH] [--root .] [--only ID ...] [--write]
  [--allow-inferred] [--force]` writes the `mechanical` fixes `prescribe` previews. It is a
  dry run by default (prints the diff, exits 1 when there is one); `--write` writes only
  fixes located with `exact` confidence (`inferred` with `--allow-inferred`) whose
  applicability allows it, into `.html`/`.htm` files. It refuses paths outside `--root` or
  through any symlink, `.env*`, key files, lockfiles, files with uncommitted changes
  (unless `--force`), non-git projects (unless `--force`) and any tree with a merge or
  rebase in progress. Writes are hash-checked, atomic and all-or-nothing across files, keep
  permission bits, line endings and UTF-8 text, and are recorded in
  `.omnirank/journal/<id>.json` (added to `.gitignore` when missing). A second run writes
  nothing. Exit 1 also when any fix was refused or deferred (dirty or read-only file,
  unsafe path), so CI sees work left undone; `--force` and `--allow-inferred` cannot be
  combined. See [docs/apply.md](docs/apply.md).
- `omnirank undo [--last | JOURNAL_ID] [--root .] [--force]` restores the files an apply
  wrote, refusing when a file was edited since (unless `--force`).
- Framework adapters (`omnirank.adapters`) for plain HTML, Next.js App Router and Astro,
  chosen from the detected framework (any other framework is skipped with the reason).
  They turn title, meta description, canonical, Open Graph, robots, `lang` and JSON-LD
  edits (including a `@graph` from `omnirank schema generate`) into an in-place edit of the
  page's source: the HTML `<head>`; the Next.js `export const metadata` object and a JSON-LD
  `<script>` in the page component; the Astro page `<head>` or the props it passes to its
  layout. Existing tags and fields are replaced, never duplicated; anything computed
  (`generateMetadata`, spreads, variables, expressions) is refused with the reason.
  `omnirank apply` now writes `seo.canonical.missing` and `seo.canonical.chained` on Next.js
  and Astro pages through them; the engine's checks, journal and undo apply unchanged, and
  the `.tsx`/`.jsx`/`.ts`/`.js`/`.astro` file types are writable only for an adapter's
  edit to a file located with `exact` confidence. The other edits are a Python API
  (`engine.plan_edits`) with no CLI flag yet. See [docs/apply.md](docs/apply.md#framework-adapters).
- The locator resolves static Astro routes under `src/pages/` (`.astro`, `.md`, `.mdx` and
  `.html` pages), so Astro findings now name their source file. `prescribe`/`fix` output for
  Astro sites changes accordingly: the canonical fixes are declined with Astro-specific
  wording that points at `apply`, instead of being unlocated. Dynamic routes and configs
  with `base`, `i18n`, `redirects` or `srcDir` stay unlocated.
- `OMNIRANK_AS_OF=YYYY-MM-DD` pins the date used by the date-dependent checks (`aeo` stale
  content, `pack blog` future dates). It is a testing aid for reproducible runs; a malformed
  value exits 2 instead of falling back to the system clock.
- `omnirank track [--since 7d] [--site PROPERTY] [--end DATE] [--top N] [--json]`: a
  read-only Search Console pull (property totals, top 1,000 queries and pages by clicks)
  stored as a schema-versioned snapshot in `.omnirank/history/` (atomic write; symlinked or
  outside-root folders refused). Deltas are computed only from stored numbers ("clicks +12
  vs previous run", impressions, CTR in percentage points, average position, top movers,
  new/dropped keys). The first run says there is no previous snapshot. Deterministic with
  `OMNIRANK_AS_OF`. See [docs/track.md](docs/track.md).
- `omnirank track ai --prompts FILE [--runs N] [--engines LIST] [--estimate]
  [--max-cost USD] [--yes] [--resume RUN_ID] [--report RUN_ID]`: BYOK AI-answer tracking
  for Gemini, Claude (Anthropic), OpenAI and Perplexity, with keys from
  `GEMINI_API_KEY`/`ANTHROPIC_API_KEY`/`OPENAI_API_KEY`/`PERPLEXITY_API_KEY` only. The Gemini
  and Anthropic keys go in request headers, never in a URL.
  - The prompt set is strict JSON: branded, category, comparison, how-to and local prompts;
    ids checked with `fullmatch`; size caps.
  - At least 5 runs per prompt per engine, unless `--allow-few-runs` (which prints a
    warning).
  - The report is per engine and never blended: "your brand appeared in X of Y runs";
    citation rate only where the API returns citations (otherwise n/a); order of first
    mention among tracked names; a lexicon sentiment label marked [heuristic]; competitor
    co-mentions; run-to-run variance; cross-engine Jaccard source overlap reported
    separately. It states that this is not user-panel data and that answers vary from run
    to run.
  - Brand matching ignores case, counts whole words only and handles Bengali (vowel signs
    continue a word).
  - Spending: a cost estimate from a dated pricing table (marked "verify before relying";
    Perplexity prices UNVERIFIED; overridable in `track.pricing`) is always printed first.
    A real run needs `y/N` or `--yes`, and is refused on a non-terminal stdin and when the
    estimate is above `--max-cost` (default $1.00). The approval is logged before the
    first call. The batch stops before a call would pass the ceiling, using the API's
    reported usage. Generation calls are never retried. The first 401/403 stops the
    batch.
  - Results and redacted raw responses are saved per call in `.omnirank/ai-runs/` and can
    be resumed.
  - Nothing has been run against real provider accounts.
- Review fixes for `track`:
  - `--resume` validates every manifest field like fresh input. A tampered manifest
    (negative, boolean, string, NaN or huge output cap; bad runs, engines, models, brand
    lists or prompts) is refused with exit 2 and nothing is sent.
  - Cost arithmetic: estimates and costs are never negative, and non-finite inputs are
    errors. The running spend only increases.
  - `--max-cost` is cumulative per run: a resume prints "already spent ~$X" from the saved
    results and counts it.
  - Bengali names match with one common case ending (অ্যাকমির, অ্যাকমিকে, অ্যাকমিতে;
    [heuristic], UNVERIFIED list) but not arbitrary continuations. Latin names stay strict.
  - `--report` validates saved records, skips and counts invalid ones, and strips control
    characters from engine names and prompt ids.
  - History snapshots with NaN/inf numbers are treated as corrupt.
  - Cross-engine overlap is 0.00 when one engine returned an empty citation list and n/a
    only when an API returned no citation data (or both lists are empty), with the reason
    printed.
  - The OpenAI search-token accounting in usage is marked UNVERIFIED in the estimate
    output.
- `omnirank doctor` reports whether the four `track ai` API keys are set (presence only, no
  call, never the value).
- Config: a new `track` section (`brandAliases`, `brandDomains`, `models`, `pricing`).
- `ApiClient` can send a credential in a named request header (`header_credential`) with
  fixed `extra_headers`; header names and values are validated, and the option requires a
  host allow-list.
- `omnirank mcp [--root DIR] [--allow-private-network] [--timeout SECONDS]`: a read-only
  MCP server over stdio, written with the standard library (no `mcp` package). See
  [docs/mcp.md](docs/mcp.md).
  - Tools (a fixed allow-list): `sweep`, `prescribe`, `apply_preview` (always a dry run; no
    write parameter exists), `schema_generate`, `schema_validate`, `schema_list`, `aeo`,
    `pack_blog`, `pack_product`, `doctor` (offline, presence-only: never reads a credential
    file, the token cache or the keychain), `track_estimate` (never sends, needs no key) and
    `naver_check` (confinement always on). `apply --write`, `undo`, `geo`, every `connect`
    command and real `track` runs are not exposed; an unknown tool name is an error and is
    never run.
  - Protocol checked on 2026-11-29 against the `2026-07-28` specification and the
    `2025-11-25` lifecycle: legacy `initialize` handshake (version negotiation) and modern
    per-request `_meta` (`server/discover`, `resultType`, `-32022` for an unknown version);
    `ping`, `tools/list`, `tools/call`; batches refused; notifications never answered.
  - Arguments are validated by the server against each tool's JSON Schema (unknown keys,
    strict types, size caps). Paths are confined to `--root` (no absolute, `..`, backslash,
    drive, NUL, symlink or credential-file paths). URLs must be http(s) without userinfo, and
    private, loopback, link-local (incl. 169.254.169.254), CGNAT, ULA and `localhost`/
    `*.internal` targets and non-canonical numeric hosts are refused unless
    `--allow-private-network`; the same check guards every request a tool makes and runs
    again at connect time on the dialled address.
  - Stdout carries protocol messages only (fd 1 is pointed at stderr while serving; tool
    output is captured); logs go to stderr. 1 MiB message cap with resync, per-call timeout,
    output truncation with a marker, control characters stripped and `redact()` applied to
    all output. Tested with a scripted client over pipes; not tried with a real MCP client.
  - Review fixes: every fetched body is capped at 5 MiB and 30 s per request, and a
    timed-out call is cancelled (its fetches stop within one chunk) so the server stays
    usable; the server refuses to start with `/`, the home directory (or a parent of it) or
    OmniRank's credential directory as root; the path denylist covers `.omnirank`, the token
    cache and common credential stores, and each file argument has a file-type allow-list;
    the connect-time address check fails closed; one generic message for refused host names
    (no resolved address, no exists/does-not-exist oracle); root replacement in output
    matches whole path components; per-thread output capture instead of swapping
    `sys.stdout`; protocol writes loop on short writes; `-32022` lists every supported
    version.
- `python -m omnirank` runs the CLI.
- `omnirank keywords [--striking|--decay|--cannibal|--cluster|--questions] (--gsc-csv FILE |
  --property SITE)`: a first-party keyword engine over your own Search Console data (CSV
  export, or the read-only API): striking distance (position 8-20, compared raw), decay and
  cannibalization (both reuse `packs/gsc.py`, `[correlational]`), deterministic query clusters,
  questions mined from your own queries (English and Bengali) and heuristic intent labels
  (`[experimental]`), optional `--volumes` import (no volume or difficulty is ever invented),
  `--decay-window` (default 90 days). Clustering is bounded (`--max-queries` at most 50,000, a
  3,000,000-comparison budget with an explicit "clustering truncated" note). `--format
  text|json|csv` (CSV is formula-injection safe). `--property` was never run against a real
  Search Console account (mock client only). See `docs/keywords.md`.
- `omnirank brief <keyword|url>`: a content brief from SERP data and the ranking pages:
  recommended terms (word n-grams shared by at least 2 pages and half of the pages
  analysed), subtopics from competitor headings, People-Also-Ask questions, a word-count band,
  internal-link targets from your sitemap and an optional score of your own page (term
  coverage, missing terms, length position). All scores are `[experimental]` heuristics, not
  ranking factors; competitor text is counted, never copied (a term or subtopic equal to a
  whole competitor sentence, heading or title of 2+ tokens is dropped). SERP data comes from
  an offline `--serp-file` (Serper, DataForSEO or OmniRank JSON) or your own Serper.dev /
  DataForSEO key: cost estimate first, `[y/N]` (refused on a non-terminal without `--yes`),
  `--max-cost` ceiling, decision logged before the call, one call, no retries, key only in a
  header. DataForSEO needs `--price-per-query` (its Live price was not readable); Serper's
  endpoint, header and price are UNVERIFIED. Result pages are fetched through the shared
  egress guard (public addresses only, connect-time check, redirects re-checked), obey
  robots.txt for `OmniRank` and stop past 2 MB of decoded body (gzip/deflate only, see
  Security). Live provider calls are NOT RUN. See `docs/brief.md`.
- `omnirank logs FILE... [--format auto|combined|common|cloudflare|vercel|json] [--root DIR]
  [--ip-ranges [TOKEN=]FILE] [--keep-query] [--top N] [--json]`: AI-crawler activity from
  your own access logs (nginx/Apache combined and common, Cloudflare Logpush NDJSON, Vercel
  log-drain NDJSON; gzip detected by magic bytes). Per crawler: hits, unique URLs, status
  codes, hits per day, most-crawled paths, wasted crawl (redirects, 4xx, 5xx, parameter URLs)
  and hits by purpose (training / search / user-fetch), classified from the dated crawler
  taxonomy (`omnirank/data/ai_crawlers.json`; each token keeps its own verified flag).
  Streaming with line, byte, time and gzip-expansion budgets (exit 1 when a file is
  TRUNCATED); malformed, binary and oversized lines are counted, never guessed; memory is
  bounded (100,000 tracked paths per crawler). Every count is "claimed by user-agent"; an
  optional check against operator-published IP ranges marks hits verified or mismatched
  (reverse DNS is not built). IP addresses are never printed; query strings are dropped by
  default and e-mail addresses / token-like segments masked. Read-only and offline. The
  Cloudflare and Vercel field names were checked against the vendor docs on 2026-11-29, not
  against a live export; no real logs were tested (NOT RUN). See `docs/logs.md`.
- `omnirank connect ga4 ai-referrals --property ID [--since 28d] [--json]`: sessions, engaged
  sessions and key events from AI-assistant referrers (`data/ai_referrers.json`) next to the
  Organic Search trend for the window ending yesterday: totals, per assistant, AI sessions
  per 100 organic sessions, first half vs second half. Two read-only `runReport` calls;
  always a LOWER BOUND. Not run against a real GA4 property. `report --preset ai-referrals`
  is unchanged.
- `omnirank backlinks import FILE [--format auto|gsc|bing|ahrefs-wmt|csv]`: summarises a
  Search Console / Bing / Ahrefs Webmaster Tools / generic link export (referring domains, top
  pages, anchors, rel counts, `[experimental]` anchor heuristics). No link index, no network;
  the vendor column names are UNVERIFIED and BYOK Ahrefs/Semrush API import is not built. See
  `docs/backlinks.md`.
- `omnirank pack entity`: sameAs coverage vs on-site profile links, name/description
  consistency, a manual presence checklist and a TLD-grouped outreach starting list
  (`[correlational]`, CSV formula-safe). See `docs/entity-pack.md`.
- `omnirank pack local`: NAP consistency (Bengali digits, phone forms), hours, a
  LocalBusiness proposal through the schema gate (never Review/AggregateRating), review-markup
  safety and a manual Google Business Profile checklist (guideline URLs not fetched,
  UNVERIFIED). See `docs/local-pack.md`.
- `omnirank report [--format html|md|pdf|csv] [--white-label NAME|--no-branding] [--no-cta]`:
  a single-file HTML (no external assets, CSP, print-optimized), Markdown, Looker-Studio CSV
  or (when weasyprint/wkhtmltopdf is installed) PDF report from a sweep report, with
  per-layer readiness, the evidence legend, prioritized findings, before/after deltas and a
  limits section. `--white-label` / `--no-branding` change branding only; findings and
  evidence are never altered. HTML and Markdown reports end with a consulting line ("Want us
  to implement it? → https://cal.com/ticonsys/meeting"), on by default pending the owner's
  confirmation, off with `--no-cta` or the new optional config key `report.cta: false`; it is
  never written to JSON, SARIF, JUnit or CSV. See `docs/report.md`.
- `omnirank monitor` and the `monitor/` composite Action (weekly cron example): compares the
  latest sweep with the previous one and, on a regression, builds an issue body and, only
  with `--send`, opens a GitHub issue / posts to a Slack webhook through the shared
  confirmation flow (dry run by default, tokens from the environment only). The Action and
  the real GitHub/Slack calls are NOT RUN; `actions/cache@v4` is unpinned and UNVERIFIED. See
  `docs/monitor.md`.
- `omnirank portfolio <dir|config> [--format table|json|csv]`: a local roll-up table (score
  per layer, new regressions) over many sites; a directory is read as existing reports, a
  config file runs sweeps one after another under site, time and sample caps. The
  private-host check for config sites is literal only (no DNS resolution). No hosted
  dashboard. See `docs/portfolio.md`.
- `omnirank cms wordpress read|plan|apply|undo`, the first CMS connector (WordPress REST API,
  Application Passwords over HTTPS, credentials from `OMNIRANK_WP_USER` /
  `OMNIRANK_WP_APP_PASSWORD`). It reads SEO title, description, canonical, robots and schema;
  plans changes only from mechanical, applicability-safe `sweep` findings
  (`seo.canonical.missing`, `seo.canonical.relative`) or a human-written edits file; and
  writes only the detected SEO plugin's title, description or canonical, and only when the
  site exposes that field for REST writes. Writes are dry runs unless `--send`, are confirmed
  through the `connect` write contract, are hash-checked against the current value
  immediately before each POST, are never retried, are read back afterwards (with
  `Cache-Control: no-cache`) and are journaled under `.omnirank/journal/cms-wordpress/` for
  `undo`. Tested against a mock server only: the real staging-site check is NOT RUN and the
  Yoast and Rank Math meta key names and plugin detection are UNVERIFIED. See
  `docs/cms/wordpress.md`.
- `omnirank scanner serve`: a rate-limited, robots-respecting, read-only public web scanner
  (stdlib HTTP server around a pure `handle_request` function): `GET /` form, `GET /scan?url=`
  JSON Readiness report, `GET /r/<id>` shareable content-hash results, `GET /badge.svg`
  README badge. Public sites only (SSRF guard with connect-time DNS pinning), same-host
  fetches, ports 80/443, per-scan request/byte/time/page budgets, per-IP (IPv6 aggregated to
  /64) and global token buckets, a concurrency cap, a 10 s request-head deadline and 4
  connections per client, no accounts, tracking or telemetry. It binds loopback unless
  `--public` (which prints a warning). An oversized result is cut to the cap by dropping
  findings first, then the not-evaluated list, then the per-crawler policy detail (the
  roll-up stays and `crawlerPolicyDetailOmitted` says so), then the not-fetched list, and is
  marked `truncated`. **Not deployed**: no public instance exists, no real site has been
  scanned, and the worker deployment notes are untested. `omnirank scanner badge-url
  --service URL --url URL [--format markdown|html|url]` prints the README badge snippet. See
  `docs/scanner.md`.
- `omnirank/netguard.py`: the egress (SSRF) layer shared by `omnirank mcp`, the scanner and
  `brief` (URL policy, connect-time address pinning, bounded decoded bodies, deadlines).
- `omnirank track discover (--gsc-csv FILE | --property SITE) [--out prompts.json]`: generates
  a prompt set for `omnirank track ai` from your own Search Console queries (CSV export, or
  the read-only API). No LLM is called and nothing is spent. Question-shaped queries become
  how-to prompts, branded queries branded prompts, comparison cues (`vs`, `alternative`,
  `বনাম`) comparison prompts and local cues (`near me`, `কাছাকাছি`, `--local-term`) local
  prompts; prompt text is only your query plus a fixed, listed template. Selection is
  deterministic, capped and de-duplicated; queries with control characters, `@`, URLs, long
  digit runs, instruction-like or personal-data-like text are filtered (a best-effort
  heuristic: queries come from strangers and prompts go to third-party LLMs, so review the
  file). The cost estimate of running the set is printed first; `--out` writes only after
  confirmation (or `--yes`), inside the project root, atomically, with the decision logged
  first, never over an existing file that is not a valid prompt set (even with `--force`) and
  never to project/tool config names. Not run against a real Search Console property.
- `omnirank track ai` estimate output: a per-engine breakdown table (calls, tokens, USD,
  price status), a confidence note (never "high"), an assumptions list, and `--budget USD`, a
  what-if that prints how many runs of the prompt set fit a budget (implies `--estimate`;
  sends nothing). Prices are still the dated table (Perplexity UNVERIFIED).
- A static project site in `docs/site/` (HTML and CSS only: no scripts, no fonts or assets
  from other hosts): landing page, install, commands, SEO for Claude Code, the schema.org
  generator, the AEO checklist, evidence and limits, a sourced comparison, a cost-comparison
  page, State of GEO and an FAQ. Its JSON-LD is produced by `omnirank schema generate`;
  `scripts/build-site.py` regenerates it, the sitemap, `llms.txt` [experimental] (not a
  ranking or citation lever), `llms-full.txt` and `facts.json` deterministically (`--check`
  exits 1 when committed files are stale). Tests check the committed site is in sync and that
  an in-process `omnirank sweep` finds no error-level finding and scores 90 or more. Whether
  GitHub Pages is enabled, and the live scores, are UNVERIFIED; an unrun deployment workflow
  example is in `docs/integration/pages-deploy.workflow.yml.example`.
- `docs/launch-checklist.md`: the off-repo launch tasks as a manual checklist, every item
  unchecked and marked NOT DONE.
- `docs/state-of-geo/` (method, dataset schema), `scripts/state-of-geo/aggregate.py` (opt-in
  sweep reports to a CSV/JSON dataset and summary tables, deterministically; formula-safe
  CSV) and `scripts/state-of-geo/cost_comparison.py` (fills the cost-comparison page from
  measured `track ai` run records; with none, every cell reads "not measured yet"). No data
  has been collected.
- Config schema: new optional `report.cta` boolean (both schema copies).
- `omnirank mcp` gains six read-only, offline tools over files inside the root: `keywords`
  (Search Console CSV only; the API form is not offered), `logs` (smaller budgets than the
  CLI: 256 MiB inflated and 2,000,000 lines per file, at most 60 s), `report` (HTML, Markdown
  or CSV text returned in the result; no `out`, no `pdf`, nothing written), `backlinks_import`,
  `pack_entity` and `pack_local`. Each has a strict schema (`additionalProperties: false`),
  root confinement with the existing denylist and a per-argument extension allow-list, and
  the usual output cap; tests check that the root is unchanged and that no socket is opened.
  `brief`, `track discover`, `cms`, `monitor`, `portfolio`, `scanner`, `connect ga4
  ai-referrals` and `crawl` are not exposed (reasons in `docs/mcp.md`). Still not tried with
  a real MCP client.
- `omnirank crawl <url>`: a polite site crawler. It obeys robots.txt for the `OmniRank`
  user-agent, identifies itself, rate-limits (`--delay`, a larger `Crawl-delay` wins up to
  30 s), caps concurrency (`--concurrency`, at most 8), stays on the start host and keeps to
  URL / depth / byte / time budgets (`--max`, `--depth`, `--max-page-bytes`,
  `--max-total-bytes`, `--max-seconds`). Every request, every redirect hop and every robots.txt
  hop goes through the same SSRF egress policy as `omnirank mcp` (public addresses only unless
  `--allow-private-network`). It records redirect chains and loops hop by hop, status codes,
  canonical, meta robots / X-Robots-Tag, title / h1 / description, hreflang, word count, links
  with anchor text and rel, and images without alt or dimensions. Site analysis: internal link
  graph (in/out degree, depth), orphan pages, sitemap-vs-crawl diff, broken links, exact and
  near-duplicate content (Jaccard >= 0.90 on 5-word shingles), duplicate titles and
  descriptions, canonical and hreflang checks (validity, reciprocity, self-reference) and a
  soft-404 heuristic tagged `[experimental]`. `--check-external` also requests linked external
  URLs (robots.txt obeyed, `--external-per-host` per host, 200 in total). Custom extraction
  with `--extract name=css:|xpath:|regex:` runs in a killable worker with a per-page time
  budget (`--extract-budget`). Exports JSON, CSV (formula-injection safe) and SARIF
  (`--format`), written only inside the current directory (`--out`, default
  `.omnirank/crawl`). Responses are requested uncompressed and any gzip/deflate body is decoded
  incrementally under the page cap (stacked or unknown encodings are refused). Optional
  `--render --render-trusted-site` uses Playwright only if it is already installed (not a
  dependency); every browser sub-request is answered through the crawl's own guarded fetch.
  `--render` was NOT RUN against a real Playwright/Chromium (a fake browser is used in tests),
  and whether Chromium's own speculative connections are fully contained is UNVERIFIED. No
  crawl of a real public site was run. Not exposed over MCP. See
  [docs/crawl.md](docs/crawl.md).
- Crawl review fixes (before release): the flag `--regex-budget` is renamed `--extract-budget`
  (it now covers CSS and XPath too; never released, so no alias), and crawl robots.txt
  matching follows RFC 9309 (longest match, Allow wins ties, `*` and `$`, redirects followed
  up to 5 hops) on every Python version; the earlier "conservative" fallback for Python
  3.11-3.13 is gone.

### Changed

- **Scoring: scores can shift (sites missing only llms.txt score HIGHER).** `llms.txt` and
  `llms-full.txt` are an `[experimental]` agent/developer-convenience interface and not a
  ranking or citation lever (Google has said it does not use them; attributed to the owner's
  notes, Google's page not read: unverified), so `geo.llms.missing`, `geo.llms-full.missing`,
  `geo.llms-full.forbidden` and `geo.citation-licence.missing` are now `info` (were
  `error`, `error`, `error`, `warning`), and a missing `llms.txt` costs 0 `geo` points (it
  cost 13, or 13 more with `llms-full.txt`). `geo.ai-allowlist.missing` and
  `geo.ai-allowlist.blocked` are `info` too (were `error`) and no longer tell you to allow AI
  crawlers: blocking is a legitimate owner choice, see `crawler-policy`. The four gates
  (`llms-txt`, `llms-full`, `citation-licence`, `ai-allowlist`) deliberately KEEP their slot
  in the `geo` divisor (5 gates), so every remaining gate keeps exactly its old weight: a
  missing `facts.json` still costs 13 `geo` points. The `crawler-policy` gate is not in the
  divisor; a configured-policy mismatch is a warning of 3 raw points, i.e. 4 `geo` points
  (3 over the divisor of 75). The gate names stay in the `failOn` enum, so existing configs
  validate, but `llms-txt`, `llms-full` and `ai-allowlist` can no longer fail a build (18 of
  43 gate names can). Every doc, gate message and skill that mentions llms.txt now says
  `[experimental]` and "not a ranking or citation lever"; tests enforce it. The files
  `omnirank geo` writes are unchanged.
- Git child processes (blog pack history, `apply`, `connect indexnow`) get stdin from
  `/dev/null`; the blog pack and `apply` set `core.fsmonitor=false` and
  `log.showSignature=false`, and the blog pack reads old versions with `git show
  --no-textconv`.
- `schema generate --page` and `schema validate <url>` now exit 2, not 1, when the page cannot
  be fetched (1 stays "required gaps remain" / "invalid"), matching `aeo`. `aeo` now names the
  fetch error instead of printing "status 0".
- `apply` exits 2 and says so when the audit could not fetch a page and there is nothing else
  to write; it no longer reports a bare "Nothing to write" with exit 0.
- `prescribe --write` (and `fix --write`) still exits 2 and writes nothing; its message now
  ends by pointing at `omnirank apply --write`.

### Deprecated

- `omnirank audit` and `omnirank fix` remain as aliases of `sweep` and `prescribe` for one
  more release, and print `omnirank: "audit" is now "sweep"; the old name still works for
  one more release.` (likewise `fix` to `prescribe`) to stderr.
- The config key `crawlers.allowAI` is deprecated: it was never read. Use `crawlerPolicy`.

### Security

- `apply` / `apply_preview` no longer run `git status`, which executes a repository's
  clean/process filter on stat-dirty files: dirtiness comes from plumbing plus a raw-byte
  hash, and git children run with hooks, fsmonitor and lazy fetch off (IndexNow's diff too).
- Fetch byte limits now apply to **decoded** bytes (`omnirank/netguard.py`): requests offer
  only `Accept-Encoding: gzip, deflate`, compressed bodies are decoded alongside the download
  in bounded steps and cut at the limit (decompression bombs), and any other
  `Content-Encoding` (`br`, `zstd`, stacked encodings such as `gzip, br`) is refused without
  decoding. Behaviour change for `omnirank mcp`: a site that answers with an encoding it was
  not offered is now reported as not fetched (messages and the `--allow-private-network` hint
  are unchanged). Bodiless responses (HEAD, 1xx, 204, 304) are not refused for their
  `Content-Encoding` header; `Content-Length: 0` counts as bodiless only when it is the sole
  framing header (not with `Transfer-Encoding` or a repeated `Content-Length`).
- URL validation re-checks the host for an IP literal AFTER IDNA normalisation
  (`http://８.８.８.８/`, `http://127。0。0。1/` are IP literals and are policed as such); this
  applies to `omnirank mcp` too.
- Write confirmations, the `connect` action log and the result JSON printed after a write
  never show unsafe characters raw: C0/C1 controls, the Arabic letter mark, U+200B, LRM/RLM,
  U+2028/9, bidi embeddings/overrides/isolates, U+2060-2064, the BOM, U+FFF9-FFFB and the tag
  characters (`connect/confirm.py`). They appear as `?` in summaries and URLs and as `\uXXXX`
  escapes in JSON bodies and log lines. This applies to all connectors. ZWNJ, ZWJ and U+FE0F
  are kept (Bengali and emoji need them).

### Fixed

- Fetch deadlines: netguard caps a request's socket timeouts by the time left and checks the
  deadline and cancel flag when headers arrive (bodiless responses too); the connect API
  client enforces its 120 s budget while a body streams. Naver findings use only the four
  evidence tags. `track ai` no longer claims the batch "stops before exceeding" `--max-cost`
  (one call can overshoot its estimate).
- The crawler-policy report no longer depends on the Python version: the root path is judged per
  group by a pure-Python RFC 9309 matcher (longest match, Allow wins ties, `*` and `$`), so
  results are identical on 3.11 to 3.14; "not evaluated" is now only for a file that is clearly
  not a robots.txt (reason printed). `Crawl-delay`/`Sitemap` lines no longer split a group, group
  tokens match exactly, vendor fallbacks (Applebot, Amzn-SearchBot) are labelled, and the byte
  cap (500 KiB) is stated when it fires.
- An `allow` snippet can no longer emit `Disallow: /`: a `*` rule that disallows the whole site
  is not copied (the header says so), the group ends with `Allow: /`, and the header warns that
  existing groups for the same tokens MERGE (naming them).
- llms.txt [experimental] (not a ranking or citation lever) / llms-full.txt / facts.json wording no longer pitches citations or ranking anywhere
  (README, docs, wiki, skills, gate messages); `tests/test_llms_wording.py` now requires "not a
  ranking or citation lever" in every paragraph that names the files and bans pitch phrases.
- `omnirank cms wordpress` journal states follow what happened on the site (security
  review): a change is `unknown` until read back, then `applied`, `not-applied` or
  `modified-unexpected` (stored value recorded); a 2xx answer followed by the old value is
  `unknown`; a failed POST that leaves a third value is a non-undoable `conflict` (exit 2,
  logged `failed`); a crash after the POST leaves an `in-progress` journal that undo accepts;
  the precondition is checked again after confirmation, immediately before each POST, in
  apply and undo; undo of a `modified-unexpected` change shows the stored value and needs
  explicit confirmation; plan links are validated.

## [0.4.0] - 2026-08-04

**"OmniRank finds where your site contradicts itself."** 19 new finding ids, a new
`security` layer, and the scoring fix that had to land before any of them.

This release writes nothing. `omnirank fix` still previews diffs and modifies no
file — v0.3.0's strings promising `--write` "in v0.4.0" were corrected rather than
honoured, because auditing better is zero-risk and a richer audit is what earns
the right to edit files later.

### Changed — scoring (behavioural)

- Each layer's 100-point budget is now divided by the number of gates that layer
  actually has, instead of being a flat constant. One maximally-broken gate costs
  its layer exactly `1/N`, and a layer reaches 0 only when **every** one of its
  gates is maxed. Under the old model, seven broken gates zeroed a layer whether
  it had seven gates or thirty — so each of this release's eight new `seo` gates
  would have made saturation cheaper (44% of the layer to floor it at 16 gates,
  29% at 24). `GATE_CAP` is unchanged and still caps any single gate.
  **Scores from 0.3.0 and 0.4.0 are not comparable.**

### Added — `security` layer

`security.hsts.missing`, `security.hsts.short-max-age`, `security.nosniff.missing`,
`security.csp.absent`, `security.referrer-policy.missing` — all `info`, all costing
zero points. The gap analysis puts header grading out of scope by identity, so
these are reported as inventory facts and never graded. `HSTS_MIN_MAX_AGE` is
OmniRank's own floor and the finding says so; no claim is made about any browser
preload list. CSP **absence** is reported; CSP **contents** deliberately are not.

`security.mixed-content.subresource` (error) and `security.https-redirect.missing`
(error) are the two that break something observable. Mixed content is suppressed by
`upgrade-insecure-requests` and ignores `<link>` rels that are not subresources.
The layer enters `layersRun` only when it actually ran.

### Added — indexability contradictions

`seo.robots-sitemap.disallowed`, `seo.canonical-target.noindexed`,
`seo.canonical-target.not-found`, `seo.canonical-target.redirects`,
`seo.hreflang-noindex.alternate`. Every one is provable from the site's own
declarations. Canonical targets outside the crawled set are probed once each,
deduplicated, capped at 25 per audit; anything past the cap is `budget-exceeded`
in `notEvaluated`, never skipped silently.

### Added — structured data

`seo.schema-required.missing-property` validates Google's required rich-result
properties for Article/NewsArticle/BlogPosting, Product, FAQPage, BreadcrumbList,
Organization and LocalBusiness. `warning`, not `error`: the table is a transcription
on a fixed date with no freshness test, and a stale required-property table
fabricates errors. Every finding states that the markup is valid schema.org and
that what is unmet is Google's requirement — two different claims.

### Added — on-page

`seo.image-alt.missing` (never fires on `alt=""`, which is the spec's decorative
marker), `seo.heading-order.skipped`, `seo.link-text.empty`, `seo.link-text.generic`
(info, English-only word list), `seo.lang.missing` (error — a missing `lang` makes
`bands.resolve_band()` measure a non-Latin page against the Latin word band, so
`aeo.answer-block.length` reports a problem that does not exist).

### Added — report schema (additive)

`"security"` in the layer enum; `"matcher-unsupported"` and `"budget-exceeded"` in
the `notEvaluated` reason enum. Reports written before 0.4.0 still validate.

### Notes on Python version

`urllib.robotparser` became RFC 9309 compliant in **Python 3.14**. On 3.11–3.13 it
ignores path wildcards and matches rules in file order, so it can report a URL as
disallowed that RFC 9309 says is allowed. `seo.robots-sitemap.disallowed` probes
the interpreter's actual behaviour and, when the site's published rules need a
capability this interpreter lacks, records `matcher-unsupported` in `notEvaluated`
rather than answering. Coverage of that one gate is therefore broader on Python
3.14+ than on 3.11–3.13; correctness is identical on both.

## [0.3.0] - 2026-08-04

"The locator." OmniRank can now say which file is wrong and show the diff that would
fix it — while writing nothing. Actual file modification is v0.4.0. The split is
deliberate: the locator is the entire competitive moat and the riskiest component, so
it ships and gets proven before anything gains write access.

### Added

- `scripts/py/omnirank/registry.py` — all 48 finding ids mapped to a `fixTier`
  (`mechanical` / `templated` / `drafted` / `advisory` / `infrastructure`) plus their
  severity, layer and gate. Two coverage tests assert the registry and the emitting
  code cannot drift apart in either direction, so a new finding id cannot ship
  untiered. `seo.crawl-hygiene.not-found` and `seo.crawl-hygiene.server-error` are
  registered as `reachable=False`: their emitting function still exists and is still
  tested, but `audit_site()` never calls it, which is why v0.2.1 removed the gate from
  `audit.failOn`.
- `scripts/py/omnirank/applicability.py` — a per-occurrence `safe` / `unsafe` /
  `display-only` verdict, computed as the minimum of the tier ceiling, the locator's
  confidence, the edit's blast radius and any protected-surface ceiling. Every input
  can demote; none can promote. Protected surfaces (robots.txt and crawler directives,
  `noindex` and sitemap membership, canonical and hreflang sets, any licence grant)
  cap at `unsafe`; `geo.ai-allowlist.blocked` caps at `display-only` permanently,
  because reversing a deliberate AI-training opt-out is an editorial decision, not a
  defect fix.
- `scripts/py/omnirank/framework.py` — detects `next-app-router`, `next-pages-router`,
  `astro`, `nuxt`, `sveltekit`, `hugo`, `jekyll`, `eleventy`, `wordpress`, `static` or
  `unknown` from files on disk, with a confidence and the evidence that decided it.
  `unknown` is a first-class outcome: a bespoke project is the common case and a
  confident wrong answer is worse than an admitted absence.
- `scripts/py/omnirank/locator.py` — resolves a finding's URL to `{path, line,
  confidence}`. `next-app-router` is implemented properly: route groups `(marketing)`
  are non-routing and dropped from the match; private folders `_components` and
  parallel-route slots `@modal` both disqualify the path they prefix from route
  candidacy entirely — a page nested under either is served by no URL at all, not
  merely reachable at a shorter one. `[slug]`, `[...slug]` and `[[...slug]]` are
  handled too, along with the line of the `metadata` export. A page exporting
  `generateMetadata` instead is named but refused — the value is computed at request
  time and this tool does not rewrite function bodies. `static`, `jekyll` and `hugo`
  resolve by path convention, to source pages rather than to built output a rebuild
  would erase. Every other framework returns `none`, honestly. Two equally specific
  matches return `none` rather than a guess.
- `scripts/py/omnirank/fixes/` — diff generators for the four `mechanical` findings:
  `seo.canonical.missing` (single-route files only), `seo.canonical.relative`,
  `seo.canonical.chained` (only when the onward target is provably terminal) and
  `seo.schema.no-context` (only when exactly one JSON-LD node is unambiguous). Edits
  are byte splices matching the file's own quote and self-closing style; idempotency
  comes from detecting the existing tag, never from a marker comment. Nothing in the
  package opens a file for writing, and a test asserts it.
- `omnirank fix` — audits, locates, prints the unified diff and a reasoned list of
  what it could not fix. Exits `1` when a diff exists so CI can gate on it, `0` when
  there is nothing to fix. `--json` emits the plan as structured data, including
  `"wrote": []`. **There is no `--write` flag**: passing one exits `2` with a message
  naming v0.4.0, before any network call. Shipping it as a no-op would be worse than
  not shipping it.
- `fixTier` and `applicability` in `schemas/report.schema.json`, both additive and
  optional, and `docs/fix-preview.md`.
- `stack.framework` accepts `next-pages-router`, `hugo` and `eleventy`. Additive:
  every previously valid value still validates, and `next-pages` remains the
  historical spelling of `next-pages-router`.

### Removed

- `Finding.auto_fixable` and the `autoFixable` key in report output. Only
  `gates/seo.py` could ever set it, so it described which module a finding lived in
  rather than whether applying it unattended was safe: it marked `seo.h1.multiple`
  (reorders headings, and "keep the first" is wrong on any banner-`h1` layout) and
  `seo.description.long` (truncates public SERP copy) as fixable, while missing
  `seo.schema.no-context` and `seo.canonical.chained`, which are genuinely mechanical.
  The `autoFixable` property remains in `schemas/report.schema.json`, unemitted, so
  reports written before 0.3.0 still validate.

## [0.2.1] - 2026-08-04

"Stop the silent passes." OmniRank's stated promise is that it never fabricates and
never reports a pass or fail for a gate it could not actually run. This release closes
every place that promise was actually broken, confirmed by executing the real code
against a real 57-URL site.

### Fixed

- Five confirmed false positives: `seo.py` and `jsonld.py` matched HTML attribute
  VALUES case-sensitively, so perfectly valid markup emitted build-failing findings --
  `meta name="Description"`, `rel="Canonical"`, `hreflang="X-Default"`,
  `script type="application/LD+JSON"`, and `...ld+json; charset=utf-8"` (a `;charset`
  parameter is not part of the MIME type per RFC 2045). `site.py` already matched
  `rel` case-insensitively; the comparison is now extracted once into a new shared
  module, `omnirank/html.py`, that every gate module imports from.
- The score model saturated to 0 on real sites. `score()` charged a flat 10 points per
  error finding with no cap, so one gate failing on every page of a 57-URL site (a
  missing `<h1>` on every template) cost 570 points against a 100-point layer -- `seo`
  and `aeo` both read 0, with no information left to act on. Each GATE's contribution
  to its layer is now capped (`GATE_CAP = 15`): one gate firing on every page is one
  problem to fix, not fifty, but a second, distinct broken gate still adds its own cost.
- `aeo.faq.too-few` fired as a build-failing error on every page with fewer than 3 FAQ
  pairs, including pricing pages, about pages and 404s (57 times on one real site).
  Downgraded to a warning. Also fixes a real counting bug --
  `len(find_all("dt")) or len(find_all("details"))` short-circuited on any non-zero
  `<dt>` count, so a page mixing both markup styles undercounted; now summed, since a
  `<dt>` is never itself a `<details>` and the two can never double-count the same pair.
- `crawl-hygiene` was accepted by `omnirank.config.schema.json`'s `audit.failOn` enum,
  but `hygiene.check_removed()` -- crawl-hygiene's only source -- was never called from
  `audit_site()`, so `--fail-on crawl-hygiene` could never match anything. Removed from
  the enum: no config field supplies the removed-URL list the check needs, and a
  config-accepted gate name that can never fire is its own kind of fabrication.
  `hygiene.check_sitemap()` was equally unwired despite distinguishing a redirecting
  sitemap entry (warning) from a genuinely dead one (error) -- a real signal the
  blanket `seo.page.unreachable` error cannot give. Wired into `audit_site()`, checked
  only against targets not already confirmed reachable, so a healthy sitemap is never
  double-fetched.
- `geo.license` silently defaulted to `CC-BY-4.0` when unset, so generating GEO
  artifacts for a site with no licence configured published an irrevocable grant
  permitting commercial reuse of content the owner never licensed -- the same class of
  defect as everything above, but the most consequential instance, since the assertion
  is legally operative and published to the open web. `build_facts`/`build_llms_txt`/
  `build_llms_full` (Python) and `buildFacts`/`buildLlmsTxt`/`buildLlmsFull` (Node) no
  longer infer a licence: an absent `geo.license` now resolves to the same "grant
  nothing" behaviour as the explicit opt-out `geo.license: "none"` (or `null`) --
  artifacts still generate, stating plainly that no reuse licence is granted instead of
  asserting one. (An earlier version of this fix made an absent `geo.license` raise
  instead, which broke zero-config `geo` generation entirely -- `omnirank geo <url>`
  with no `--config` always exited `2`, since the in-memory default config has no `geo`
  section to carry a licence choice. Defaulting to no grant is exactly as safe as
  refusing to run, and doesn't cost that headline zero-config feature.) The CLI prints a
  one-line stderr notice naming `geo.license` when it was absent, so the "no rights"
  default is never chosen silently -- an explicit `"none"` is a deliberate choice and
  gets no such notice. `ConfigError` / `Error` remain available for other unusable-config
  cases; they are simply no longer raised for this one.

### Added

- A top-level `notEvaluated` array on the report -- `{gate, url|site, reason}`, reason
  from a closed enum (`no-sitemap`, `page-unreachable`, `not-applicable`,
  `adapter-absent`). Additive/optional in `schemas/report.schema.json`; a report
  written before this release still validates. Populated where the tool previously
  stayed silent: no sitemap found (`audit_site` fell back to the homepage and reported
  a 1-URL audit as if that were the whole site -- now also emits `seo.sitemap.missing`,
  error, gate `sitemap-health`), and any page that could not be fetched (its per-page
  gates -- `seo`, `aeo`, `perf` -- are now recorded rather than silently skipped). The
  console summary gets a short "NOT EVALUATED" section so this is visible without
  opening the JSON report.

## [0.2.0] - 2026-08-03

### Added

- Site-level gate pass running across all collected pages, enabling findings a
  single-page view cannot produce: duplicate titles and descriptions, `noindex`
  pages listed in the sitemap, canonical chains, and non-reciprocal hreflang.
- Script-aware AnswerBlock bands. `str.split()` returns one token for an entire CJK
  paragraph, so the 40-60 word band flagged every compliant Chinese, Japanese, Thai and
  Khmer answer block as far too short. Those scripts now measure characters; Bengali,
  Hindi and Arabic are space-delimited and keep word counting. Configurable per script
  via `aeo.answerBlock`.
- The `perf` layer, declared in the report schema since 0.1.0 with no gate emitting it,
  now carries four gates derived from the HTTP response: response time, HTML weight,
  compression and render-blocking head scripts. No browser metric is measured or implied.

### Changed

- `audit_site` collects each fetched page into a `PageData` record rather than
  discarding its HTML, which is what makes the cross-URL pass possible.
- The `perf` response-time gate is named `response-time`, not `ttfb` as in an earlier
  draft of this release. `page.elapsed_ms` brackets the whole `client.get()` call — DNS
  through reading the complete response body — not the time to the first byte, and
  reporting it as TTFB overstated the real figure several-fold, producing findings that
  vanished on re-measurement. Its thresholds are raised accordingly (`RESPONSE_WARN_MS =
  2000`, `RESPONSE_ERROR_MS = 5000`) to reflect that it measures a full download, not
  server think-time. Never shipped in a release under the old name, so there is no
  finding id to preserve.

### Fixed

- `seo.duplicate-title.shared`/`seo.duplicate-description.shared` no longer fire on a
  full hreflang cluster (e.g. locale pages that all declare each other as alternates and
  share a brand-name `<title>`) — hreflang exists precisely to stop engines
  consolidating those pages, so flagging them as duplicates and telling the user to
  differentiate them was backwards.
- `audit_site` no longer marks `aeo`/`perf` as having run — and scores them a silent
  `100` — before any page was actually fetched. An audit of a wholly unreachable target
  now omits `aeo` and `perf` from the score map entirely instead of reporting a
  fabricated pass.
- `site.py`'s canonical/hreflang gates now resolve relative `href`s against the page URL
  (`urljoin`) before comparing, instead of only handling absolute URLs, and match
  `rel="canonical"`/`rel="alternate"` case-insensitively per the HTML spec.
- Hreflang reciprocity now checks the full set of an alternate's declared hrefs rather
  than a last-write-wins `lang -> href` map, so a page with two `hreflang` entries no
  longer silently drops the earlier one's back-link.
- `noindex` detection now tokenises on whitespace as well as commas
  (`content="noindex nofollow"`) and recognises `content="none"`, both of which Google
  honours and both of which the previous comma-only split missed.
- `read_sitemap` now XML-unescapes each `<loc>` (`&amp;` -> `&`), so a spec-compliant
  sitemap URL containing an escaped query string is fetched at its real address instead
  of 404ing on the literal escaped text.
- `read_sitemap` now detects a `<sitemapindex>` and recurses one level into the child
  sitemaps' `<loc>` entries, respecting `sampleSize`, instead of auditing the index's
  XML files themselves as if they were web pages.
- A `bs4.XMLParsedAsHTMLWarning` filter is installed at package import, silencing the
  warning spam previously printed for every XML document OmniRank parses.
- `perf.page-weight.heavy` reports byte counts consistently (`bytes` and `KiB`, not a
  truncated `KB` figure that could round the same value below its own stated threshold).

## [0.1.1] - 2026-08-03

### Fixed

- JSON-LD parsing no longer crashes on pathologically nested documents.
  `json.loads` raises `RecursionError`, which is not a `JSONDecodeError`, so it
  escaped the existing handler and took down the whole scan on untrusted markup.
  Both parse sites now report the document as malformed instead. The depth cap
  added in 0.1.0 protected only the traversal, not the parse.

## [0.1.0] - 2026-08-03

### Added

- Plugin manifest and skill loader.
- `omnirank.config.json` JSON Schema, with `env:` pointers as the only permitted secret form.
- Shared report schema and the `Finding` / `Report` model, with per-layer scoring.
- `audit` skill: SEO, AEO, GEO, crawl-hygiene and JSON-LD gates.
- 403-versus-404 discrimination on `.txt` and `.json` artifacts, which identifies the
  OpenNext/CloudFront dynamic-route failure rather than reporting a generic miss.
- Real-only fabrication guards: unbacked `AggregateRating` and anonymous `Review` are errors.
- `geo-artifacts` skill: `llms.txt` [experimental] (not a ranking or citation lever), `llms-full.txt` and `facts.json`, via a Python crawl
  path and a Node in-repo path producing identical output.
- `omnirank` CLI with a zero-config URL mode and CI-usable exit codes.

[Unreleased]: https://github.com/bemoshiur/OmniRank/compare/v0.5.0...HEAD
[0.5.0]: https://github.com/bemoshiur/OmniRank/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/bemoshiur/OmniRank/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/bemoshiur/OmniRank/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/bemoshiur/OmniRank/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/bemoshiur/OmniRank/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/bemoshiur/OmniRank/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/bemoshiur/OmniRank/releases/tag/v0.1.0
