# Contributing to OmniRank

Thanks for helping. This page covers how to set up, how changes are tested, and the rules a
pull request has to keep. How decisions are made is in [GOVERNANCE.md](../GOVERNANCE.md);
what is planned is in [ROADMAP.md](../ROADMAP.md) (a plan, not a promise).

## Before you start

- Open an issue first for anything beyond a typo or a small doc fix. For a new framework
  adapter, use the **Adapter request** template so the surface is agreed before code.
- Starter tasks are open issues labelled `good first issue`; the list is in [docs/good-first-issues.md](../docs/good-first-issues.md).
- Only document what exists. The skills in the README's Roadmap table (`aeo-onpage`,
  `indexing`, `offsite-entity`, `measure`, `smm-content`, `smm-publish`) are planned, not
  present; do not write docs, issues or release notes implying they ship.
- Read [docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md) for where things live.

## Development setup

```bash
git clone https://github.com/bemoshiur/OmniRank.git && cd OmniRank
python3 -m venv .venv && source .venv/bin/activate
make install                  # editable install of scripts/py with the dev extras
```

Optional, only if you touch the Node GEO generator:

```bash
cd scripts/node && pnpm install && pnpm vitest run
```

## Tests and checks

Run these before opening a pull request; CI runs the same ones.

```bash
python -m pytest tests                         # full suite
python -m ruff check scripts/py                # lint
python scripts/sync-skills.py --check          # skill mirrors match .agents/skills/
python scripts/build-site.py --check           # generated parts of docs/site are fresh
PYTHONPATH=scripts/py python scripts/capture-terminal.py --check   # README captures are fresh
python scripts/render-terminal-svg.py --check          # static terminal SVGs
python scripts/render-terminal-animation.py --check    # animated README demos
```

If you change CLI output, re-run `capture-terminal.py` and both renderers without `--check`
and commit the regenerated files. Never edit a capture or a rendered SVG by hand: the
README promises that every screenshot replays real output.

### Test first

Test-driven, please: write a failing test, then the implementation. A gate that has never
failed has never been proven to work. Bug fixes start with a test that reproduces the bug.

- Tests must not touch the live network. Use `respx` (or `httpx.MockTransport`) and local
  HTML fixtures under `tests/fixtures/`.
- Connector tests use mocked responses. Say so in docs: "tested against mocks only" until a
  real-account run has actually happened.

## Non-negotiables

These are not style preferences. A pull request that breaks one will not be merged.

1. **Never fabricate data.** No invented statistics, ratings, reviews, testimonials,
   search volumes, user counts or contributors, in code, fixtures shown to users, docs or
   marketing copy. `facts.statistics` carries only entries marked published. An
   `AggregateRating` without a real `ratingCount` is an error, not a warning.
2. **Never claim an unevaluated gate passed.** An unreachable URL is an error finding. A
   layer whose gates did not run is absent from the score map, not scored 100.
3. **Dry run by default; confirm every write or spend.** New commands that write files,
   call a write API or spend money must default to a dry run, print the exact action, and
   require `y/N` (or `--yes`), refusing a non-interactive stdin without it.
4. **Secrets are `env:` pointers only.** A literal secret must fail schema validation; a
   secret is never printed or logged. A missing credential fails loudly: a skipped
   submission and a successful one must not look the same in logs.
5. **Guard egress.** Anything that fetches a user-supplied URL goes through
   `omnirank/netguard.py` (no private, loopback or metadata addresses unless
   `--allow-private-network`).
6. **No promised outcome.** Docs and output never promise rankings, traffic or AI citations.
   `llms.txt` and `llms-full.txt` are always described as [experimental] and not a ranking
   or citation lever (`tests/test_llms_wording.py` enforces this).
7. **Evidence tags are honest.** `[correlational]` and `[experimental]` findings are never
   presented as causes.
8. **Finding ids are permanent.** `<layer>.<gate>.<condition>`. Renaming a released id
   breaks every consumer that joins on it.

## Skills and agent files

Edit skills only in `.agents/skills/`, then run `python scripts/sync-skills.py` to mirror
them. `AGENTS.md` is the source for `CLAUDE.md` and `GEMINI.md`.

## Commits and pull requests

- Conventional-commit prefixes (`feat:`, `fix:`, `docs:`, `test:`, `chore:`, `ci:`). Keep
  commits small and scoped.
- Fill in the pull request template, including what was verified and what was not.
- Update [CHANGELOG.md](../CHANGELOG.md) under "Unreleased" for user-visible changes.

## Security

Report vulnerabilities privately, as described in [SECURITY.md](SECURITY.md). Do not open a
public issue for them.
