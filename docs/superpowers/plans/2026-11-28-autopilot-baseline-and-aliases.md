# Autopilot baseline + command aliases — Implementation Plan

**Spec:** `/Users/smmoshiurrahman/Downloads/Projects/OmniRank/OMNIRANK_MEGA_PLAN.md` — backlog items 0 and 1 (sections 1, 4, 17, 18, 19). The spec is the authority.

**Goal:** Record an honest baseline of the v0.4.0 tool (item 0), then add the Sweep/Prescribe command names as aliases of `audit`/`fix` without breaking either old name (item 1).

**Architecture:** Python package at `scripts/py/omnirank` (argparse CLI in `cli.py`, tests in `tests/`, run from repo root with `python3 -m pytest tests`). No new dependencies.

## Global Constraints

- Never fabricate: BASELINE.md may contain only numbers actually measured in this run, with the command that produced each.
- `omnirank audit` and `omnirank fix` keep working with identical behaviour, output and exit codes (spec item 1: "old commands still work"). Existing tests must pass unmodified unless a task says otherwise.
- `sweep` is `audit` under a new name; `prescribe` is `fix` under a new name. They accept exactly the same arguments and return the same exit codes.
- Do NOT add `apply`, `autopilot`, `connect`, `track`, `verify`, or any other command: those do not exist yet and stubs would misrepresent the tool (they belong to later backlog items).
- `fix --write` stays unavailable (exit 2, unchanged message) — also via `prescribe --write`.
- ruff clean: `python3 -m ruff check scripts/py` (line length 100).
- No network calls in tests (existing suite uses respx).
- Commit on branch `feat/autopilot-aliases`; do not push.

---

### Task 1: Baseline (backlog item 0)

**Files:** Create `docs/BASELINE.md`.

Steps:
1. Create a venv outside the tracked tree (`python3 -m venv "$TMPDIR/venv"`), `make install` equivalent (`pip install -e "scripts/py[dev]"`). If pip/network is unavailable, report BLOCKED with the exact error.
2. Run `python3 -m pytest tests -q` and `python3 -m ruff check scripts/py`; record pass/fail counts and the date.
3. Run the existing tool on something real and local: serve a fixture or the repo's `docs`/sample site with `python3 -m http.server` bound to 127.0.0.1 on a free port (find a suitable HTML fixture under `tests/fixtures` or `scripts/fixtures`), run `python3 -m omnirank.cli audit http://127.0.0.1:<port> --out "$TMPDIR/baseline.json"`, record the score summary lines printed. Stop the server afterwards. If the audit cannot run locally, say so in the file rather than guessing.
4. Write `docs/BASELINE.md` with: tool version (from `omnirank --version`), date (`date -u +%F`), each command run verbatim, its measured result, and a short "Not measured" list (anything skipped and why). State that scores from 0.3.0 and 0.4.0 are not comparable (per CHANGELOG).
5. Commit: `docs: record v0.4.0 baseline (autopilot backlog item 0)`.

Done when: BASELINE.md committed; every number in it traceable to a command shown in it.

### Task 2: `sweep` and `prescribe` aliases (backlog item 1, code)

**Files:** Modify `scripts/py/omnirank/cli.py`; add tests to `tests/test_cli.py` (or a new `tests/test_cli_aliases.py`).

Requirements:
1. `omnirank sweep ...` behaves exactly as `omnirank audit ...`; `omnirank prescribe ...` exactly as `omnirank fix ...`. Implement with argparse `aliases=[...]` or by registering the same arguments under both names — but `args.command` must be normalised so the existing dispatch logic (`audit`/`geo`/`fix`) is used once, not duplicated. `sweep`/`prescribe` are the primary (documented) names; `audit`/`fix` remain as aliases.
2. Help text: `omnirank --help` lists `sweep` and `prescribe` with their descriptions, and marks `audit`/`fix` as deprecated aliases (wording: `Deprecated alias of "sweep"` / `Deprecated alias of "prescribe"`). Subparser help for sweep must keep the original audit help text.
3. When invoked as `audit` or `fix`, print exactly one line to **stderr**: `omnirank: "audit" is now "sweep"; the old name still works for one more release.` (and likewise `"fix" is now "prescribe"`), before any other output. Stdout and exit code are unchanged. Not printed for `sweep`/`prescribe`.
4. `prescribe --write` returns exit 2 with the same `WRITE_UNAVAILABLE` message as `fix --write`.
5. Tests (no network): sweep and audit give identical stdout and exit code against the same respx-mocked site (reuse the helpers/fixtures existing audit tests use); prescribe and fix give identical stdout/exit code; deprecation line appears on stderr for audit/fix and not for sweep/prescribe; `prescribe --write` → 2; `--help` mentions both new names; an unknown command still errors.
6. Full suite and ruff pass. Existing tests unmodified (if one asserts stderr emptiness for `audit`/`fix`, adjust only that assertion and say so in the report).
7. Commit: `feat(cli): add sweep and prescribe as the primary names for audit and fix`.

### Task 3: Docs for the new names (backlog item 1, docs)

**Files:** Modify `README.md`, `CHANGELOG.md` (under `[Unreleased]`), and the docs pages that name the commands (`docs/*.md`, `skills/**/SKILL.md`) — only where they show command usage.

Requirements:
1. CHANGELOG `[Unreleased]` → `### Added`: `sweep`/`prescribe`; `### Deprecated`: `audit`/`fix` aliases (kept for one more release, stderr notice).
2. Switch usage examples to `omnirank sweep` / `omnirank prescribe`, and add one short note per doc that `audit`/`fix` still work. Do NOT change recorded real-output captures (README output block, demo GIF) or anything that would claim a command output the tool did not produce; keep captured output blocks as-is and, where a captured block shows `omnirank audit`, leave the command text matching the capture.
3. `tests/test_docs.py` currently asserts that some docs contain `omnirank fix`; keep the suite green — if an assertion needs the new name, update it minimally and state it in the report.
4. Do not mention commands that do not exist yet.
5. Commit: `docs: introduce sweep and prescribe, deprecate audit and fix aliases`.
