# Google Analytics 4 connector (`omnirank connect ga4`)

New in v0.5.0. Read [README.md](README.md) first for the safety rules and
[google-cloud.md](google-cloud.md) for credentials (enable the **Google Analytics Data API**
and **Google Analytics Admin API** in the same Cloud project).

Everything here is **read-only**. OmniRank never changes a GA4 property, never creates a
stream or key event, and does **not** implement the Measurement Protocol (sending events to
GA4); server-side events are an owner-approved future item, not built.

## Commands

| Command | What it does | Network |
|---|---|---|
| `connect ga4 login --client-file PATH [--open-browser]` | Desktop OAuth login with `analytics.readonly` and `webmasters.readonly`; replaces the saved login (also usable for `connect gsc` reads) | Google OAuth |
| `connect ga4 tags [--root .] [--file PATH ...] [--expect-id G-...] [--json]` | Offline check of the gtag.js / Tag Manager snippets in your HTML files | **none** |
| `connect ga4 report --property ID --start D --end D --preset NAME [--max-rows N] [--top N] [--json]` | Data API `runReport` preset | Data API |
| `connect ga4 ai-referrals --property ID [--since 28d] [--json]` | AI-assistant referral sessions next to the Organic Search trend (two `runReport` calls; a LOWER BOUND) | Data API |
| `connect ga4 streams --property ID [--json]` | Data streams and their measurement IDs (Admin API) | Admin API |
| `connect ga4 key-events --property ID [--json]` | Key events configured (Admin API) | Admin API |
| `connect ga4 search-console-link --property ID` | Where to check the linked Search Console property | **none** (guidance) |

`--property` is the numeric GA4 property ID (`123456789` or `properties/123456789`), not the
`G-` measurement ID. `connect gsc login --analytics-scope` adds the same scope to a Search
Console login.

## Offline tag check (`tags`)

Reads every `.html`/`.htm` file under `--root` (or the `--file`s you name). It does not
follow symlinks and skips `.git`, `node_modules`, `.omnirank`, virtualenvs and build caches;
files over 5 MB are skipped and listed. **Findings only: it never measures or estimates
traffic.**

| Finding | Severity | Evidence | Meaning |
|---|---|---|---|
| `ga4.tag.duplicate` | warning | `[guideline]` | The same ID is loaded or configured more than once on a page (each extra `config` sends another page_view) |
| `ga4.tag.gtm-and-gtag` | warning | `[heuristic]` | Tag Manager and a direct gtag.js tag on one page; double counting if the container also has a GA4 tag (OmniRank cannot see inside the container) |
| `ga4.tag.gtm-only` | info | `[heuristic]` | Only Tag Manager: ID, page_view and Consent Mode live in the container |
| `ga4.id.missing` | error | `[standard]` | gtag.js without an ID and no `config` naming one |
| `ga4.id.not-ga4` | error | `[standard]` | A Universal Analytics `UA-` ID |
| `ga4.id.invalid` | warning | `[heuristic]` | An ID that does not look like `G-` + upper-case letters/digits. Other Google tag IDs (`AW-`, `DC-`, `GT-`, `GTM-`) are not flagged |
| `ga4.id.unexpected` | error | `[standard]` | The page's GA4 IDs differ from `--expect-id` |
| `ga4.page-view.missing` | warning | `[guideline]` | gtag.js is loaded but no `gtag('config', 'G-…')` runs |
| `ga4.page-view.disabled` | warning | `[guideline]` | `send_page_view: false` without a manual `gtag('event', 'page_view', …)` |
| `ga4.consent.missing` | warning | `[guideline]` | No `gtag('consent', 'default', …)` |
| `ga4.consent.order` | warning | `[guideline]` | The consent default runs after `config` |
| `ga4.tag.not-javascript` | info | `[heuristic]` | A `<script type="text/plain">` (often a consent manager) mentions gtag/GTM; not analysed |
| `ga4.tag.none` | info | `[standard]` | No tag found |

Sources: [Consent Mode](https://developers.google.com/tag-platform/security/guides/consent)
("call the `gtag('consent', 'default', ...)` command ... before any commands" that send
measurement data) and [page views](https://developers.google.com/analytics/devguides/collection/ga4/views)
(the `config` command "sends a pageview by default"), both checked 2026-11-29. The usual
`G-` + 10 character ID shape is **not stated** on those pages, so a malformed ID is only a
`[heuristic]` warning.

What is read, conservatively: only real, executable `<script>` elements (not inside
`<template>`, `<noscript>` or comments; not JSON-LD or other non-JavaScript types), and
inside them only JavaScript **code** — a tag written inside a string literal, a template
literal or a JS comment is ignored. A regular-expression literal containing a quote can
make the scanner treat the rest of that script as a string, so it may miss a tag (never
invent one). The scan is bounded so a hostile or huge page cannot hang it: at most 2,000
`gtag()` calls and 2 MB of inline script per document, and 50 M characters or 60 seconds per
run; when a bound is hit, a `ga4.scan.truncated` warning says what was not analysed. Exit 1
when there is a warning or error, else 0.

## Reports (`report --preset`)

Data API `POST https://analyticsdata.googleapis.com/v1beta/properties/{id}:runReport`
(scope `analytics.readonly`), paginated with `offset`/`limit` (at most 250,000 rows per
request per Google; OmniRank stops at `--max-rows`, default 10,000, and says TRUNCATED).

| Preset | Dimension | Metrics | Filter |
|---|---|---|---|
| `channels` | `sessionDefaultChannelGroup` | `sessions`, `engagedSessions`, `keyEvents` | — |
| `organic-landing` | `landingPage` | same | channel group = `Organic Search` |
| `countries` | `country` | same | — |
| `devices` | `deviceCategory` | same | — |
| `ai-referrals` | `sessionSource` | same | session source in the AI referrer list |

All names are from the [API schema](https://developers.google.com/analytics/devguides/reporting/data/v1/api-schema)
(checked 2026-11-29; `conversions` is no longer listed, so `keyEvents` is used). Rows with a
missing value, a negative or non-numeric metric, or the wrong number of columns are skipped
and counted, never repaired; a response whose headers do not match the request is refused.
If Google applied thresholding, the output says so. `--end` may not be in the future.
Pagination stops after 200 requests, or as soon as a page contains no usable row, and the
report then says TRUNCATED.

**Privacy.** Reports are aggregates. IP handling: Google states that "In Google Analytics 4,
IP masking is not necessary since IP addresses are not logged or stored"
([IP masking help page](https://support.google.com/analytics/answer/2763052), checked
2026-11-29); OmniRank never receives or requests IP addresses. Consent banners and regional
rules (e.g. GDPR) still apply to the tag itself; see the Consent Mode findings above. `landingPage` excludes the query string; anything that
looks like an e-mail address in a dimension value is replaced with `[email removed]`. No
user-level data is requested.

### AI-assistant referrals are a LOWER BOUND

`ai-referrals` matches GA4's `sessionSource` exactly against
`scripts/py/omnirank/data/ai_referrers.json` (a packaged data file; each entry has its
`source` and `checked_on`): `chatgpt.com`, `chat.openai.com`, `perplexity.ai`,
`www.perplexity.ai`, `gemini.google.com`, `copilot.microsoft.com`, `claude.ai`. Only
ChatGPT's tagging is documented by its vendor (OpenAI: ChatGPT search adds
`utm_source=chatgpt.com`); for the others the list holds the official product domain and
whether a referrer is sent is UNVERIFIED. Many assistants and in-app browsers strip the
referrer, so their visits land in Direct: the number printed is "at least N sessions",
never a total.

### AI referrals vs organic search (`ai-referrals`)

`connect ga4 ai-referrals --property ID [--since Nd] [--json]` reads the last N days
(`--since`, `1d`..`365d`, default `28d`) **ending yesterday**, because today's data is still
coming in. It makes two read-only `runReport` calls with the documented names above:

1. dimensions `date` + `sessionSource`, metrics `sessions`, `engagedSessions`, `keyEvents`,
   filtered to the AI referrer list;
2. dimension `date`, same metrics, filtered to the channel group `Organic Search`.

It prints the AI totals and per assistant ("at least N"), the Organic Search totals,
"at least N AI-referred sessions per 100 Organic Search sessions" (left out when there were
no organic sessions), and the first half of the window against the second half for both.
`--json` adds one entry per day. Rows with a malformed date, a date outside the window or a
source that is not on the list are skipped and counted, never guessed. The same LOWER BOUND
caveat applies; nothing about individual users is requested. Exit 1 when either report was
TRUNCATED (100,000 rows), 2 on a bad `--since`/`--property` (checked before any credential is
read) or an API error.

## Admin reads

`streams` (`GET /v1beta/properties/{id}/dataStreams`) and `key-events`
(`GET /v1beta/properties/{id}/keyEvents`) from the
[Admin API reference](https://developers.google.com/analytics/devguides/config/admin/v1/rest)
(checked 2026-11-29); paginated with `pageToken`. The list field names follow Google's
standard pattern and were not shown on the method pages (UNVERIFIED).

**Linked Search Console property:** no Admin API method that lists Search Console links was
found in the v1beta or v1alpha reference (checked 2026-11-29), so
`search-console-link` prints where to look (GA4 > Admin > Product links > Search Console
links) and sends nothing.

The bearer token is only ever sent to `analyticsdata.googleapis.com` and
`analyticsadmin.googleapis.com` (host allow-list; redirects are not followed).

## Manual smoke test (NOT RUN)

Not run from this repository: there is no real Google account here.

1. Enable the Analytics Data API and Analytics Admin API in your Cloud project
   (`omnirank connect google-cloud`).
2. `omnirank connect ga4 login --client-file ~/.config/omnirank/client.json` and approve.
3. `omnirank connect ga4 streams --property <ID>` — the web stream's `G-` ID matches GA4 >
   Admin > Data streams.
4. `omnirank connect ga4 tags --root <your site> --expect-id <that G- ID>` — compare with
   Tag Assistant on one page.
5. `omnirank connect ga4 report --property <ID> --start <28 days ago> --end <yesterday>
   --preset channels` — compare sessions with GA4 > Reports > Acquisition > Traffic
   acquisition (same dates; small differences from thresholding are expected).
6. `omnirank connect ga4 report ... --preset ai-referrals` — check the caveat is printed and
   the numbers are "at least".
7. `omnirank connect ga4 key-events --property <ID>` — matches Admin > Key events.
8. `omnirank connect ga4 ai-referrals --property <ID> --since 28d` — the AI totals match
   step 6 for the same 28 days ending yesterday; the Organic Search sessions match the
   `Organic Search` row of step 5 for those dates.
