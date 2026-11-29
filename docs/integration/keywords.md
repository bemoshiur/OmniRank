# Integration notes: `keywords` (backlog 21, B6)

## (a) CHANGELOG `[Unreleased]` bullet

- `omnirank keywords`: first-party keyword engine over your own Search Console data (CSV
  export or the read-only API via `--property`): striking distance (position 8-20, compared raw), decay,
  cannibalization (both reuse `packs/gsc.py`), deterministic query clusters, questions mined
  from your own queries (English and Bengali), heuristic intent labels, optional
  `--volumes` import. No volume or difficulty is ever invented. `--format text|json|csv`
  (CSV is formula-injection safe). See `docs/keywords.md`.

## (b) README / ROADMAP / AGENTS.md text

README (commands table): `omnirank keywords [--striking|--decay|--cannibal|--cluster|--questions] (--gsc-csv FILE | --property SITE)` - striking distance, decay, cannibalization, query clusters and questions from your own Search Console data; no paid index, no invented volume.

ROADMAP: tick "first-party keyword engine (B6)" under the SEO-engine items.

AGENTS.md / CLAUDE.md / GEMINI.md (commands list): `omnirank keywords` reads a Search Console
export or (read-only) the API and reports striking-distance queries, decay, cannibalization,
query clusters and questions. Never present its clusters or intent labels as search-engine
data; they are `[experimental]` word-list heuristics. Never quote a volume that did not come
from the user's `--volumes` file.

## (c) CLI registration summary

- New package `scripts/py/omnirank/keywords/` (`constants`, `text`, `engine`, `source`,
  `report`, `runner`).
- `scripts/py/omnirank/cli.py`: +2 additive blocks only: `add_keywords_parsers(sub)` after
  the track parsers, and an `if args.command == "keywords"` dispatch before `mcp`.
- MCP: not exposed (controller decides; the command is read-only, but `--property` uses
  stored credentials, so only `--gsc-csv` would be a safe MCP shape).
- Clustering is bounded: `--max-queries` max 50,000, 3M candidate-comparison budget with an explicit "clustering truncated" note. Evidence tags: decay/cannibalization `[correlational]`, clusters/questions/intent `[experimental]`, striking distance plain arithmetic. `--decay-window` (default 90) is the only addition to the flag list.
- Depends on `omnirank.packs.gsc` (loader, `cannibalization`, `decay`, `norm_query`, `_sniff`,
  `_header_key`: two underscore helpers are imported for the volumes CSV), `connect.gsc`,
  `connect.google_auth`, `track.analysis.printable`.
