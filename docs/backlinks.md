# `omnirank backlinks import`: summarise a link export you already have

```bash
omnirank backlinks import links.csv                    # format detected from the header
omnirank backlinks import links.csv --format ahrefs-wmt --json
omnirank backlinks import anchors.csv --brand "Acme"   # name the brand for anchor classes
```

New in v0.5.0. OmniRank has **no link index of its own**, makes **no network call** and writes
nothing. It reads a CSV you exported and counts what is in it. Every number is a row count;
nothing is estimated, scored or filled in. A BYOK Ahrefs/Semrush API import is **not built**:
export a CSV from the tool instead.

## Formats

| `--format` | Input | Columns used |
|---|---|---|
| `ahrefs-wmt` | Ahrefs Webmaster Tools backlinks export | `Referring page URL`, `Target URL`; optional `Anchor`, `Nofollow`, `UGC`, `Sponsored` |
| `bing` | Bing Webmaster Tools inbound links | `Source URL`, `Target URL`; optional `Anchor Text` |
| `gsc` | Search Console Links tables (one per file) | `Site`+`Linking pages`, or `Target page`+`Incoming links`, or `Linking text`+`Links` |
| `csv` | Any CSV with a `source` column | `source`; optional `target`, `anchor`, `rel`, `nofollow`/`ugc`/`sponsored` |

**UNVERIFIED:** the vendor column names above are from documentation as remembered; no live
export was available. An unknown header is refused with the headers found, never guessed.
Reading has the Search Console loader's hardening: BOM and UTF-16, comma/semicolon/tab
sniffing, a field-size limit, a 500,000-row cap, strict decoding. Control and bidi
characters are stripped from every printed string.

## Output

Referring domains (registrable domain, an approximation: last two labels, three for
`co.uk`/`com.bd`-style suffixes), top linked pages, anchor-text distribution, nofollow/UGC/
sponsored counts, exact duplicate rows removed (and reported), unreadable rows counted.
A section the export cannot provide is reported as "not in this export".

## `[experimental]` anchor heuristics

Classes: brand, naked URL, generic, empty, other. Flagged anchors (heuristics for a person to
look at, not a verdict, no action implied): a term from a short list (`SPAM_TERMS`); a
non-brand anchor with at least 5 links making up at least 30% of at least 10 anchored links;
the same anchor 10+ times from one domain. Thresholds are constants in
`packs/backlinks.py`. There is no authority score, toxicity score or disavow advice.

## Domains and schemes

Sources that are not http(s) (`javascript:`, `data:`, `mailto:` ...) are counted as
`skippedScheme`, never as domains. Punycode (`xn--`) and Unicode forms are one domain. The
registrable domain is a heuristic, **not the public-suffix list**: `www.` is dropped, two-letter
country TLDs after a listed second-level label keep three labels (`co.uk`, `com.bd`, `pe.kr`,
`co.id`, `com.au` ...), and a short list of multi-tenant hosts keeps one more label
(`x.blogspot.com`, `a.github.io`). Anything unlisted collapses to its last two labels.

Files must be regular files of at most 64 MiB: FIFOs, devices and sockets are refused without
reading. `--anchors-csv` prints the anchor table as formula-injection-safe CSV.
