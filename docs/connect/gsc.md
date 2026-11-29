# Google Search Console connector (`omnirank connect gsc`)

New in v0.5.0. Read [README.md](README.md) first for the safety rules (dry-run writes, `y/N`,
non-interactive refusal, the action log, redaction, where credentials may live) and
[google-cloud.md](google-cloud.md) for setting up credentials.

Properties are written exactly as Search Console names them: a URL-prefix property with its
trailing slash (`https://example.com/`) or a Domain property (`sc-domain:example.com`).
OmniRank does not add a missing slash: a different string is a different property, so
`https://example.com` is refused with an explanation.

## Commands

| Command | What it does | Writes? |
|---|---|---|
| `connect gsc login --client-file PATH [--write-scope] [--verification-scope] [--open-browser]` | Desktop OAuth login; saves the refresh token outside the project (mode 0600) | local token cache only |
| `connect gsc logout` | Deletes the token cache | local only |
| `connect gsc sites [--json]` | Properties this credential can see, with permission level | no |
| `connect gsc sitemaps list --site P [--json]` | Submitted sitemaps, with submitted/indexed counts as Google reports them | no |
| `connect gsc sitemaps get --site P --sitemap URL [--json]` | One sitemap | no |
| `connect gsc sitemaps submit --site P --sitemap URL [--send] [--yes]` | Submits a sitemap (`PUT`) | **yes**, dry run unless `--send` |
| `connect gsc sitemaps delete --site P --sitemap URL [--send] [--yes]` | Removes a sitemap from Search Console (`DELETE`) | **yes**, dry run unless `--send` |
| `connect gsc query --site P --start D --end D [--dimensions ...] [--type web] [--data-state final\|all] [--max-rows N] [--json]` | Search Analytics, paginated with `startRow` | no |
| `connect gsc inspect --site P (--url URL ... \| --urls-file PATH) [--max N] [--json]` | URL Inspection with a local daily quota count | no (counts locally) |
| `connect gsc report --rows PATH [--inspections PATH] [--json]` | Derived reports, offline, from saved JSON | no |
| `connect gsc verify-token --site P --method FILE\|META\|DNS_TXT\|ANALYTICS\|TAG_MANAGER` | FILE/META/DNS_TXT: gets a verification token from Google and prints exact placement instructions. ANALYTICS/TAG_MANAGER: printed guidance only | no |
| `connect gsc indexing-api --content-type TYPE` | Checks the Indexing API rule (below); never sends anything | no |

All of them take `--root` (default `.`): the action log and the quota count live in
`<root>/.omnirank/`, and credential files inside `<root>` are refused.

Scopes: reads need `webmasters.readonly`; `sitemaps submit`/`delete` need `webmasters`
(log in with `--write-scope`); `verify-token` needs `siteverification.verify_only` (log in
with `--verification-scope`). If the saved login lacks a scope, the command says which flag
to log in with.

## Search Analytics (`query`)

Dimensions: `query`, `page`, `country`, `device`, `date`, `searchAppearance` (default
`query`). Types: `web` (default), `image`, `video`, `news`, `discover`, `googleNews`.
`--start` and `--end` are required (`YYYY-MM-DD`; Google reads them in Pacific time); there
is no default date range, an end date in the future is refused, and so is a dimension given
twice.

Rows are requested 25,000 at a time (Google's maximum `rowLimit`), advancing `startRow`
until a page comes back short. `--max-rows` (default 100,000, at most 1,000,000) stops earlier, and the output
then says `TRUNCATED` (`"truncated": true` in JSON): more rows may exist. Every row is
validated (key count matches the dimensions, numbers are finite and non-negative, CTR at
most 1); a malformed row is skipped and counted (`skippedRows`), never repaired.

`--json` prints `{site, startDate, endDate, type, dimensions, rows, skippedRows, truncated,
requests}`; that file is the input of `connect gsc report --rows`.

## URL Inspection (`inspect`) and the daily quota

Google's limit for URL Inspection is **2,000 queries per day and 600 per minute per site**
([usage limits](https://developers.google.com/webmaster-tools/limits), checked 2026-11-29;
the page shows no last-updated date). OmniRank:

- inspects URLs in the order you give them (`--url` repeated, or `--urls-file` with one URL
  per line; blank lines and lines starting with `#` are ignored; put the most important
  first), drops duplicates,
  and skips URLs that are not under the property (listed as `outside_property`, never sent);
- inspects at most `--max` URLs per run (default 20, at most 2,000);
- counts every request in `<root>/.omnirank/connect-quota.json` per property per day (the
  Pacific-time date; Google's page does not state the time zone, so that is an assumption),
  and stops before the count reaches 2,000 — the rest are listed as `not_inspected`;
- spaces requests so no more than 600 go out in any 60 seconds;
- never retries an inspection (a retry would use Google's quota without the local count
  seeing it) and stops at the first 401, 403, 429 or network failure rather than repeating a
  request that will fail the same way; a 400 for one URL is recorded and the
  batch continues;
- refuses to inspect if the quota file is unreadable or malformed, because today's count
  would be unknown;
- updates the count under an exclusive lock (`connect-quota.lock`, POSIX `flock`; no lock on
  Windows) and writes it to a fresh temp file moved into place atomically, never through a
  symlink, so two runs at once cannot lose counts.

The local count only sees requests OmniRank made from this project directory. Other tools
using the same property share Google's quota, so Google may still answer 429 first.

Each result keeps the fields Google documents in `UrlInspectionResult`: verdict, coverage
state, robots.txt state, indexing state, last crawl time, page fetch state, Google-selected
and user-declared canonical, rich-result verdict and detected types, and the link to the
result in Search Console. `mobileUsabilityResult` is marked deprecated by Google and is
passed through as given.

## Derived reports (`report`)

Computed offline from saved rows; nothing is fetched. Each needs certain dimensions in the
saved query and is listed under "not run" when they are missing:

| Report | Needs | Rule |
|---|---|---|
| Striking distance | `page` (and `query` if present) | Impression-weighted average position between 8 and 20 inclusive, at least 10 impressions |
| Low CTR for its position `[heuristic]` | `query` | CTR below half the median CTR of this property's own queries in the same position band (1-3, 4-7, 8-10, 11-20, 21+), at least 100 impressions; a band with fewer than 5 queries is "not evaluated". No industry CTR curve is assumed |
| Several pages for one query | `query` and `page` | Reuses the blog pack's cannibalization analysis; a row with non-whole clicks or impressions is skipped, never rounded. Several pages ranking for one query is not an error in itself |
| Top countries / devices | `country` / `device` | Clicks, impressions, CTR recomputed from the sums, impression-weighted position |
| Index coverage by template | `--inspections` file | Counts verdicts and coverage states per URL template (`/`, `/*` for one-segment paths, `/<first-segment>/*` otherwise) |

None of these says why something happens, and none is a promise of more traffic.

## Property verification helper (`verify-token`)

Google issues the token; OmniRank never invents one. `verify-token` calls the Site
Verification API's `getToken` and prints exact instructions:

- `META` (URL-prefix properties): the `<meta name="google-site-verification" content="..." />`
  tag for the home page `<head>`;
- `FILE` (URL-prefix properties): the file name and the URL it must be served at. Google's API
  page does not state the file's content, so the instructions say to download the file from
  Search Console's "HTML file" method; the commonly observed content is shown and marked
  UNVERIFIED;
- `DNS_TXT` (Domain properties): a TXT record `google-site-verification=...` on `@`.

- `ANALYTICS` / `TAG_MANAGER` (URL-prefix properties only; refused for `sc-domain:`):
  printed **guidance** only, from Google's help page (checked 2026-11-29) — the analytics.js
  or gtag.js snippet in the home page `<head>` with "edit" rights on the Analytics account,
  or the unmodified Tag Manager container snippet with its `<noscript>` part right after
  `<body>` and Publish or Admin permission on the container. No API call is made, and the
  output says OmniRank cannot confirm it.

A token with an unexpected shape (path separators, `..`, markup) is refused rather than
turned into a path or a tag. The output always says **NOT VERIFIED YET**: OmniRank does not
call the verify endpoint and never reports a property as verified. Press Verify in Search
Console; once verified, `connect gsc sites` lists the property. Keep the token in place:
Google re-checks it.

## The Indexing API rule

Google's Indexing API "can only be used to crawl pages with either JobPosting or
BroadcastEvent embedded in a VideoObject"
([quickstart](https://developers.google.com/search/apis/indexing-api/v3/quickstart),
checked 2026-11-29). `assert_indexing_api_allowed()` passes only those two types, and
`connect gsc indexing-api --content-type Article` (or any other type) exits 2 with that
reason and tells you to submit a sitemap instead. For JobPosting and BroadcastEvent it also
exits 2: publishing through the Indexing API is not built in this release, and nothing is
sent.

## Manual smoke test (NOT RUN)

Not run from this repository: there is no real Google account here. To check the connector
against your own property:

1. `omnirank connect google-cloud` and follow it; create a Desktop OAuth client.
2. `omnirank connect gsc login --client-file ~/.config/omnirank/client.json`; approve in the
   browser; check `ls -l ~/.config/omnirank/google-oauth.json` shows `-rw-------`.
3. `omnirank doctor` — expect `connector gsc ... ok` and the number of properties.
4. `omnirank connect gsc sites` — your property appears with its permission level.
5. `omnirank connect gsc query --site YOUR_PROPERTY --start <28 days ago> --end <3 days ago>
   --dimensions query page --json > rows.json`, then
   `omnirank connect gsc report --rows rows.json` — compare a few numbers with the
   Performance report in Search Console (same dates, same filters).
6. `omnirank connect gsc inspect --site YOUR_PROPERTY --url <a page> --json` — compare with
   URL Inspection in Search Console; check `.omnirank/connect-quota.json` counted 1.
7. `omnirank connect gsc sitemaps submit --site YOUR_PROPERTY --sitemap <sitemap URL>` —
   check the dry run prints the `PUT` and sends nothing; only then repeat with `--send` (log
   in with `--write-scope` first) and answer `y`; check `.omnirank/connect-log.jsonl`.
8. `grep -E 'ya29|1//|GOCSPX' .omnirank/connect-log.jsonl` — expect no match.
