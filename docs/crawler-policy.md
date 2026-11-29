# AI crawler policy

OmniRank shows what your `robots.txt` currently does for each kind of AI crawler and what each
choice costs. **It never recommends blocking or allowing anything**: the choice is yours, per
category. Everything here is informational: it never fails a build.

## The three categories

| Category (id) | What it does | If allowed | If blocked |
|---|---|---|---|
| **training** (`training`) | collects pages to train models or build datasets | your public pages may become training data | that crawler is asked not to collect from now on; already-collected data stays, other collectors are unaffected |
| **search / retrieval** (`search`) | indexes pages so a product can retrieve and cite them | pages can be retrieved and cited or linked there (no promise of traffic) | pages are not added to that product's index, so they cannot be cited from it |
| **user-triggered fetch** (`user`) | opens one page because a person asked an assistant to | an assistant can read the page when a person points it at it | vendors that honour robots.txt for these fetches will not read it; several vendors document that these fetchers may ignore robots.txt |

Classic search crawlers (Googlebot, Bingbot, Applebot) are listed for reference only. They are
never part of a category and never appear in a snippet: blocking them removes the site from that
search engine, which is not an AI-crawler choice.

## The taxonomy (`omnirank/data/ai_crawlers.json`)

Per entry: user-agent token, operator, category, purpose, whether the vendor says it honours
robots.txt, official documentation URL, `checked_on`, `verified` and a `source_note`.
`verified: true` means the entry was read on its official page on `checked_on` (2026-11-29 for
this snapshot); everything else is `verified: false` and printed as **UNVERIFIED** in the text
report, the JSON report and the snippet header. Vendors change tokens and behaviour: this is a
dated snapshot, not live truth. A malformed table is refused rather than guessed at.

Read on an official page on 2026-11-29 (`verified: true`): GPTBot, OAI-SearchBot, ChatGPT-User
([OpenAI](https://developers.openai.com/api/docs/bots)); ClaudeBot, Claude-SearchBot,
Claude-User ([Anthropic](https://support.claude.com/en/articles/8896518-does-anthropic-crawl-data-from-the-web-and-how-can-site-owners-block-the-crawler));
Google-Extended and Googlebot ([Google](https://developers.google.com/search/docs/crawling-indexing/google-common-crawlers));
PerplexityBot, Perplexity-User ([Perplexity](https://docs.perplexity.ai/guides/bots));
Applebot, Applebot-Extended ([Apple](https://support.apple.com/en-us/119829));
CCBot ([Common Crawl](https://commoncrawl.org/ccbot));
meta-externalagent, meta-externalfetcher, facebookexternalhit ([Meta](https://developers.facebook.com/docs/sharing/webmasters/web-crawlers));
Amazonbot, Amzn-SearchBot, Amzn-User ([Amazon](https://developer.amazon.com/amazonbot)).

**UNVERIFIED:** Bingbot (the official page returned no content; only a search summary was
seen). Not in the table at all, because no official page was read: ByteDance Bytespider,
Cohere, Diffbot, DuckAssistBot and others. Add them with a URL and a date once you have read
the vendor page.

## What `omnirank sweep` reports

A text section "AI crawler policy" and, in the JSON report, a `crawlerPolicy` block, plus
one `info` finding per category (`geo.crawler-policy.training|search|user-fetch`, gate
`crawler-policy`). For each category robots.txt is described as **allowed**, **blocked**,
**partially** (some tokens blocked, or some paths disallowed) or **not mentioned** (no group
names those tokens, so the `*` group applies); a missing robots.txt is stated as such, and a
file that is clearly not a robots.txt (for example an HTML page served with status 200) is
"not evaluated" with the reason printed. Evaluation is pure Python and identical on Python
3.11 to 3.14 (it does not use `urllib.robotparser`, whose behaviour changed in 3.14). Parsing
follows RFC 9309:
consecutive `User-agent` lines share a group, tokens match case-insensitively, a specific group
replaces `*`, the longest matching rule wins and `Allow` wins ties, `*`/`$` wildcards, empty
`Disallow` allows, BOM/CRLF are handled, and only the first 500 KiB are read (the report
says when that byte cap fired). `Crawl-delay`/`Sitemap` lines between `User-agent` lines do
not split a group; a group token must match the crawler's token exactly (`Claude` does not
match `ClaudeBot`). Vendor-documented fallbacks (Applebot to Googlebot rules, Amzn-SearchBot to
other search bots) are labelled in the output ("evaluated against *, not applied"), not applied.

Info findings cost no score and can never fail a build (only `error` findings can, and none of
these is one). `crawler-policy` is in the `failOn` enum for completeness; listing it has no
effect.

## Stating your own choice

```json
{ "crawlerPolicy": { "training": "block", "search": "allow", "userFetch": "allow" } }
```

Keys are optional; set only the categories you have decided. When set, the sweep checks
whether robots.txt matches: a mismatch is one `warning` finding
(`geo.crawler-policy.mismatch`) **for that category only**. It costs 3 raw points, which is
4 points of the `geo` layer score (over its divisor of 75), and cannot fail a build. Categories you did not set are only described.

`omnirank sweep --config omnirank.config.json --crawler-snippet` prints a robots.txt snippet
for your choices to **stdout only**; it never writes a file. Allow groups repeat the `*` rules
from your robots.txt except one that disallows the whole site (it would contradict "allow"; the
header says so), then end with `Allow: /`; the longer copied rules still win (a crawler with its
own group ignores `*`, so a bare `Allow: /` would lift your own restrictions). Groups that name
the same crawler MERGE (RFC 9309): the header lists any existing group for the chosen tokens,
and you must remove it before adding the snippet. The header lists each token's verification state. Without a
`crawlerPolicy` it prints nothing and says why on stderr.

`omnirank pack product --robots-snippet training=block ...` uses the same table and generator.

## Limits

robots.txt is advisory: well-behaved crawlers honour it, some user-triggered fetchers say they
may not, and it is not access control. What crawlers actually do needs server logs:
`omnirank logs` ([logs.md](logs.md)) counts requests by claimed user-agent, verified only
against IP ranges the operator publishes if you supply them.

## llms.txt

`llms.txt` / `llms-full.txt` are an `[experimental]` agent and developer-convenience interface,
not a ranking or citation lever. Google has said it does not use them (this is attributed to the
project owner's notes and secondary press coverage; Google's own page was not read here, so it
is unverified in this repository). A missing file is an `info` finding that costs no score.
