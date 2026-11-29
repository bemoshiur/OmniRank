# Integration notes: tracker2 (backlog item 22)

Branch `feat/s5-tracker2`. Commit `feat(track): prompt discovery from GSC queries and cost estimator improvements`.

## (a) CHANGELOG `[Unreleased]` bullets

### Added

- `omnirank track discover (--gsc-csv FILE | --property SITE) [--out prompts.json]`: generates a
  prompt set for `omnirank track ai` from your own Search Console queries (CSV export, or the
  read-only API). No LLM is called and nothing is spent. Question-shaped queries become how-to
  prompts, branded queries branded prompts, comparison cues (`vs`, `alternative`, `বনাম`)
  comparison prompts and local cues (`near me`, `কাছাকাছি`, `--local-term`) local prompts. Prompt
  text is only your query plus a fixed, listed template (a trailing `?` on how-to prompts);
  selection is deterministic, capped and de-duplicated; queries with control characters, `@`,
  URLs or long digit runs are never turned into prompts. The cost estimate of running the set is
  printed first; `--out` writes only after confirmation (or `--yes`), inside the project root,
  atomically, with the decision logged first.
- `omnirank track ai` estimate output: a per-engine breakdown table (calls, tokens, USD, price
  status), a confidence note (never "high"), an assumptions list, and `--budget USD`, a what-if
  that prints how many runs of the prompt set fit a budget (implies `--estimate`).

Review-fix note for the CHANGELOG bullet: discover also filters instruction-like and
personal-data-like queries (best-effort heuristic; the owner must review the file, because queries
come from strangers and prompts go to third-party LLMs), refuses to overwrite any existing file
that is not a valid prompt set (even with `--force`) and denies project/tool config names.

## (b) README / ROADMAP / AGENTS.md text

README, in the `track` section (after the `track ai` example):

```
omnirank track discover --gsc-csv queries.csv                 # preview prompts + cost estimate
omnirank track discover --gsc-csv queries.csv --out prompts.json   # asks before writing
omnirank track ai --prompts prompts.json --budget 5           # what fits in $5 (nothing sent)
```

ROADMAP row 22: status `done (offline-verified)`. Text: "Prompt discovery from Search Console
queries (`omnirank track discover`, CSV or read-only API) and the improved estimator (per-engine
breakdown, confidence, assumptions, `--budget` what-if) exist and are tested on fixtures. Not run
against a real Search Console property or real provider accounts. Categories come from a
hand-made English/Bengali cue list, which is a heuristic."

AGENTS.md: add `omnirank track discover` and `track ai --budget` to the command list; note that
`discover` writes only with `--out` plus confirmation.

## (c) CLI registration summary

- `scripts/py/omnirank/track/runner.py` (additive, 8 lines): imports `estimate_view`; `track ai`
  gains `--budget USD`; the estimate section prints the details block; `run_track` dispatches
  `track_command == "discover"` to `discover_cli.run_discover`; `add_parsers` calls
  `discover_cli.add_parser(tsub)`.
- New modules: `track/discover.py` (pure logic), `track/discover_constants.py` (cue lists and the
  TEMPLATE TEXT), `track/discover_cli.py` (CLI, confirmation, path confinement),
  `track/estimate_view.py` (breakdown, confidence, assumptions, what-if).
- No change to `cli.py`, `mcp_server.py`, the config schema or `connect/`. `track discover` and
  `track ai --budget` are NOT MCP-exposed; `track discover` can write a file, so it should not be
  added to the read-only MCP allow-list (the controller decides).
- New tests: `tests/test_track_estimate.py`, `tests/test_track_estimate_cli.py`,
  `tests/test_track_discover.py`, `tests/test_track_discover_cli.py`; fixture
  `tests/fixtures/track_discover/queries.csv`.
- `docs/track.md` extended (this task owns it): "Prompt discovery" section and the estimate
  additions.

## Reconciliation hints

- Other tasks that add a `track` subcommand (none planned) would also edit `runner.add_parsers`;
  keep the `discover` registration line next to the `ai` parser.
- `tests/test_track_estimate_cli.py` and `tests/test_track_discover_cli.py` import the `env`
  fixture from `tests/test_track_cli.py`; if that file is renamed the imports change.
