# AI crawler log analysis (`omnirank logs`)

Unreleased. Reads your own web-server access logs and reports which AI crawlers fetched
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
| `--max-lines N` / `--max-bytes N` / `--max-seconds S` | 20,000,000 / 2 GiB / 600 | Per-file budgets |
| `--json` | off | Emit the report as JSON |

Exit codes: **0** report produced; **1** report produced but a file hit a budget and was
not read to the end (the file is marked TRUNCATED with the reason); **2** usage error
(missing or out-of-root file, undetectable format, bad ranges file, bad number).

## Formats

| Format | What it reads |
|---|---|
| `combined` | nginx / Apache "combined": `ip ident user [time] "request" status size "referer" "user-agent"`. Extra trailing fields (for example nginx's request time) are allowed |
| `common` | The Common Log Format: the same without referer and user-agent. **It has no user-agent field, so no crawler can be identified from it**; its requests count as other hits and the report says so |
| `cloudflare` | Cloudflare Logpush HTTP-request logs, one JSON object per line: `ClientRequestURI`, `ClientRequestMethod`, `ClientRequestUserAgent`, `EdgeResponseStatus`, `EdgeStartTimestamp` (RFC 3339 text, or a Unix number in s/ms/µs/ns), `ClientIP` |
| `vercel` | Vercel log drain / export, one JSON object per line. Request lines carry a `proxy` object (`path`, `method`, `userAgent` as text or a list, `statusCode`, `clientIp`, `timestamp` in ms). Lines without one (build or function output) are counted as non-request lines, not as errors |
| `json` | One JSON object per line in either JSON shape above, decided per line |

The JSON field names were written from the vendors' documentation as remembered offline and
are **UNVERIFIED** against a live export: check one line of your export against the field
names above before relying on the counts (`head -1 file | python -m json.tool`). A JSON
*array* export is not read (it cannot be streamed); convert it to one object per line first,
for example with `jq -c '.[]' export.json > export.ndjson`.

**Auto-detection is conservative.** The first 50 non-blank lines are tried: JSON-looking
samples only as Cloudflare or Vercel, text samples only as combined or common. The format
must fit at least half of those lines and produce at least one request; otherwise the file
is refused (exit 2) and you pass `--format`. Once chosen, the format applies to the whole
file, and lines that do not parse are counted as malformed.

**Malformed lines** are counted per reason and never guessed: `unparsed` (does not match the
format, impossible date, request line not `METHOD target [HTTP/x]`, status not 3 digits),
`binary` (a NUL byte or invalid UTF-8), `too_long` (over 64 KiB: the rest of the line is
skipped without loading it), `bad_json` (invalid JSON, or brackets nested deeper than 64).
Dates outside 2000–2100 are refused. Time stamps are converted to the UTC day.

## Budgets and compressed files

Files are streamed line by line and never loaded whole. Gzip is detected by its magic bytes
(the `.gz` name does not matter) and inflated with Python's standard `gzip`. A compressed
file may inflate to at most 200 times its size on disk (at least 1 MiB), so a decompression
bomb is stopped early; a corrupt or cut-short gzip stream stops that file. Every file also
has the line, byte and time budgets above. When a budget is hit, what was read so far is
still reported, the file is marked TRUNCATED with the reason, and the exit code is 1.

## What is reported, per crawler

| Field | Meaning |
|---|---|
| `hits` / `claimed_by_user_agent` | Requests whose user-agent claims to be that crawler |
| `ip_verification` | `verified` / `mismatch` / `unverifiable` / `not_checked` counts (below) |
| `unique_urls` | Distinct shown paths (query dropped unless `--keep-query`) |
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
as a whole word (`NotGPTBot` and `X-GPTBot` do not match); only the first 2,048 characters
of a user-agent are searched. All access to the table goes through one adapter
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
ranges, must be inside `--root`, and must name known crawler tokens.

## Privacy

- **IP addresses are never printed** (text or JSON); they are only compared with your ranges.
- Query strings are dropped by default (whether there was one still counts as a parameter
  URL). With `--keep-query`, values of credential-like parameters (`token`, `key`, `secret`,
  `password`, `session`, `sig`, `code`, `email`, ...) become `[redacted]`.
- E-mail addresses in paths or values (also `%40`-encoded) become `[email]`; path segments
  that look like secrets (32+ hex characters, or 32+ URL-safe characters mixing upper case,
  lower case and digits — a heuristic) become `[token]`; an absolute URL is cut to its path.
- Control and bidirectional-override characters in a path become `?`, so a hostile log
  line cannot drive your terminal; shown paths are capped at 300 characters.

User-agent strings and referers are not printed.

## Manual check (NOT RUN)

Not run from this repository against real logs (no production logs here; the tests use
hand-written samples of every format, including malformed, binary, oversized and gzip lines).

1. `omnirank logs <a day of your access log> --json > logs.json`.
2. Compare one crawler's hits with `grep -ci 'gptbot' <the log>` (the grep may also count
   lookalikes such as `NotGPTBot`, which OmniRank does not).
3. For a Cloudflare or Vercel export, check one line's field names against the table above.
