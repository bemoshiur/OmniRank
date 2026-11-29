# Site crawler (`omnirank crawl`)

Unreleased (newer than v0.4.0). `omnirank crawl` fetches a site the way a polite search
crawler would and reports what a site-audit tool reports: status codes, redirect chains
and loops, broken internal links, orphan pages, the internal link graph, sitemap-vs-crawl
differences, duplicate and near-duplicate content, duplicate titles and descriptions,
hreflang problems, likely soft 404s and images without `alt` or dimensions. You can also
pull your own fields out of every page with CSS, XPath or regex.

It is a **public read-only scan**: it only sends `GET` requests, never logs in, never
submits forms and never changes anything on the site. Crawl sites you own, or label the
result as a public read-only scan when you share it.

```bash
omnirank crawl https://example.com/                          # up to 500 URLs -> .omnirank/crawl/crawl.json
omnirank crawl https://example.com/ --max 2000 --format csv   # pages.csv + issues.csv
omnirank crawl https://example.com/ --format sarif --out reports/crawl
omnirank crawl https://example.com/ --extract price=css:.price \
    --extract sku=xpath://span[@class='sku']/text() --extract year=regex:20\d\d
omnirank crawl https://example.com/ --render --render-trusted-site   # JavaScript rendering (optional Playwright)
```

## Politeness and safety

| Rule | What the crawler does |
|---|---|
| Identifies itself | Every request carries `User-Agent: OmniRank/<version> (+https://github.com/bemoshiur/OmniRank)` |
| robots.txt | Fetched first and obeyed for the user-agent token `OmniRank` (a group naming `OmniRank`, else the `*` group). 2xx: rules apply; 4xx ("unavailable"): no rules (crawl allowed); 5xx or no answer ("unreachable"): **nothing** is crawled (RFC 9309 2.3.1). Redirects of robots.txt are followed up to 5 hops (RFC 9309 2.3.1.2, e.g. `http://` to `https://`); every hop goes through the egress policy and may leave the host, and the rules still apply to the crawled site. A loop or more than 5 hops counts as unavailable (allow all); a hop refused by the egress policy counts as unreachable (disallow all). `robots.redirects` and `robots.reason` in the report show what happened. Every URL, including each redirect hop, each sitemap and each browser sub-request, is checked before it is requested. |
| robots.txt matching | RFC 9309 section 2.2.2, implemented in `crawl/robotsgate.py` the same on every Python version: the longest matching rule wins, `Allow` wins a tie, `*` and the trailing `$` are honoured. The file (at most 512 KiB) is parsed once into an index (literal rules looked up through the prefixes of the path, wildcard rules indexed by their literal prefix and matched in linear time, no regex) and verdicts are cached per path, so a 20,000-rule file evaluates hundreds of URLs in well under a second. |
| Rate limit | At least `--delay` seconds (default 1.0) between the starts of any two requests; a larger `Crawl-delay` in robots.txt wins (capped at 30 s). |
| Concurrency | `--concurrency` parallel requests (default 2, maximum 8). Results are processed in discovery order, so the report is the same at any concurrency. |
| Same site only | Only URLs on the start URL's exact host (and port) are fetched; `http` and `https` both count. Sub-domains are other sites. External links are recorded, not requested, unless you pass `--check-external`. |
| Redirects | Never followed blindly. Each hop is recorded (URL + status) and re-validated before it is requested: egress policy, same-site rule, robots.txt. At most `--max-redirects` hops (default 5). A hop back to a URL already in the chain is a **loop**. A hop to another host is recorded as `offsite` and not followed. |
| SSRF | The start URL, every hop and every external check go through the same egress policy as `omnirank mcp`: http(s) only, no user info, no loopback/private/link-local/metadata/reserved address (also via IPv4-mapped, NAT64, 6to4 and Teredo forms), checked when the request is made **and** again when the connection is opened (DNS rebinding). `--allow-private-network` lifts this for local development only. |
| Compression | Requests send `Accept-Encoding: identity`. A server that compresses anyway is decoded by the crawler itself, one bounded step at a time (`zlib` with a maximum output length), so a compression bomb never expands past the page cap. One `gzip` or `deflate` layer is decoded; stacked encodings (`gzip, gzip`) and `br`, `zstd` or `compress` are refused as `skipped: unsupported-encoding` without decoding. |
| Budgets | `--max` URLs (default 500, max 100,000), `--depth` (default 10), `--max-page-bytes` per response, wire bytes and decoded bytes alike (default 5,000,000; a larger page, or a `Content-Length` over the cap, is recorded as `skipped: too-large` and not parsed or counted as a broken link), `--max-total-bytes` (default 500,000,000), `--max-seconds` (default 1800), `--timeout` for each whole request, headers to last byte (default 15 s). When a budget stops the crawl, `budget.exhausted` says which one and the terminal summary says the counts cover only what was fetched. |
| Hostile responses | A `Location` header the crawler cannot use (`mailto:`, `javascript:`, `data:`, a NUL, a 100 KB value) is recorded as `invalid-location`; no response can stop the crawl with a traceback. If something unexpected still happens, the report of what was crawled so far is written with `aborted` set and the exit code is 1. |
| Untrusted content | Text from pages is stripped of control characters and bidi overrides before it is printed or stored. Sitemaps are parsed only after the DOCTYPE/ENTITY check of `omnirank.packs.xmlsafe` (no entity expansion), and at most 5,000,000 bytes, 50 child sitemaps and 50,000 URLs are read. |
| Output files | Written only inside the current directory (default `.omnirank/crawl/`); a `..` escape or a symlinked directory is refused before any request is sent. Files are written to a temporary name and renamed into place, never through a symlink. |

## What is extracted per page

Status code, content type, bytes, redirect chain (`redirect.chain`, `redirect.hops`,
`redirect.result`, `redirect.final_url`), canonical URL, `<meta name="robots">`,
`X-Robots-Tag`, `<title>`, every `<h1>`, meta description, `hreflang` alternates, word
count of the main content, internal and external links (target, anchor text, `rel`
tokens), images without an `alt` attribute (`alt=""` counts as present: it marks a
decorative image) and images without `width`/`height`. Only 2xx HTML responses are parsed;
other responses are recorded with their status only.

Links with `rel="nofollow"` and every link on a page whose robots directives say
`nofollow` (or `none`) are recorded in the link graph but not followed.

## Site-level analysis: definitions

| Count | Definition |
|---|---|
| `broken_links` | Unique (source, target) internal link pairs whose target answered 4xx, 5xx or nothing (connection error). External targets join this list only with `--check-external`. |
| `redirects`, `redirect_chains`, `redirect_loops` | URLs reached by a link, the sitemap or as the start URL that answered 3xx; of those, chains need 2 or more hops, loops revisit a URL. |
| `orphans` | Sitemap URLs (other than the start URL) that no crawled page links to, directly or through a link to a URL that redirects to them. |
| `sitemap_not_linked` | Sitemap URLs that link discovery from the start URL did not reach (they are then fetched from the sitemap). |
| `sitemap_url_not_ok` | Sitemap URLs that were crawled and are not indexable 2xx HTML pages (error, redirect, `noindex`, or canonicalised elsewhere). |
| `crawled_not_in_sitemap` | Indexable pages (2xx HTML, no `noindex`, canonical absent or self) that the sitemap does not list. |
| `in_degree`, `out_degree`, `depth` | Over unique internal `<a href>` pairs (self-links excluded). Depth is the shortest distance from the start URL over link and redirect edges (each hop counts 1); `null` means unreachable from the start URL. |
| `exact_duplicate_groups` | Pages with identical main content: the words of `<main>`, else `<article>`, else `<body>` (scripts and styles removed), compared case-insensitively. Navigation and footers outside `<main>` are therefore ignored when a page has `<main>`. |
| `near_duplicate_pairs` | Pairs whose 5-word shingle sets have **Jaccard similarity >= 0.90** (exact when both pages have at most 256 shingles; otherwise estimated from each page's bottom-256 sketch). Each page is sketched once; candidate pairs come from LSH banding of a 128-bin one-permutation MinHash signature (16 bands of 8 rows: a pair at 0.90 is missed with probability about 1 in 10,000), so 1,000 templated pages take seconds, not minutes. At most 5,000 OK HTML pages and 500,000 candidate pairs are examined; beyond that `near_duplicate_truncated` is true and the notes say so. Exact duplicates are not repeated here. |
| `duplicate_title_groups`, `duplicate_description_groups` | OK HTML pages sharing a title or meta description (case and whitespace ignored). |
| `hreflang_invalid` | Codes that are not `language[-Script][-REGION]` (ISO 639 language, ISO 15924 script, ISO 3166 / UN M.49 region) or `x-default`. |
| `hreflang_non_reciprocal` | Page A names B as an alternate, B was crawled as an OK HTML page, and B does not name A back. |
| `hreflang_bad_target` | An alternate that was crawled and answered an error or non-HTML. Same-site alternates are queued for crawling, so they get checked. |
| `hreflang_not_checked` | Alternates that were not crawled (another site, robots.txt or a budget): neither good nor bad. |
| `hreflang_missing_self` | Pages with hreflang annotations that do not list themselves. |
| `hreflang_duplicate_lang` | A language(-region) code pointing to more than one URL on one page. |
| `canonical_target_not_ok`, `canonical_chain`, `canonical_cross_domain` | The canonical URL (queued for crawling when it is on the site) answered an error or non-HTML; it canonicalises again elsewhere; it is on another host (informational). |
| `soft_404` (**heuristic**, `[experimental]`) | A 2xx page whose title or h1 reads like an error page ("404", "not found", "no longer available", "পাওয়া যায়নি" ...). The crawl also requests one URL that cannot exist (`/omnirank-404-probe-<hash>`); if it answers 2xx the site serves soft 404s (`crawl.soft404.site`). Confirm by hand. |

Each issue in the report has an evidence tag (`[standard]` for protocol facts such as a
404 status, `[guideline]` for search-engine guidance such as reciprocal hreflang,
`[experimental]` for the soft-404 heuristics); the heuristic ones also carry
`"heuristic": true`. None of these counts is a ranking
prediction.

## Custom extraction (`--extract`)

`--extract name=css:SELECTOR`, `name=xpath:EXPRESSION` or `name=regex:PATTERN`
(repeatable; the name is letters, digits, `_` or `-`). Each page gets
`extract: {name: [values]}` (at most 20 values per name, 500 characters each).

* **CSS** uses BeautifulSoup `select` (soupsieve): text content of the matching elements.
* **XPath** uses lxml: strings, or the text content of matching elements. Functions that
  load other documents (`document()`, `doc()`, `doc-available()`, `unparsed-text()`,
  `collection()`) and every prefixed extension function (`php:function()`,
  `exsl:node-set()` ...) are refused when the option is parsed, before any request.
* **Regex** searches the page HTML (at most 100 matches; group 1 if the pattern has a
  group). Patterns longer than 500 characters and back-references are refused.

All three run in ONE separate worker process with a time budget per page and extractor
(`--extract-budget`, default 2 s): Python's regex engine cannot be interrupted
(`(a+)+$`), and an XPath such as `//div[count(following::div) > count(preceding::div)]`
is quadratic in the page size. When the budget runs out the worker is killed and
restarted, the value is `null` and `extract_errors` says `timeout`; after 3 timeouts that
extractor is disabled for the rest of the crawl. The input is the first 1,000,000
characters of a page already capped by `--max-page-bytes`.

## Output

| `--format` | Files in `--out` (default `.omnirank/crawl`) |
|---|---|
| `json` (default) | `crawl.json`: summary, issues, duplicates, every page, every link, robots and sitemap details, budget, notes |
| `csv` | `pages.csv` (one row per URL) and `issues.csv` (one row per issue). A cell whose first non-blank character is `=`, `+`, `-`, `@` or their fullwidth forms (`＝ ＋ － ＠`), or that starts with a tab or carriage return, is prefixed with `'` so a spreadsheet does not run it as a formula. |
| `sarif` | `crawl.sarif` (SARIF 2.1.0, same writer as `omnirank sweep --sarif`) for code-scanning dashboards |

Exit codes: `0` the crawl finished (whether or not it found issues); `1` the start page
could not be crawled (robots.txt disallows it, no response, or 4xx/5xx), or an unexpected
error stopped the crawl (`aborted` in the report); the report is still written; `2` a usage, policy or output-path problem (nothing is fetched).

## JavaScript rendering (`--render`)

By default the crawl reads the raw HTML the server sends. With `--render`, each OK HTML
page is also rendered in a headless browser and the **rendered** DOM is what is parsed
(links, title, word count, custom extraction); `raw_word_count` keeps the raw-HTML word
count so you can see content that only exists after JavaScript runs.

`--render` runs the site's own JavaScript, so it also needs `--render-trusted-site`
(without it the command exits with code 2). Rendering uses
[Playwright](https://playwright.dev/python/) **only if it is already installed**; OmniRank
does not depend on it. Without it, `--render --render-trusted-site` exits with code 2 and
prints:

```text
pip install playwright && playwright install chromium
```

How the browser is kept in bounds:

* The page document is the HTML the crawler already fetched (robots.txt and egress
  checked); it is not fetched twice.
* **Every other request the page makes is answered from Python** through the crawl's own
  fetch path: egress policy including the connection-time address check (DNS rebinding),
  rate limit, byte cap, robots.txt and the same-site rule. The browser is never allowed to
  continue a request on its own.
* Only `GET` requests for `http(s)` URLs on the crawled host are answered. Other hosts,
  other methods, `ws:`/`wss:`/`blob:`/`data:`/`ftp:` URLs, WebSocket and EventSource
  requests are aborted. A redirect is handed back to the browser and **not** followed by
  the crawler; if the browser follows it, that request is marked as a redirect and
  aborted.
* WebSockets are also refused through Playwright's `route_web_socket` where available;
  service workers are blocked; Chromium is started with WebRTC limited to proxied UDP and
  background networking, DNS prefetch and hyperlink pings turned off.

Remaining gaps (not verified, NOT RUN): whether those Chromium flags fully stop every
browser-initiated connection (for example speculative preconnects) depends on the
Chromium version; a browser resolving a host name on its own would not get the crawl's
DNS-rebinding check. Use `--render` only on sites you trust.

### Manual check: `--render` (NOT RUN)

The Playwright code path is covered only by unit tests with a fake renderer; it has **not
been run against a real browser** in this repository. To check it yourself:

1. `python -m venv /tmp/pw && /tmp/pw/bin/pip install -e scripts/py playwright && /tmp/pw/bin/playwright install chromium`
2. Serve a small local site whose links are added by JavaScript, for example a folder with
   `index.html` containing
   `<main><p>raw</p></main><script>document.querySelector('main').insertAdjacentHTML('beforeend', '<a href="/js-only.html">js</a>')</script>`
   and a `js-only.html`, with `python -m http.server 8000`.
3. In another directory: `mkdir -p /tmp/pw-run && cd /tmp/pw-run && /tmp/pw/bin/omnirank crawl http://127.0.0.1:8000/ --allow-private-network --delay 0 --render --render-trusted-site --out out`
4. Expect: `js-only.html` in `out/crawl.json` `pages`, `rendered: true` on the home page,
   and the same crawl **without** `--render` not finding `js-only.html`.
5. Sub-request guard: with the local `http.server` still running, crawl a public page you
   own that contains `<img src="http://127.0.0.1:8000/probe.png">`, with `--render --render-trusted-site` and
   **without** `--allow-private-network`. The local server's log must show no request for
   `/probe.png`.

## Limits (honest)

* Gzip-compressed sitemap files served as `application/gzip` (`.xml.gz`) are not unpacked;
  they are reported as a sitemap problem. Content-Encoding gzip is handled.
* Only `<a href>` links are followed (not `<area>`, JavaScript handlers or
  `<link rel="next">`); with `--render`, links added by JavaScript are seen.
* Robots meta tags addressed to a named crawler (`<meta name="googlebot">`) are not read;
  `X-Robots-Tag` values with an agent prefix are read for every agent.
* Near-duplicate detection examines at most 5,000 OK HTML pages and 500,000 candidate
  pairs (reported when cut short).
* The report stores at most 200,000 links (`links_truncated` and a note say when);
  link discovery itself is not cut, but degrees and broken-link counts then cover only
  the stored links.
* Links inside `<template>` and `<noscript>` are not part of the link graph.
* `--check-external` checks at most `--external-per-host` URLs per host and 200 in total,
  fetching each host's robots.txt first; it is off by default.
