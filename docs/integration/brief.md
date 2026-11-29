# Integration notes: task `brief` (backlog 23, B7)

## (a) CHANGELOG `[Unreleased]` bullets

- Added `omnirank brief <keyword|url>`: a content brief from SERP data and the ranking pages,
  with recommended terms (word n-grams shared by at least 2 pages and half of the pages
  analysed), subtopics from competitor headings, People-Also-Ask questions, a word-count band,
  internal-link targets from your sitemap, and an optional score of your own page (term
  coverage, missing terms, length position). All scores are heuristics labelled
  `[experimental]`; competitor text is counted, never copied: a term or subtopic equal to a
  whole competitor sentence, heading or title (2+ tokens) is dropped (tested).
- SERP data from an offline `--serp-file` (Serper, DataForSEO or OmniRank JSON) or your own
  Serper.dev / DataForSEO key: cost estimate first, `[y/N]` (refused on a non-terminal
  without `--yes`), `--max-cost` ceiling, decision logged before the call, one call, no
  retries, key only in a header. DataForSEO needs `--price-per-query` (its Live price was not
  readable); Serper's price and header are marked UNVERIFIED.
- Result pages are fetched through the `omnirank mcp` egress guard (public addresses only,
  connect-time check, redirects re-checked), obey robots.txt for `OmniRank`, ask for
  uncompressed bodies and refuse compressed ones without decoding them (no compression bombs),
  and stop reading past 2 MB.

## (b) README / ROADMAP / AGENTS.md text

README, command list:

```
omnirank brief "keyword" --serp-file serp.json      # content brief [experimental heuristics]
omnirank brief https://site/page --serp-file serp.json --sitemap sitemap.xml   # score your page
omnirank brief "keyword" --serp-provider serper --estimate   # BYOK SERP; estimate first
```

with a link to `docs/brief.md` and the sentence: "Brief scores are heuristics, not ranking
factors; competitor pages are used for word counts only."

ROADMAP: mark backlog 23 / B7 "content brief + scoring (BYOK SERP)" as done in Unreleased,
with "live provider smoke test NOT RUN (docs/brief.md)".

AGENTS.md (commands section): "`omnirank brief <keyword|url>` — content brief from a SERP file
or the owner's Serper/DataForSEO key (paid call: estimate, confirmation, log). Read-only
except `--out` (new file inside the root) and `.omnirank/` state. Never present its numbers as
ranking factors."

## (c) CLI registration summary

- `scripts/py/omnirank/cli.py`: two additive hunks: `add_brief_parser(sub)` after the MCP
  parser registration, and a `brief` dispatch branch calling
  `omnirank.brief.runner.run_brief`.
- New package `scripts/py/omnirank/brief/` (`constants`, `text`, `serp`, `cost`,
  `fetchpages`, `analyze`, `render`, `runner`, `egress`). `brief/egress.py` is the ONLY
  module that imports from `omnirank.mcp_server` (`EgressPolicy`, `GuardedTransport`,
  `PolicyError`, `_strip_controls`; unchanged). Moving to a shared `netguard` module is a
  one-line import change there (a test enforces that no other brief module imports
  `mcp_server`).
- MCP: not added to the allow-list. A candidate read-only tool would be `brief` with
  `--serp-file` only (no paid provider, no `--out`); controller decision.
- Tests: `tests/test_brief_{text,serp,fetch,analyze,cli}.py`, fixtures in
  `tests/fixtures/brief/`.
