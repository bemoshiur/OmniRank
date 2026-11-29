# AI crawler log analysis (`omnirank logs`)

New in v0.5.0. Reads your own web-server access logs and reports which AI crawlers fetched
what. It is **read-only and offline**: it never writes anything and never sends anything.

```bash
omnirank logs access.log                                   # detect the format, text report
omnirank logs access.log access.log.1.gz --json            # several files, gzip, JSON
omnirank logs cf-logpush.ndjson --format cloudflare
omnirank logs /var/log/nginx/access.log --root /var/log/nginx
omnirank logs access.log --ip-ranges GPTBot=gptbot.json    # check user-agent claims
```

## Options

| Flag | Default | Meaning |
|---|---|---|
| `FILE...` | — | Log files. Each must be a regular file inside `--root`; a symlink, a `..` escape or an absolute path outside the root is refused |
| `--root DIR` | `.` | The directory every input file (and `--ip-ranges` file) must be inside |
| `--format` | `auto` | `auto`, `combined`, `common`, `cloudflare`, `vercel`, `json` |
| `--bots` | `ai` | Which crawlers to report. Only `ai` exists for now |
| `--ip-ranges [TOKEN=]FILE` | — | Operator-published IP ranges to check user-agent claims against (repeatable; see below) |
| `--keep-query` | off | Keep query strings in the shown paths (credential-like values are still redacted) |
| `--top N` | `10` | Most-crawled paths per crawler |
| `--max-lines N` / `--max-bytes N` / `--max-seconds S` | 20,000,000 / 2 GiB / 600 | Per-file budgets (see "Budgets" for what 600 s covers) |
| `--json` | off | Emit the report as JSON |

Exit codes: **0** report produced; **1** report produced but a file hit a budget and was
not read to the end (the file is marked TRUNCATED with the reason); **2** usage error
(missing or out-of-root file, undetectable format, bad ranges file, bad number).

## Formats

| Format | What it reads |
|---|---|
| `combined` | nginx / Apache "combined": `ip ident user [time] "request" status size "referer" "user-agent"`. Extra trailing fields (for example nginx's request time) are allowed |
| `common` | The Common Log Format: the same without referer and user-agent. **It has no user-agent field, so no crawler can be identified from it**; its requests count as other hits and the report says so |
| `cloudflare` | Cloudflare Logpush HTTP-request logs, one JSON object per line: `ClientRequestURI`, `ClientRequestMethod`, `ClientRequestUserAgent`, `EdgeResponseStatus`, `EdgeStartTimestamp` (RFC 3339 text, or a Unix number in s/ms/µs/ns: Cloudflare documents it as "int or string" depending on the job's timestamp setting), `ClientIP` |
| `vercel` | Vercel log drain / export, one JSON object per line. Request lines carry a `proxy` object (`path` with the query string, `method`, `userAgent` as a list, `statusCode`, `clientIp`, `timestamp` in ms). Counted as **non-request lines** (not errors): lines without `proxy` (build output), lines whose `proxy` has no `statusCode` (streaming function runtime logs, edge logs) and `statusCode` `-1` (background ISR revalidation). Function output repeats the request's `proxy` object on every `console.log` line, so **each request is counted once**, keyed by `proxy.vercelId`, else `requestId`; repeats are reported as `duplicates`. The set of seen keys holds at most 200,000 per file; beyond that, repeats may be counted again and the report says so. Lines with neither key are counted each time. De-duplication is per file |
| `json` | One JSON object per line in either JSON shape above, decided per line |

Field names were checked on 2026-11-29 against
[Cloudflare's HTTP requests dataset](https://developers.cloudflare.com/logs/logpush/logpush-job/datasets/zone/http_requests/)
and [Vercel's log drains reference](https://vercel.com/docs/drains/reference/logs); the
report names both pages and the date whenever a JSON format is read. No live export was
read from this repository, so check one line of yours if the counts look wrong
(`head -1 file | python -m json.tool`). A JSON *array* export (Vercel's "JSON" drain format)
is not read, because it cannot be streamed; convert it to one object per line first, for
example with `jq -c '.[]' export.json > export.ndjson`, or choose the NDJSON drain format.

**Auto-detection is conservative and bounded.** The first 50 non-blank text lines are
tried: JSON-looking samples only as Cloudflare or Vercel, text samples only as combined or
common. Detection looks at no more than 2,000 lines or 4 MiB; blank, binary and over-long
lines met on the way are counted (not kept in memory) and do not take part. The format must
fit at least half of the text lines it saw and produce at least one request; otherwise the
file is refused (exit 2) with how much was examined, and you pass `--format`. Once chosen,
the format applies to the whole file (reading continues after the sample), and lines that do
not parse are counted as malformed.

**Malformed lines** are counted per reason and never guessed: `unparsed` (does not match the
format, impossible date, request line not `METHOD target [HTTP/x]`, status not 3 digits),
`binary` (a NUL byte or invalid UTF-8), `too_long` (over 64 KiB: the rest of the line is
skipped without loading it), `bad_json` (invalid JSON, or brackets nested deeper than 64).
Dates outside 2000–2100 are refused. Time stamps are converted to the UTC day. Two common
cases that land in `unparsed`: nginx `400`/`408` lines whose request is `"-"` (the client
sent no request line), and a quoted field (request, referer or user-agent) longer than 8,192
characters.

## Budgets and compressed files

Files are streamed line by line and never loaded whole. Gzip is detected by its magic bytes
(the `.gz` name does not matter) and inflated with Python's standard `gzip`. A compressed
file may inflate to at most 200 times its size on disk (at least 1 MiB), so a decompression
bomb is stopped early; a corrupt or cut-short gzip stream stops that file. Every file also
has the line, byte and time budgets above. When a budget is hit, what was read so far is
still reported, the file is marked TRUNCATED with the reason, and the exit code is 1. The
time budget is also checked while an over-long line is being skipped.

**Throughput and the 600-second default.** Parsing is pure Python. Measured on one machine
(2026-11-29) for plain combined-format text: about 13 MB/s (about 80,000 lines/s); the
review measured about 1.3 MB/s on a slower setup, and gzip adds decompression time. At
1.3 MB/s, the 600 s default reads about 780 MB of one file before stopping with TRUNCATED;
at 13 MB/s, about 7.8 GB. For bigger files raise `--max-seconds` (and `--max-bytes`), or
split the log.

**Memory is bounded.** Per crawler, at most 100,000 distinct paths are tracked. After that,
hits on already-tracked paths still count, hits on new paths are counted in
`untracked_path_hits`, `unique_urls` becomes a lower bound (`unique_urls_capped: true`; the
text says ">= N unique URL(s) (capped)"), and `top_paths` ranks the tracked paths only.

## What is reported, per crawler

| Field | Meaning |
|---|---|
| `hits` / `claimed_by_user_agent` | Requests whose user-agent claims to be that crawler |
| `ip_verification` | `verified` / `mismatch` / `unverifiable` / `not_checked` counts (below) |
| `unique_urls`, `unique_urls_capped`, `untracked_path_hits` | Distinct shown paths (query dropped unless `--keep-query`); a lower bound once the 100,000-path cap is reached |
| `status_codes`, `status_classes` | Status-code distribution |
| `per_day`, `active_days`, `avg_hits_per_active_day`, `first_day`, `last_day` | Crawl frequency, per UTC day |
| `top_paths` | Most-crawled paths (`--top`) |
| `wasted` | Hits that got a redirect (301, 302, 303, 307, 308), a 4xx, a 5xx, or asked for a URL with a query string ("parameter URL"); `total` counts a hit once even when several apply; `share` = total / hits. `304 Not Modified` is not counted as waste |

Plus totals (lines, requests, AI hits, other requests, malformed, non-request lines) and hits
by purpose: `training`, `search`, `user-fetch` (a person asked an assistant to open the page).

## Which crawlers, and how sure

The crawler names come from the small token table in `omnirank/packs/crawlers.py` (GPTBot,
OAI-SearchBot, ChatGPT-User, ClaudeBot, Claude-SearchBot, Claude-User, PerplexityBot,
Perplexity-User, CCBot). **That table is UNVERIFIED**: it has not been checked against the
vendors' live documentation; each entry links its source and the report repeats this.
Google-Extended and Applebot-Extended are robots.txt control tokens, not user-agents, so
they never appear in a log and are not matched. A token matches case-insensitively and only
as a **product token**: at the start of the user-agent or after a space, `(`, `;` or `,`,
and followed by `/`, `;`, `)`, `,`, a space or the end. So `NotGPTBot`, `x_GPTBot`,
`GPTBot-Image`, `Claude-UserX`, `foo=GPTBot` and a name inside a URL or e-mail address
(`(see https://x/notes/gptbot)`, `+claudebot@anthropic.com`) do not match. Only the first
2,048 characters of a user-agent are searched. All access to the table goes through one adapter
(`omnirank.logs.bots.taxonomy()`), so it can switch to the dated crawler taxonomy when that
ships.

**User-agent spoofing.** Anyone can send `GPTBot` in a request. Every count is therefore
labelled "claimed by user-agent". To check a claim, save the IP ranges the operator
publishes (OmniRank downloads nothing) and pass them:

- `--ip-ranges TOKEN=FILE` — ranges for one crawler: a JSON list of CIDR strings, a JSON
  object with a `prefixes` list of `{"ipv4Prefix": ...}` / `{"ipv6Prefix": ...}` entries, or
  text with one CIDR per line (`#` comments allowed);
- `--ip-ranges FILE` — several crawlers: a JSON object `{"GPTBot": ["CIDR", ...]}` or text
  lines `TOKEN CIDR`.

Each hit is then `verified` (its IP is inside the ranges given for that crawler), `mismatch`
(ranges were given and the IP is outside them: likely spoofed), `unverifiable` (ranges were
given but the log line has no usable IP) or `not_checked` (no ranges for that crawler).
**Reverse-DNS verification is not built.** Ranges files are capped at 1 MiB and 100,000
ranges, must be inside `--root`, must name known crawler tokens, and must each contain at
least one range. A range that matches every address (`0.0.0.0/0`, `::/0`,
`::ffff:0.0.0.0/96`) is refused. IPv4-mapped IPv6 addresses and ranges (`::ffff:a.b.c.d`)
are compared as IPv4, so a dual-stack server logging `::ffff:203.0.113.5` is not falsely a
`mismatch`. Ranges are merged and binary-searched, so tens of thousands of ranges cost
microseconds per hit.

## Privacy

- **IP addresses are never printed** (text or JSON); they are only compared with your ranges.
- Query strings are dropped by default (whether there was one still counts as a parameter
  URL). With `--keep-query`, values of credential-like parameters become `[redacted]`. Names
  are compared ignoring case, `-`, `_` and `.`: `token`, `key`, `secret`, `password`,
  `session`, `sig`, `code`, `email`, `auth`, and anything ending in `token`, `secret`,
  `password`, `apikey`, `signature`, `sessionid` (so `api-key`, `x-api-key`, `apiKey`,
  `access-token`, `authToken`, `X-Amz-Signature` are all caught).
- Path parameters with such names (`/cart;jsessionid=...`) are redacted too, with or without
  `--keep-query`.
- E-mail addresses in paths or values (also `%40`-encoded) become `[email]`; path segments
  that look like secrets (32+ hex characters, or 32+ URL-safe characters mixing upper case,
  lower case and digits — a heuristic) become `[token]`; an absolute URL, or a
  protocol-relative one (`//host/path`), is cut to its path, so the host is not shown.
- Control characters, line separators (U+0085, U+2028, U+2029), zero-width and
  bidirectional characters in a path become `?`, so a hostile log line cannot drive your
  terminal; shown paths are capped at 300 characters.

User-agent strings and referers are not printed.

## Manual check (NOT RUN)

Not run from this repository against real logs (no production logs here; the tests use
hand-written samples of every format, including malformed, binary, oversized and gzip lines).

1. `omnirank logs <a day of your access log> --json > logs.json`.
2. Compare one crawler's hits with `grep -ci 'gptbot' <the log>` (the grep may also count
   lookalikes such as `NotGPTBot`, which OmniRank does not).
3. For a Cloudflare or Vercel export, check one line's field names against the table above.
