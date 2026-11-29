# Integration notes: `crawl` (backlog 19, spec §13.4 B2)

Branch `feat/s5-crawl`. For the controller to merge into the shared files.

## (a) CHANGELOG `[Unreleased]` bullets

```markdown
### Added
- `omnirank crawl <url>`: polite site crawler (robots.txt obeyed for the `OmniRank`
  user-agent, identified user-agent, rate limit and concurrency cap, same-site only, URL /
  depth / byte / time budgets, SSRF-safe via the `omnirank mcp` egress policy). Records
  redirect chains and loops hop by hop (each hop re-validated), status codes, canonical,
  meta robots / X-Robots-Tag, title / h1 / description, hreflang, word count, links with
  anchor text and rel, images without alt or dimensions. Site analysis: internal link graph
  (in/out degree, depth), orphan pages, sitemap-vs-crawl diff, broken links, exact and
  near-duplicate content (Jaccard >= 0.90 on 5-word shingles), duplicate titles and
  descriptions, hreflang validity and reciprocity, soft-404 heuristics. Custom extraction
  with `--extract name=css:|xpath:|regex:` (all run in a killable worker with a time
  budget). Exports JSON, CSV (formula-injection safe) and SARIF. robots.txt redirects
  followed per RFC 9309 (5 hops) and its rules parsed once (RFC 9309 longest match);
  compressed responses decoded incrementally under the page cap (stacked/unknown
  encodings refused); canonical and hreflang self/duplicate checks. Optional
  `--render --render-trusted-site` uses Playwright only if already installed (not a
  dependency): every browser sub-request is answered through the crawl's own guarded
  fetch path (NOT RUN against a real browser). See docs/crawl.md.
```

## (b) README / ROADMAP / AGENTS.md / docs index text

README command list (next to `sweep`):

```markdown
- `omnirank crawl https://example.com/` — crawl up to 500 URLs politely and report redirect
  chains/loops, broken links, orphans, duplicates, hreflang problems and the internal link
  graph (JSON, CSV or SARIF). See [docs/crawl.md](docs/crawl.md).
```

ROADMAP: mark backlog item 19 (B2 crawler parity) as done in Unreleased; keep "JS rendering
against a real browser" as a manual, NOT RUN check (docs/crawl.md, "Manual check:
--render").

AGENTS.md / CLAUDE.md / GEMINI.md command table row:

```markdown
| `omnirank crawl <url> [--max 500] [--render --render-trusted-site] [--extract name=css:SEL] [--format json|csv|sarif]` | Site crawl + link graph, redirects, duplicates, hreflang, orphans (read-only, robots.txt obeyed) |
```

docs/README.md index: add `- [Site crawler](crawl.md) — omnirank crawl`.

## (c) CLI registration summary

- New package `scripts/py/omnirank/crawl/` (`urls`, `robotsgate`, `fetcher`, `parse`,
  `custom`, `render`, `sitemap`, `crawler`, `analyze`, `export`, `text`, `runner`).
- `cli.py` (additive only): `_build_parser` calls `crawl.runner.add_parser(sub)`; `main`
  dispatches `args.command == "crawl"` to `crawl.runner.run_crawl(args)`. No other command
  changed.
- No change to `mcp_server.py`. It is imported for `EgressPolicy`, `GuardedTransport`,
  `PolicyError` and `_strip_controls`. `crawl/fetcher.py` maps the guard's
  "omnirank mcp" wording to generic text and recognises its size refusal by the phrase
  "response body larger than" (keep that phrase, or update `fetcher._TOO_LARGE_MARK`, if
  the egress module is refactored). `omnirank.robots` is no longer used by the crawl (it
  has its own RFC 9309 matcher in `crawl/robotsgate.py`). MCP exposure: NOT added (controller's decision; the
  command makes many outbound requests, so if exposed it should keep the MCP server's
  egress policy and a small `--max`).
- No new dependencies. `playwright` is detected at runtime with
  `importlib.util.find_spec` and never imported unless `--render` is used.
- Tests: `tests/test_crawl_fixes.py` (review fixes), `tests/test_crawl_fixture.py` (55-page acceptance fixture, hand-computed counts),
  `tests/test_crawl_security.py`, `tests/test_crawl_extract.py`, `tests/test_crawl_cli.py`,
  fixture site `tests/_crawl_site.py`.
