# Integration notes: task `local` (B9 + B13)

## CHANGELOG `[Unreleased]` bullets
- `omnirank backlinks import FILE [--format auto|gsc|bing|ahrefs-wmt|csv]`: summarise a GSC / Bing / Ahrefs Webmaster Tools / generic link export (referring domains, top pages, anchors, rel counts, `[experimental]` anchor heuristics). No link index, no network. See `docs/backlinks.md`.
- `omnirank pack entity`: sameAs coverage vs on-site profile links, name/description consistency, manual presence checklist, TLD-grouped outreach starting list (`[correlational]`). See `docs/entity-pack.md`.
- `omnirank pack local`: NAP consistency (Bengali digits, phone forms), hours, LocalBusiness proposal via the schema gate (never Review/AggregateRating), review-markup safety, manual GBP checklist. See `docs/local-pack.md`.

## README / ROADMAP / AGENTS.md text
Add the three commands to the command list and the docs index (docs/README.md rows for backlinks.md, entity-pack.md, local-pack.md). ROADMAP: mark B9 and B13 shipped; BYOK Ahrefs/Semrush API import remains NOT built.

## CLI registration
`cli.py`: `add_local_parsers(sub, pack_sub)` (after the mcp parser) and dispatch for `backlinks` plus `entity`/`local` in the `pack` dict. Logic in `packs/{backlinks,entity,local,sitescan,textsafe}.py`; runner glue in `packs/runner.py`. No MCP allow-list change (controller decides).

## Notes
`tests/test_connect_review2.py::test_hostile_documents_finish_quickly` and a second timing test fail intermittently on the base commit under load (pre-existing, unrelated).
