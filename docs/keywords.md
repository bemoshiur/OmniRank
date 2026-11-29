# Keywords (`omnirank keywords`)

Unreleased (newer than v0.4.0). A first-party keyword engine: it works only on **your own**
Search Console data. It never fetches a SERP, never calls a paid keyword index and never
invents a number.

```bash
omnirank keywords --gsc-csv queries-pages.csv                       # every analysis
omnirank keywords --gsc-csv q.csv --striking --format csv > striking.csv
omnirank keywords --gsc-csv now.csv --gsc-prev-csv before.csv --decay
omnirank keywords --property sc-domain:example.com --days 28        # read-only API
omnirank keywords --gsc-csv q.csv --volumes my-volumes.csv --striking
```

Every report ends with this notice: *No search volume or keyword difficulty is shown unless
you supply it with `--volumes`; a paid keyword index is needed for those numbers.*

## Input

Exactly one source:

- `--gsc-csv FILE`: a Search Console export. Parsing is shared with `omnirank pack blog`
  (`packs/gsc.py`): BOM, UTF-16, `,` `;` tab delimiters, localised headers and numbers,
  quoted fields, a 500,000 row cap and a 128 KiB field cap. Needs a `Query` column for
  striking distance, clusters and questions; `Query` and `Page` together for
  cannibalization; `Page` and `Clicks` for decay. `Position` is needed for striking distance.
  The Search Console web UI exports one dimension per table and caps exports at 1,000 rows
  (the report says when a file has exactly 1,000 rows). A `Query` + `Page` file comes from the
  API, Looker Studio or the bulk export.
- `--property SITE`: queries the Search Analytics API through the read-only client in
  `connect/gsc.py` (scope `webmasters.readonly`, no writes). It pulls `query` x `page` rows
  for `--days` days (7..90, default 28) ending 3 days before today (`--end` overrides; the 3
  days is an assumption about data lag, not a published Google figure). `--decay` fetches the
  equal-length window before it as the comparison. Credentials follow `omnirank connect`
  (`docs/connect/`). Not run against a real account in this repository: the client is
  contract-tested with mocks only.

## Analyses

| Flag | What it reports | Evidence |
|---|---|---|
| `--striking` | Queries with average position 8 to 20 inclusive (impression-weighted over pages), at least `--min-impressions` (default 10), by impressions. Shows the page that got most of the impressions. No click gain is estimated. | [experimental] |
| `--decay` | Pages whose clicks fell by at least 30% and 10 clicks between two periods (`--gsc-prev-csv`, a `Date` column covering two windows, or `--property`). Integer arithmetic; computed by `packs.gsc.decay`. The cause is not known. | [correlational] |
| `--cannibal` | Queries with impressions on two or more pages (`packs.gsc.cannibalization`). Several pages for one query is not an error in itself. | [experimental] |
| `--cluster` | Groups of similar queries. | [experimental] |
| `--questions` | Questions found in your own queries. | [experimental] |

With no analysis flag every analysis runs; one that cannot run on the given data is skipped
with a note. An analysis you asked for by name that cannot run (for example `--decay` on one
undated export) is a refusal (exit 2).

### Clustering method

Queries are NFKC-normalised, case-folded and split into tokens (letters, combining marks and
digits; ZWJ/ZWNJ stay inside a word so Bengali conjuncts survive). Stopwords are removed
(English function words and interrogatives, plus Bengali interrogatives) and one trailing `s`
is stripped from ASCII words of five or more letters not ending in `ss`, `us` or `is`.
Two queries are linked when the Jaccard similarity of their token sets is at least **1/2**;
links are merged with union-find, so grouping is **transitive** (a chain of similar queries can
join two that are not similar to each other). Only the `--max-queries` (default 5,000)
highest-impression queries are clustered, and a token shared by more than 300 queries is not
used to find candidate pairs, which keeps the run near-linear. Singletons are counted, not
listed. All of this is a heuristic over words only; there is no embedding, no SERP overlap.

### Questions and intent

English interrogatives (who, what, why, how, when, where, which, is, are, can, does, ...) count
only as the **first** word, or with a trailing `?`. Bengali interrogatives (কেন, কীভাবে,
কিভাবে, কি, কী, কোথায়, কখন, কে, কোন, কত) count anywhere in the query. The lists live in
`scripts/py/omnirank/keywords/constants.py` with a review date (2026-11-29); they are
maintainer-written heuristics, not data from a search engine, and `কি` is also a yes/no
particle. Intent labels (navigational, transactional, commercial, informational,
unclassified) are first-match word lists in the same file, tagged `[experimental]`.

### Volumes

`--volumes FILE` takes `keyword,volume[,difficulty]` (UTF-8 or UTF-16; `volume` a whole
number; `difficulty` 0 to 100). Values are matched to your queries after the same
normalisation and shown as "(supplied)". A row with an unusable volume is skipped and counted;
an out-of-range difficulty is dropped. A query with no match shows "volume not supplied".

## Output

`--format text` (default), `json`, or `csv` (exactly one analysis flag). `--limit N` caps listed
rows. Text output has control and bidi-override characters replaced; CSV cells beginning with
`=`, `+`, `-`, `@`, tab or CR get a leading `'` so spreadsheets do not evaluate them. Output
order is deterministic (impressions, then clicks, then text).

Exit codes: 0 done; 2 usage error, unreadable input, a requested analysis that cannot run, or
an API/authentication failure.

## Limits

- Clusters and intent are word-list heuristics; review them before acting.
- Position is Search Console's impression-weighted average and moves with query mix.
- Real-account `--property` runs, and exports in languages other than English, Spanish,
  French, German and Portuguese headers, are **NOT RUN / UNVERIFIED** here.
- Performance: a 200,000-row CSV runs the full set of analyses in a few seconds on a laptop
  (asserted below 20 s in the test suite to avoid flaking on slow CI).
