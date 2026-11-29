# Bing Webmaster Tools connector (`omnirank connect bing`)

New in v0.5.0. Read [README.md](README.md) first for the safety rules (dry-run writes, `y/N`,
non-interactive refusal, the action log, redaction).

Bing's index also feeds Microsoft Copilot and other AI search experiences, so keeping the
site verified in Bing matters beyond Bing itself.

## The API key

Create it in Bing Webmaster Tools > Settings > API Access > API Key (one key per user,
valid for all your verified sites), then:

```bash
export OMNIRANK_BING_API_KEY=...        # environment only; OmniRank never stores it
```

Bing documents the key **only as the `apikey` query parameter**
(`https://ssl.bing.com/webmaster/api.svc/json/<Method>?apikey=...`,
[getting started](https://learn.microsoft.com/en-us/bingwebmaster/getting-started), checked
2026-11-29). There is no header alternative for the key (the other option, OAuth 2.0, is not
implemented here). So:

- the key is added to the query string at send time; every URL OmniRank prints or logs is
  key-free (`?apikey=…` is described, never shown);
- it can only be sent to `ssl.bing.com` over HTTPS (host allow-list, no redirects followed);
- it is registered with `redact()` the moment it is read, so it is masked in every error,
  log line and output, including a network error that echoes the full URL, and
  `apikey=...` is masked by pattern as well.

## Commands

| Command | What it does | Writes? |
|---|---|---|
| `connect bing sites [--json]` | Sites visible to the key (`GetUserSites`) | no |
| `connect bing crawl-stats --site URL [--json]` | Crawl statistics, last 6 months (`GetCrawlStats`) | no |
| `connect bing query-stats --site URL [--json]` | Top queries (`GetQueryStats`) | no |
| `connect bing page-stats --site URL [--json]` | Top pages (`GetPageStats`) | no |
| `connect bing crawl-issues --site URL [--json]` | URLs with crawl issues (`GetCrawlIssues`) | no |
| `connect bing backlinks --site URL [--max-pages 5] [--json]` | Your pages with inbound links and their counts (`GetLinkCounts`, paged) | no |
| `connect bing quota --site URL [--json]` | Remaining URL submissions today / this month (`GetUrlSubmissionQuota`) | no |
| `connect bing submit-sitemap --site URL --sitemap URL [--send] [--yes]` | `SubmitFeed` (sitemap, RSS, Atom or text) | **yes**, dry run unless `--send` |
| `connect bing submit-urls --site URL (--url U ... \| --urls-file F) [--send] [--yes]` | `SubmitUrlBatch` | **yes**, dry run unless `--send` |
| `connect bing import-gsc` | Steps to import sites from Google Search Console | no (guidance) |

`--site` is the site URL as Bing lists it (`https://example.com/`). Every URL and sitemap
must be on that site (same scheme, host and port, under its path); anything else is refused
before a request.

**URL submission is quota-aware.** With `--send`, OmniRank first reads the live quota
(`GetUrlSubmissionQuota`) and refuses (exit 2, nothing sent) if the URLs exceed today's or
this month's remaining quota, or if the quota cannot be read. One run submits at most 500
URLs ("The max number of urls that can be submitted in a batch is 500 unless it exceeds the
available quota" — the SubmitUrlBatch page); duplicates are removed. The dry run needs no
key and sends nothing, not even the quota read. Writes (`SubmitFeed`, `SubmitUrlBatch`) are
never retried: a `429` or `5xx` is reported, so a batch is never submitted (or counted
against the quota) twice. Reads are retried as usual. URLs with whitespace, control
characters or a user-info part are refused. For many changed URLs, prefer IndexNow
([indexnow.md](indexnow.md)).

Response handling: Bing wraps results in `{"d": ...}`; a missing envelope, a wrong type or
an HTML page is an error that never prints the body; Bing's `{"ErrorCode", "Message"}`
errors are shown (redacted, truncated). Dates like `/Date(1316156400000-0700)/` are shown
as `2011-09-16`.

Method and field names are from Microsoft's
[IWebmasterApi reference](https://learn.microsoft.com/en-us/dotnet/api/microsoft.bing.webmaster.api.interfaces.iwebmasterapi)
(checked 2026-11-29: GetUserSites, GetCrawlStats, GetQueryStats, GetCrawlIssues,
GetLinkCounts, GetUrlSubmissionQuota, SubmitFeed, SubmitUrlBatch method pages read).
UNVERIFIED: the `GetPageStats` page and the `GetUserSites` response fields were not read;
OmniRank reads them by shape (`Query` holding the page URL; `Url`, `IsVerified`) and skips
anything else.

**Import from Google Search Console** is a Bing Webmaster Tools UI feature (My Sites >
Import; verified sites and their sitemaps, no separate Bing verification, up to 100 sites per
import; Bing re-checks ownership through Search Console —
[Bing blog](https://blogs.bing.com/webmaster/september-2019/Import-sites-from-Search-Console-to-Bing-Webmaster-Tools),
checked 2026-11-29). No API method for it was found, so `import-gsc` prints the steps and
sends nothing.

## Manual smoke test (NOT RUN)

Not run from this repository: there is no real Bing account here.

1. Create an API key; `export OMNIRANK_BING_API_KEY=...`.
2. `omnirank doctor` — expect `connector bing ... ok` and the number of sites; the key is
   not printed.
3. `omnirank connect bing sites` and `omnirank connect bing crawl-stats --site <site>` —
   compare with the Bing Webmaster Tools dashboard.
4. `omnirank connect bing quota --site <site>`.
5. `omnirank connect bing submit-urls --site <site> --url <one changed page>` — check the
   dry run; then add `--send` and answer `y`; check `.omnirank/connect-log.jsonl` and that
   the quota dropped by one.
6. `grep -c "$OMNIRANK_BING_API_KEY" .omnirank/connect-log.jsonl` — expect `0`.
