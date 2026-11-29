# Connectors (`omnirank connect`) and `omnirank doctor`

Unreleased (newer than v0.4.0). Connectors: **Google Search Console** ([gsc.md](gsc.md)),
**Google Analytics 4** ([ga4.md](ga4.md), read-only), **Bing Webmaster Tools**
([bing.md](bing.md)), **IndexNow** ([indexnow.md](indexnow.md)) and **Yandex Webmaster**
([yandex.md](yandex.md)), a **Naver** guided checklist with an offline readiness report
([naver.md](naver.md); no Naver API is used), plus a guided Google Cloud setup
([google-cloud.md](google-cloud.md)) and `omnirank doctor`.

```bash
omnirank connect google-cloud                  # print the setup steps
omnirank connect gsc login --client-file ~/.config/omnirank/client.json
omnirank connect gsc sites
omnirank connect ga4 tags --root .             # offline, no credentials
omnirank connect bing sites                    # needs OMNIRANK_BING_API_KEY
omnirank connect indexnow key                  # prints a new key
omnirank connect yandex hosts                  # needs OMNIRANK_YANDEX_TOKEN
omnirank connect naver checklist --site https://example.com   # no network, no credential
omnirank doctor
```

## The safety rules every connector follows

**Read-only by default.** A command that reads (sites, sitemaps list/get, query, inspect,
report, verify-token) never changes anything at Google. `verify-token` asks Google for a
verification token; that request changes nothing either.

**Writes are dry runs unless you pass `--send`.** In this release the writes are
`connect gsc sitemaps submit|delete`, `connect bing submit-sitemap|submit-urls`,
`connect indexnow submit`, `connect indexnow key-file` (a local file inside the project) and
`connect yandex add-host|verify|add-sitemap`. GA4 and `connect naver` have no write. Every write:

1. prints exactly what will be sent first: a one-line summary, the HTTP method and URL, the
   body (or "no request body") and the OAuth scope it needs. It prints this in every mode,
   including `--yes`. A value that looks like a secret (for example a URL with
   `?token=...`) is masked in the display, and a note line says how many values were masked
   and that they are sent unmasked; values public by design (the IndexNow key) are shown;
2. without `--send`: stops there ("Dry run: nothing was sent"), exit 0;
3. with `--send`: asks `Send this? [y/N]`. Only `y` or `yes` sends; Enter, `n` or anything
   else does not (exit 1). `--yes` confirms in advance for scripts;
4. with `--send` but no `--yes` on a non-interactive stdin (CI, a pipe): **refuses with
   exit 2**. It never assumes yes;
5. is appended to `<root>/.omnirank/connect-log.jsonl`: `approved` is written before the
   request leaves (if the log cannot be written, nothing is sent), then `sent` or `failed`;
   `declined` and `refused` are logged too. Dry runs are not logged. If the request
   succeeded but the `sent` line cannot be appended, stderr says **THE WRITE WAS SENT** and
   the exit code is 1 (not 2: the write did happen). The log holds the
   method, URL, summary, body and outcome, redacted; never a token. A `.omnirank` that is a
   symlink, or a log file that is a symlink, is refused.

**Secrets.** Credentials come only from environment variables, a credential file outside
the project, the OS keychain (opt-in) or the token cache written by `connect gsc login` /
`connect ga4 login`. The Bing key comes only from `OMNIRANK_BING_API_KEY`, the Yandex OAuth token only from
`OMNIRANK_YANDEX_TOKEN` (sent in the `Authorization` header to `api.webmaster.yandex.net`). The IndexNow key
is public by design (it is served from your site) and is not treated as a secret.
Every message, log line, report and exception goes through one `redact()` function, which
removes Google access tokens (`ya29.`), refresh tokens (`1//`), API keys (`AIza`), OAuth
client secrets (`GOCSPX-`), JWT-shaped tokens, PEM private keys (including old-style
encrypted keys with `Proc-Type:` headers), `Bearer ...` values, whole `Authorization:`,
`Proxy-Authorization:` and `Cookie:` header values whatever the scheme,
`client_secret=`/`refresh_token=`/`key=`-style values in plain, URL-encoded
(`access_token%3D...`), JSON, escaped-JSON and Python-repr form, and the exact value of every
credential OmniRank loaded. Data output (search queries, URLs) is scrubbed of those exact
credential values only, so a real query is never altered by pattern matching.

**Where credentials may live.** Credential files and the token cache must be OUTSIDE the
project: a `GOOGLE_APPLICATION_CREDENTIALS` file, an OAuth client file or a token cache that
resolves (symlinks followed) inside `--root` is refused. `GOOGLE_APPLICATION_CREDENTIALS` and
`OMNIRANK_GOOGLE_OAUTH_CLIENT` must hold an absolute path (`/...`, `~/...` or `C:\...`); a
value that is not one (JSON pasted into the variable, a token, a relative path) is refused
and shown only as `<set, not a path>`. The token cache is additionally
refused inside any git work tree. It is written with mode 0600 in a 0700 directory, and a
cache readable by group or others is refused when loaded (`chmod 600` it, or log in again).

**Rate limits.** Requests that fail with 429, 500, 502, 503, 504 or a network error are
retried with exponential backoff and full jitter (base 1 s, cap 60 s, 5 retries).
`Retry-After` (seconds or a date) is obeyed exactly; a `Retry-After` above 300 s stops the
command instead of waiting. One request, retries included, has a 120 s time budget: a wait
that would go past it stops the command instead of sleeping, and a response body still
streaming past it is cut (checked when the headers arrive and on every chunk). URL Inspection requests are
never retried (a retry would spend Google's daily quota unseen); the batch stops at the
first 429. Redirects are never followed, and each connector has a host allow-list (HTTPS,
default port, no user info), checked before the credential is even read: the Google token
only goes to `www.googleapis.com`/`searchconsole.googleapis.com` (Search Console) or
`analyticsdata.googleapis.com`/`analyticsadmin.googleapis.com` (GA4), the Bing key only to
`ssl.bing.com`, IndexNow requests only to `api.indexnow.org` and the Yandex token only to
`api.webmaster.yandex.net`. Other 4xx errors are not retried. Writes to Bing, IndexNow and Yandex are never retried at all. A response that is not a JSON
object (an HTML error page, for example) is an error that names the content type and size
but never prints the body; a body larger than 20 MB is not read.

## Where a Google access token comes from

First match wins:

| Source | How |
|---|---|
| `OMNIRANK_GOOGLE_ACCESS_TOKEN` | A short-lived access token you minted yourself. Used as is. |
| `GOOGLE_APPLICATION_CREDENTIALS` | A JSON file outside the project. `authorized_user` (from `gcloud auth application-default login`) is refreshed at Google's token endpoint. `service_account` needs RS256 signing, which needs the optional `cryptography` package; OmniRank does not depend on it, and without it the error says "service-account auth needs the optional `cryptography` package". |
| OS keychain | Only with `OMNIRANK_USE_KEYCHAIN=1`. Reads a refresh token stored under service `omnirank`, account `google-refresh-token` (macOS `security` or Linux `secret-tool`), with the Desktop OAuth client file in `OMNIRANK_GOOGLE_OAUTH_CLIENT`. OmniRank never writes to the keychain. |
| Token cache | Written by `omnirank connect gsc login`: `$OMNIRANK_CONFIG_DIR/google-oauth.json`, else `$XDG_CONFIG_HOME/omnirank/`, else `~/.config/omnirank/`. Holds the refresh token, the path of the OAuth client file and the granted scopes. |

To store a refresh token in the macOS keychain yourself without putting it on a command
line, let `security` prompt for it: `security add-generic-password -s omnirank -a
google-refresh-token -w` (with no value after `-w`; this behaviour is from `security`'s
manual page and was not run from here).

`omnirank connect gsc logout` deletes the token cache. To revoke access at Google as well,
use https://myaccount.google.com/permissions.

### The OAuth device flow is refused for Search Console

Google's device flow accepts only a short list of scopes (OpenID, two Drive scopes, two
YouTube scopes), and Search Console's are not among them
([limited-input-device](https://developers.google.com/identity/protocols/oauth2/limited-input-device),
checked 2026-11-29). `connect gsc login --device` therefore refuses before sending anything.
`connect gsc login` uses the Desktop-app flow instead: it prints a consent URL, listens once
on `127.0.0.1` for the redirect, checks the `state` value, and exchanges the code with PKCE
(S256). The authorization code and tokens are never printed. `--open-browser` opens the URL
for you.

## `omnirank doctor`

```bash
omnirank doctor [--root .] [--config PATH] [--offline] [--json] [--fix-gitignore [--yes]]
```

Checks, each with a status of `ok`, `present`/`absent`, `not checked` (with the reason),
`warning` or `problem`:

- Python version (3.11+) and the installed versions of httpx, beautifulsoup4, lxml and
  jsonschema; whether the optional `cryptography` package is present;
- the config file (`--config`, or `omnirank.config.json` in `--root` if it exists) against
  the JSON Schema;
- whether `.omnirank/` is in `.gitignore`: a `problem` in a git repository whose `.gitignore`
  lacks it; only a `warning` when the project is not a git repository or has no
  `.gitignore`. `connect` never edits `.gitignore`. `doctor --fix-gitignore` appends the one
  line `.omnirank/` (after a newline if the file does not end with one; CRLF files get CRLF;
  the file is created if missing), but only through the same flow as other writes: it prints
  exactly what will be appended, asks `y/N` (`--yes` confirms in advance), refuses on a
  non-interactive stdin without `--yes`, refuses a symlinked `.gitignore`, and logs to
  `.omnirank/connect-log.jsonl` (connector `doctor`);
- each credential source: present or absent, the file path where there is one, and problems
  (missing file, inside the project, readable by others, an insecure or corrupt token
  cache). Values are never printed;
- the Search Console connector: only when a credential exists and `--offline` is not given,
  `doctor` calls `sites.list` (the cheapest read) and reports `ok` with the number of
  properties visible, or a `problem` (for example "the Search Console API is not enabled in
  the credential's Google Cloud project"). Without credentials it reports
  `not checked: no credentials` and makes no request;
- `OMNIRANK_BING_API_KEY`, `OMNIRANK_INDEXNOW_KEY` and `OMNIRANK_YANDEX_TOKEN`: present or
  absent, never the value (no Yandex call is made; Naver has no credential);
- `GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` and `PERPLEXITY_API_KEY` (used by
  `omnirank track ai`, see [../track.md](../track.md)): present or absent, never the value.
  No call is made, because every call to those APIs costs money;
- GA4: `not checked` (every GA4 read needs a property ID), or a note when the saved login
  lacks `analytics.readonly`;
- Bing: with the key and without `--offline`, calls `GetUserSites` (the cheapest read) and
  reports `ok` with the number of sites, or a `problem` (for example `InvalidApiKey`);
- IndexNow: no credential is needed; says whether a key is set.

Exit 0 when there is no `problem` (warnings do not fail), 1 when there is at least one or a
`--fix-gitignore` was declined, 2 if `doctor` itself failed or the fix was refused.

## Exit codes for `connect`

| Code | Meaning |
|---|---|
| 0 | Done (a dry run is also 0) |
| 1 | Work left undone: a write you declined, an inspection batch that stopped at `--max` or the local daily quota, per-URL errors, a truncated GA4 report or Bing backlink list, `ga4 tags` warnings/errors, `naver check` warnings/errors, a truncated Yandex sitemap list; also a write that WAS sent but could not be logged |
| 2 | Usage error, refusal (non-interactive write without `--yes`, Indexing API for a normal page, credentials inside the project, over the Bing quota, a Yandex sitemap off its host, IndexNow over the cap without `--all-confirmed`, an off-host URL, an unsafe key-file path), authentication or API failure |
| 130 | Interrupted |

## What was verified, and what was not

The Google, Bing, IndexNow and Yandex endpoints, scopes, quotas and setup names are in
`scripts/py/omnirank/connect/constants.py`, each with the official page it was read from on
2026-11-29 (unconfirmed values are marked UNVERIFIED there). Every client is tested against mocked responses (`respx`), including hostile
ones: missing keys, wrong types, HTML error pages, 429/5xx, timeouts and oversized bodies.
**No command was run against a real Google, Bing or Yandex account, or sent to IndexNow, from this repository**; each connector
page has a manual smoke-test procedure marked "not run".
