# Public web scanner and README badge (`omnirank scanner`)

> **Status: NOT DEPLOYED.** The service is built and tested in-process only (mock target
> sites, injected DNS, injected clocks). No public instance exists, nothing was deployed
> to a worker or serverless platform, and no real site has been scanned by it. The
> deployment notes below are **untested**.

The scanner runs the same audit engine as `omnirank sweep` for a pasted URL, without an
install, and returns a Readiness report plus a shareable result id and a README badge. It
is a **public read-only scan**: public sites only, robots.txt respected, small budgets.

## Commands

```bash
omnirank scanner serve [--host 127.0.0.1] [--port 8787] [--max-concurrent 2] [--max-pages 5]
omnirank scanner serve --host 0.0.0.0 --public     # non-loopback needs --public
omnirank scanner badge-url --service https://scanner.example.org --url https://example.com \
    [--format markdown|html|url]
```

`badge-url` prints, for example:

```markdown
[![OmniRank readiness](https://scanner.example.org/badge.svg?url=https%3A%2F%2Fexample.com)](https://scanner.example.org/?url=https%3A%2F%2Fexample.com)
```

`scanner.example.org` is a placeholder: there is no hosted scanner.

## HTTP API

Only `GET` and `HEAD`; only these paths (anything else is 404, other methods 405):

| Path | What |
|---|---|
| `/` | Minimal HTML form (`?url=` pre-fills it, `?id=` shows a stored result). No scripts; strict CSP; every value HTML-escaped and stripped of control/bidi characters. |
| `/scan?url=` | Scan (or reuse a recent scan of the same site) and return JSON. |
| `/r/<id>` | A stored result by id (32 hex characters = first 128 bits of the SHA-256 of the result). |
| `/badge.svg?url=` or `?id=` | Shields-style SVG: `OmniRank readiness | <band> <score>/100`, or `incomplete scan`, `not scanned`, `try later`, `unknown result`. Caching: any stored result (complete or `incomplete scan`) is `public, max-age=3600` with an `ETag` (the result id); `not scanned` (robots/target refusal) is `public, max-age=300`; `try later` (rate-limited or busy), `unknown result` and a bad query are `no-store`. |

The pure function `omnirank.scanner.service.handle_request(method, path, query, headers,
body, *, client_ip=None) -> (status, headers, body)` is the whole surface; the stdlib
server only adapts sockets to it, so a worker/serverless wrapper only needs to call it.

Result JSON is the sweep report (`site`, `score`, `stats`, `findings`, `notEvaluated`) plus
a `scanner` object: `publicReadOnlyScan`, `userAgent`, `complete`, `readiness`
(`score`, `band`, the band floors and the statement that they are display thresholds),
`limits`, `budget` (requests, bytes, exhausted), `notFetched` (URLs the scanner refused to
request: `other-host`, `port`, `robots`, `budget`), `truncated`, `notice`, `id`.

### Readiness band

`high` >= 90, `medium` >= 70, `low` below, applied to the report's existing
`score.overall`. These are **OmniRank display thresholds**, not measured outcomes; the
score is OmniRank's checks, not a ranking, traffic or AI-citation prediction. A scan that
hit a budget, or parsed no page, is `incomplete` and the badge shows no number.

## Safety model (it is a public service)

* **Target validation** (`omnirank.netguard`, shared with `omnirank mcp`): http/https only,
  no userinfo, no whitespace/control/backslash, IDNA host (internationalised names such as
  `münchen.de` or Bengali-script domains are scanned under their punycode form, and every
  request is compared with that form), no non-canonical numeric hosts (also after IDNA
  normalisation, so fullwidth digits or ideographic dots such as `８.８.８.８` or
  `127。0。0。1` are IP literals),
  **DNS names only** (IP literals refused), ports 80/443 only. `localhost`, `*.localhost`,
  `*.internal`, `*.local`, `*.home.arpa`, `*.localdomain` refused; the name must resolve
  and **every** address must be public (private, loopback, link-local/metadata, CGNAT,
  multicast, reserved, IPv4-mapped/NAT64/6to4 forms of those, Teredo). One message for
  "private" and "does not resolve" (no oracle). There is no private-network override.
* **Connect time:** the connection pool's network backend resolves again, re-checks and
  dials the checked IP (DNS-rebinding defence; TLS still verifies the host name).
  Environment proxies are not used.
* **Every request** during a scan: same host only (http or https), ports 80/443,
  robots-allowed, `Authorization`/`Cookie`/`Proxy-Authorization` removed, no redirects
  followed, `User-Agent: OmniRank-Scanner/<version> (+https://github.com/bemoshiur/OmniRank;
  public read-only scan)`.
* **robots.txt** is fetched first. 2xx: rules apply to the agent `OmniRank-Scanner`
  (groups `OmniRank`, `OmniRank-Scanner` and `*`); if the site root is disallowed the scan
  is refused (403 `robots-disallowed`), and disallowed paths are never requested. 4xx: no
  rules. 5xx, network error or a redirect: refused (403 `robots-unavailable`; an
  unreachable robots.txt is treated as disallow-all, as in RFC 9309). Rules the running
  Python cannot evaluate exactly (wildcards / longest-match before 3.14, see
  `omnirank/robots.py`): refused (403 `robots-unsupported`). On Python 3.11-3.13 this means
  any site whose robots.txt uses `*`/`$` wildcards, or overlapping Allow/Disallow rules, is
  not scanned at all (conservative: a wrong "allowed" would ignore the site's wishes); on
  3.14+ those rules are evaluated. A pure-Python RFC 9309 matcher would remove this gap; it
  is not in this code base yet. The same rules are applied to
  the `http://` variant used by the HTTPS-redirect check.
* **Budgets per scan** (defaults): 5 pages (sitemap sample, or the homepage), 40 requests,
  8 MiB total and 2 MiB per response — counted as **decoded** bytes — 15 s per request,
  60 s per scan, 512 KiB result (findings dropped from the end and `truncated: true` past
  it). The scan's remaining time also caps every connect/read/write timeout of each
  request, so a read in flight cannot run on past the budget by more than one socket wait.
  **Worst case** for one scan request: about 60 s + 15 s (the last request's per-request
  limit) = **~75 s**, plus the system DNS resolver's own time (`getaddrinfo` has no timeout
  OmniRank can set; usually well under a second, tens of seconds on a broken resolver) and
  a little CPU time for parsing.
* **Compression:** requests offer only `gzip, deflate`; the body is decoded alongside the
  download in 64 KiB steps and the limits apply to the decoded size, so a gzip/deflate
  bomb is cut at the limit and never inflated. Any other `Content-Encoding` (br, zstd,
  stacked encodings, unknown) is refused. Compression is not refused outright because the
  perf gate reports a site's real `Content-Encoding`.
* **Rate limits** (token buckets, injectable clock): every request 60 burst then 1/s per
  IP (600 / 50/s globally); scans 3 burst then 1 per 2 minutes per IP (20 burst, 30/min
  globally). The per-IP bucket is checked before the global one is charged. At most 10,000
  clients are tracked (LRU). A "client" is an IPv4 address (IPv4-mapped IPv6 unwrapped) or
  an **IPv6 /64** (one subscriber usually holds a whole /64; counting /128s would hand a
  single client 2^64 buckets). A site is scanned at most once per 15 minutes (result
  reused; robots/target refusals remembered too), which also protects scanned sites; that
  reuse is keyed by **scheme + host (+ non-default port)**, so `http://` and `https://` of
  one site are separate entries, and any path in the pasted URL is ignored.
* **Concurrency:** 2 scans at once (503 + `Retry-After` beyond). The stdlib server caps open
  connections at 32 in total and 4 per client (IPv4 address / IPv6 /64), uses a 10 s
  per-operation socket timeout, and gives each connection a **10 s total deadline** to send
  its whole request (line, headers, body); a slow-loris client past it is dropped unanswered.
  It is still a small thread-per-connection server: `--public` should only ever sit behind
  a **buffering reverse proxy** (which absorbs slow clients, terminates TLS and supplies the
  real client IP); `serve --public` prints a loud warning saying so.
* **Requests:** path <= 2048, query <= 4096 characters, at most 10 query fields, no repeated
  or unknown parameters, headers <= 100 and 16 KiB, no request body (a declared body above
  1 KiB is refused unread). Response headers carry only constants or the hash id.
* **Responses:** `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`,
  `X-Frame-Options: DENY`, a `default-src 'none'` CSP everywhere (HTML adds inline styles
  and `form-action 'self'` only). JSON is ASCII-escaped and CORS-readable (`*`, never with
  credentials). Internal errors return `{"error":{"code":"internal","message":"internal
  error"}}`; the log line carries the exception type only.
* **Privacy:** no accounts, no cookies, no access log, no telemetry. Results live in a
  bounded in-memory LRU (256 results / 32 MiB) keyed by content hash and are lost on
  restart.

## Deploying (UNTESTED — NOT DEPLOYED)

Nothing below has been run.

* **Behind a buffering reverse proxy** on a small VM: `omnirank scanner serve --host
  127.0.0.1` and proxy to it (request buffering on, so slow clients never reach Python). The client IP the rate limiter sees is the proxy's; to rate-limit per
  visitor, wrap `handle_request` yourself and pass the proxy-verified client IP as
  `client_ip` (the scanner never trusts `X-Forwarded-For` on its own).
* **As a Python worker/serverless function:** call
  `omnirank.scanner.service.handle_request(method, path, query, headers, body,
  client_ip=...)` from the platform's handler and copy status/headers/body back. Rate
  limits and the result cache are per process; on a platform that runs many instances,
  add the platform's own rate limiting and a shared cache, or limits multiply.
* The platform must allow outbound HTTP(S) and DNS. The connect-time DNS pinning relies on
  httpx/httpcore internals; the service fails closed if they change.
* Keep the platform's request timeout at **120 s or more**: the worst case is ~75 s plus
  DNS resolver time (see the budgets above).

## Residual risks

* Rate limits and cache are in-process; several workers multiply them.
* A target can still make the scanner wait up to the per-request and per-scan budgets.
* robots.txt is evaluated with `urllib.robotparser`; agent matching is substring-based
  (a group named e.g. `omni` would also apply — the conservative direction).
* Findings derived from pages the scanner refused are dropped and those pages listed in
  `notFetched`; a page cut by the byte/time budget mid-download still shows as
  unreachable, but the scan is then marked incomplete.
