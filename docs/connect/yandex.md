# Yandex Webmaster connector (`omnirank connect yandex`)

New in v0.5.0. Read [README.md](README.md) first for the safety rules (dry-run writes, `y/N`,
non-interactive refusal, the action log, redaction). Yandex matters for sites with
Russian-speaking or CIS audiences; for other audiences it is optional.

## The token

Create an OAuth token for the Yandex Webmaster API (register an app in Yandex OAuth, then
follow [Yandex's guide](https://yandex.com/dev/webmaster/doc/en/tasks/how-to-get-oauth)).

```bash
export OMNIRANK_YANDEX_TOKEN=...        # environment only; OmniRank never stores it
```

- It is sent as the `Authorization` header, never in a URL, and only to
  `api.webmaster.yandex.net` over HTTPS (host allow-list, redirects not followed).
- It is registered with `redact()` when read, so it is masked in every message, log line and
  error, including an API error that echoes it.
- **UNVERIFIED:** the Webmaster pages say only that the token goes "in the Authorization HTTP
  header". The scheme word `OAuth` (`Authorization: OAuth <token>`) is taken from Yandex's own
  [Turbo API page](https://tech.yandex.com/dev/turbo/doc/api/oauth.html) (found by search,
  2026-11-29), not from a Webmaster page. The permissions to request (`webmaster:hostinfo`,
  `webmaster:verify`) appear only in a search summary of the Russian guide. If Yandex answers
  401, check both first.

## Commands

| Command | What it does | Writes? |
|---|---|---|
| `connect yandex user [--json]` | The user id of the token's owner (`GET /v4/user`) | no |
| `connect yandex hosts [--json]` | Sites in the account (`GET /v4/user/{id}/hosts`) | no |
| `connect yandex summary --host-id ID [--json]` | SQI, searchable/excluded pages, problem counts | no |
| `connect yandex sitemaps --host-id ID [--json]` | Sitemaps added in Yandex Webmaster | no |
| `connect yandex verification --host-id ID [--json]` | Verification state Yandex reports, plus exact placement instructions | no |
| `connect yandex add-host --host-url URL [--send] [--yes]` | `POST .../hosts` | **yes**, dry run unless `--send` |
| `connect yandex verify --host-id ID --method META_TAG\|HTML_FILE\|DNS [--send] [--yes]` | `POST .../verification?verification_type=...` asks Yandex to check | **yes** |
| `connect yandex add-sitemap --host-id ID --sitemap URL [--send] [--yes]` | `POST .../user-added-sitemaps` | **yes** |

`--user-id` skips the `GET /v4/user` lookup. Host ids look like `https:example.com:443`
(`scheme:host:port`, ASCII/punycode); take them from `connect yandex hosts`. A write dry run
needs no token and shows `<user-id>` in the URL; with `--send` the user id is looked up
**before** the request is printed, so what is printed is exactly what is sent. Every argument
is validated before any request (a sitemap must be on the same scheme, host and port as the
host id). Writes are never retried (a `5xx` is reported, not re-sent); reads are retried with
backoff and `Retry-After`.

`hosts` skips entries Yandex returns with no valid host id, a non-boolean `verified` or an unexpected shape, and says how many it skipped (`dropped` in `--json`), so an incomplete list is visible.

Yandex only documents what is listed above. There is no documented API call to delete a site
or sitemap, change settings or pull search queries in the pages OmniRank read, so none is
built. Query analytics were not read and are not implemented.

### Verification (the helper never claims success)

`connect yandex verification --host-id ID` reads `GET .../verification`, prints
`Yandex reports verification state <STATE>` (the value Yandex returned, never an OmniRank
conclusion) and the exact placement:

- meta tag: `<meta name="yandex-verification" content="CODE" />` inside `<head>` of the home
  page;
- HTML file: `yandex_CODE.html` in the site root, served with HTTP 200, containing only
  `<html><head><meta http-equiv="Content-Type" content="text/html; charset=UTF-8"></head><body>Verification: CODE</body></html>`
  (formatted over several lines in the output). Yandex's English API page prints the file name
  pattern garbled (`yandex_<confirmation code.>html`), so compare with what Yandex Webmaster
  shows for your site;
- DNS: a TXT record with the value `yandex-verification: CODE`.

The code comes from Yandex's response and is printed only if it is 8-64 letters and digits,
so it cannot inject markup. Then `connect yandex verify --method ...` (WRITE) asks Yandex to
check, and `connect yandex verification` again shows what Yandex decided. A site and its
`www`/non-`www` or subdomain variants are separate sites for Yandex.

## What was verified (checked 2026-11-29)

Official reference pages read: [user](https://yandex.com/dev/webmaster/doc/en/reference/user),
[hosts](https://yandex.com/dev/webmaster/doc/en/reference/hosts),
[add site](https://yandex.com/dev/webmaster/doc/en/reference/hosts-add-site)
(`{"host_url"}` -> 201 `{"host_id"}`; limit 1703 sites),
[verification GET](https://yandex.com/dev/webmaster/doc/en/reference/host-verification-get)
(fields and states), [verification walk-through](https://yandex.com/dev/webmaster/doc/en/concepts/verification)
(`verification_type` `DNS`, `HTML_FILE`, `META_TAG`),
[summary](https://yandex.com/dev/webmaster/doc/en/reference/host-id-summary),
[sitemaps list](https://yandex.com/dev/webmaster/doc/en/reference/host-user-added-sitemaps-get)
(`limit` 1-100, `offset` = the sitemap id to start after) and
[add sitemap](https://yandex.com/dev/webmaster/doc/en/reference/host-user-added-sitemaps-post)
(`{"url"}` -> 201 `{"sitemap_id"}`). The constants and their sources are in
`scripts/py/omnirank/connect/constants.py`.

UNVERIFIED: the auth scheme word and OAuth permission names (above); rate limits (none found
on the pages read; OmniRank honours `429`/`Retry-After`); a single-host "host info" endpoint
(not documented on the pages read; use `hosts` plus `summary`); the host-list response is not
documented as paged, so OmniRank reads one page.

## Manual smoke test (NOT RUN)

Not run from this repository: there is no real Yandex account or token here.

1. Create an OAuth token; `export OMNIRANK_YANDEX_TOKEN=...`.
2. `omnirank doctor --offline` — expect `credential env:OMNIRANK_YANDEX_TOKEN  present`
   (the value is not printed).
3. `omnirank connect yandex user` and `omnirank connect yandex hosts` — compare with the
   Yandex Webmaster site list. If either answers 401, check the token's permissions and the
   `OAuth` scheme (see UNVERIFIED above).
4. `omnirank connect yandex add-host --host-url https://example.com` — read the dry run;
   then add `--send` and answer `y`; check `.omnirank/connect-log.jsonl` has `approved` then
   `sent`, and the site appears in Yandex Webmaster.
5. `omnirank connect yandex verification --host-id https:example.com:443` — place the code,
   then `omnirank connect yandex verify --host-id https:example.com:443 --method META_TAG
   --send`; wait; re-run `verification` and compare the reported state with the dashboard.
6. `omnirank connect yandex add-sitemap --host-id ... --sitemap https://example.com/sitemap.xml
   --send`, then `sitemaps` and `summary`.
7. `grep -c "$OMNIRANK_YANDEX_TOKEN" .omnirank/connect-log.jsonl` — expect `0`.
