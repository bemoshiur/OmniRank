# Content briefs (`omnirank brief`)

New in v0.5.0. `omnirank brief` builds a content brief for a keyword from SERP data and the
pages that rank for it, and can score one of your own pages against it. Everything it
computes is a **heuristic `[experimental]`**: word statistics from the pages analysed, not a
ranking factor and not a prediction of where any page will appear. The output says so.

```bash
# Offline: a SERP JSON you already have (the tested path; no key, no cost)
omnirank brief "cold brew coffee" --serp-file serp.json
omnirank brief "running shoes" --serp-file serp.json --page page.html --sitemap sitemap.xml
omnirank brief https://example.com/running-shoes --serp-file serp.json --format json

# Your own Serper.dev key (estimate printed first, then y/N)
SERPER_API_KEY=... omnirank brief "cold brew coffee" --serp-provider serper --estimate
SERPER_API_KEY=... omnirank brief "cold brew coffee" --serp-provider serper

# Your own DataForSEO login:password; you must state your price per query
DATAFORSEO_CREDENTIALS=login:password omnirank brief "চা বানানোর নিয়ম" \
    --serp-provider dataforseo --hl bn --price-per-query 0.002
```

## What the brief contains

| Section | How it is computed |
|---|---|
| Recommended terms `[experimental]` | Words, 2-word and 3-word phrases used by **at least 2** analysed pages **and** by at least half of them, minus any phrase that is a whole competitor sentence, heading or title (see below). Ranked by pages using it, then total uses, then alphabetically. "Median uses per page" counts pages without the term as 0. At most 40 terms. |
| Subtopics `[experimental]` | The content words of each `h2`/`h3` heading (stopwords removed, de-duplicated, sorted) shared by the same threshold of pages, minus any that equal a whole competitor sentence, heading or title. |
| Questions | People-Also-Ask questions from the SERP payload (Google's text, not a competitor page). The number of question-style headings on competitor pages is reported; their text is not. |
| Length band `[experimental]` | Word counts of the analysed pages: min, max and quartiles (`statistics.quantiles(..., method="inclusive")`). A description, not a target. |
| Internal-link targets `[experimental]` | URLs from your `--sitemap` file whose path contains the query's words or a recommended single-word term. Ranked by number of matches, then URL. At most 10. |
| Your page `[experimental]` | With `--page FILE|URL` or a URL target: word count and where it falls against the band, the recommended terms it never uses, and term coverage (present / recommended, percent rounded down). Coverage is the only "score"; there is no blended score. |
| Pages | Every SERP result with "analysed" or the reason it was skipped. |

### Text processing (stdlib only)

* Visible text: `<head>`, scripts, styles, templates, SVG, iframes, forms, `<nav>`, `<footer>`
  and `<aside>` are removed. Block elements end a line; lines are split into sentences at
  `. ! ? ;` followed by a space, and at the Bengali danda `।`/`॥`.
* Tokens: NFC-normalised, case-folded runs of Unicode letters, digits and combining marks
  (so Bengali vowel signs stay inside words), plus ZWJ/ZWNJ.
* A term must start and end with a content word: not a stopword, not a number, at least two
  characters. The English and Bengali stopword lists in `omnirank/brief/constants.py` are
  hand-made heuristics. Entities are not recognised as such (word n-grams only).
* ZWJ/ZWNJ (U+200D/U+200C) are ignored when counting, so `র‍্যাব` and `র্যাব` are one term
  (shown in the first spelling seen). Limitation: other spelling variants (for example
  `য়` written precomposed vs. decomposed is handled by NFC, but different conjunct or
  vowel-sign choices are not) still count as different words.
* Caps: 2,000,000 HTML characters and 100,000 tokens per page; a page past a cap is
  analysed up to the cap and marked `truncated` in the JSON.

### Competitor text is never copied

Competitor pages are used for counting only. SERP titles and snippets are discarded when the
SERP data is read. The rule, however short the text:

* the whole token sequence (case-folded, punctuation removed) of every competitor sentence or
  line, every `h2`/`h3` heading and the page `<title>` is "competitor text";
* a term or subtopic whose full token sequence EQUALS competitor text of 2 or more tokens is
  dropped (so a heading such as "Fit and size" or "Steep time" never becomes a term);
* an n-gram that is only a PART of a longer competitor sentence stays: it is a statistic.

Tests check, for three fixtures, that no competitor sentence, heading or title of 2 or more
tokens appears as a term, a subtopic, or anywhere in the Markdown or JSON brief (the user's
own query is the only text you supply).

Output hygiene: every untrusted string (query, questions, URLs) has control and bidi
characters removed, is passed through `redact()` and then Markdown-escaped
(`\ | < > ` [ ] * _`); bare `http(s)://` and `www.` in questions are defanged (`https[:]//`,
`www[.]`). The whole brief is passed through `redact()` again before stdout or `--out`. JSON
output escapes control and format characters as `\uXXXX`.

## Fetching the result pages

The top `--top` (default 10, at most 20) result pages are fetched with plain HTTP GETs
through the same egress guard as `omnirank mcp`:

* only public `http`/`https` targets: loopback, private, link-local and metadata
  (169.254.169.254), CGNAT, ULA and wrapped private IPv6 addresses, `localhost`/`.local`/
  `.internal` names, user info and non-canonical numeric hosts are refused before anything
  is sent, and again at connect time (DNS rebinding);
* `robots.txt` of each site is read once and obeyed for the `OmniRank` user-agent. A 4xx
  means no rules; a 5xx or an unreachable file means the page is not fetched. Rules that
  this Python's parser cannot evaluate exactly (wildcards or overlapping Allow/Disallow on
  Python 3.11-3.13, see `omnirank/robots.py`) also mean the page is not fetched;
* redirects are followed up to 3 hops, each hop re-checked (address and robots);
* the request sends `Accept-Encoding: identity`. A response with any other
  `Content-Encoding` (gzip, deflate, br, zstd, ...) is skipped WITHOUT decoding it, so a
  compression bomb never expands. The body is read incrementally and reading stops as soon
  as more than 2,000,000 bytes have arrived (a declared larger `Content-Length` is refused
  up front); the text is decoded from those bytes only. So a page is at most 2 MB as
  received and decoded, never more;
* only `text/html` and `application/xhtml+xml`; 15 s per request, 120 s for all fetches of
  one brief. The User-Agent identifies OmniRank.
* skip reasons name the policy that refused the URL (there is no flag to allow private
  addresses in `brief`).

`--no-fetch` skips the pages (questions and the result list only).

## Paid SERP calls (BYOK)

| Provider | Call | Key (environment only) |
|---|---|---|
| Serper.dev | `POST https://google.serper.dev/search` with `{"q", "num", "gl", "hl"}` | `SERPER_API_KEY` (or `--serp-key NAME`), sent in the `X-API-KEY` header |
| DataForSEO | `POST https://api.dataforseo.com/v3/serp/google/organic/live/advanced` with one task `{"keyword", "location_code", "language_code", "depth"}` | `DATAFORSEO_CREDENTIALS` = `login:password` (or `--serp-key NAME`), sent as HTTP Basic auth |

The spending rules are those of `omnirank track ai`:

1. The cost estimate is always printed first. `--estimate` stops there (no key needed).
2. DataForSEO without `--price-per-query`, or an estimate above `--max-cost` (default
   $0.05), is refused before anything is asked or sent.
3. Then `[y/N]`; `--yes` answers in advance. A non-terminal stdin without `--yes` is refused.
4. `approved` is written to `.omnirank/connect-log.jsonl` before the call; then `sent`, or
   `failed` for ANY error after approval (including a response that cannot be parsed). The
   key is never in a URL, a log line or the output (`redact()`).
5. The call is sent once (no retries), only to the exact host above, redirects not followed,
   response at most 5 MB. The raw response is saved, redacted, under `.omnirank/brief/`
   BEFORE it is parsed, so a paid answer is kept even when it cannot be used; re-make the
   brief offline with `--serp-file`. A Serper answer without `searchParameters` uses your
   keyword.
6. `--serp-key` takes the NAME of an environment variable. A value that looks like a key
   (a long run of letters/digits, or a known key prefix such as `SK`, `AIZA`, `YA29`,
   `BEARER`) is refused, and the value is never printed; an unset variable is reported as
   "the environment variable named by --serp-key is not set".

### Provider facts and prices (checked 2026-11-29)

| Fact | Status |
|---|---|
| DataForSEO endpoint, JSON array body with one task, `keyword`/`location_code`/`language_code`/`depth` fields, task `status_code` 20000 = OK | Read on [docs.dataforseo.com](https://docs.dataforseo.com/v3/serp/google/organic/live/advanced/) |
| DataForSEO HTTP Basic auth, credentials not allowed in the URL | Read on [docs.dataforseo.com/v3/auth](https://docs.dataforseo.com/v3/auth/) |
| DataForSEO `people_also_ask` element shape (`items[].title`) | **UNVERIFIED** (not on the part of the page that was readable) |
| DataForSEO Live-mode price | **Not read**: the pricing page showed only "Starting price $0.0006 per SERP" for the Google SERP API. OmniRank does not guess; you pass `--price-per-query` |
| Serper.dev endpoint `https://google.serper.dev/search` and the `X-API-KEY` header | **UNVERIFIED** (seen in third-party code samples; the official docs were not readable). The cost estimate prints this note |
| Serper.dev price, ~$0.001 per query for the smallest pack, 2 credits for more than 10 results | **UNVERIFIED** (third-party pricing summaries; serper.dev shows "Get 2,500 free queries"). The estimate is labelled UNVERIFIED; `--price-per-query` overrides it |

## Writing the brief to a file

Default is stdout. `--out FILE` writes a **new** `.md`, `.json` or `.txt` file inside
`--root`; an existing file, an absolute path, `..`, a symlinked folder, `.env*`, key files,
lockfiles, `.git` and `.omnirank` (any letter case) are refused.

## Exit codes

0 brief produced; 1 the paid call was declined at the prompt; 2 usage error, refusal,
missing key, unknown price, over `--max-cost`, API or input failure.

## Limits

* Heuristics only. More coverage of common terms is not shown to cause better rankings.
* No search volume or keyword difficulty (that needs a paid index).
* Pages that block OmniRank in robots.txt, need JavaScript to show their text, or are not
  public are skipped, so the analysed set can be smaller than the SERP.
* SERP data is one snapshot from one location and language.

## Manual smoke test for the live providers: NOT RUN

The automated tests use offline SERP files and mocked provider responses only (no network,
no real key, no money). The live calls have **not** been run. To run them yourself
(each costs about one SERP query on your account):

1. `export SERPER_API_KEY=<your key>`; in an empty folder run
   `omnirank brief "cold brew coffee" --serp-provider serper --estimate`. Expect the estimate
   and "nothing was sent".
2. Run it again without `--estimate`; answer `y`. Expect one POST, a brief, a
   `.omnirank/brief/serp-*.json` file without your key, and `approved` then `sent` in
   `.omnirank/connect-log.jsonl`. Check your Serper dashboard shows one query (or two
   credits with `--top` above 10) and compare with the estimate.
3. Re-make the brief offline: `omnirank brief "cold brew coffee" --serp-file
   .omnirank/brief/serp-*.json`; expect the same terms.
4. `export DATAFORSEO_CREDENTIALS=<login>:<password>`; run
   `omnirank brief "cold brew coffee" --serp-provider dataforseo --price-per-query <your
   price>` and answer `y`. Expect one task in your DataForSEO dashboard, and check whether
   `people_also_ask` questions appear (the element shape is UNVERIFIED; if none appear while
   Google shows them, report it).
5. Wrong key: set a bad key and confirm the error is shown without the key, exit code 2.
