# Autopilot slice 2: packaging, agent files, community files, CI Action — Implementation Plan

**Spec:** `/Users/smmoshiurrahman/Downloads/Projects/OmniRank/OMNIRANK_MEGA_PLAN.md` — backlog items 2, 3, 4, 5 (sections 3, 4, 14, 15, 16, 17, 18). The spec is the authority; where it describes a feature the repo cannot do yet, the task says what to do instead.

**Goal:** make the v0.4.x tool installable and discoverable (packaging metadata), give every agent the same instructions (AGENTS.md + mirrored skills), fill the remaining community-health gaps, and ship SARIF/JUnit output plus a composite GitHub Action.

**Architecture:** Python package in `scripts/py/omnirank` (pyproject at `scripts/py/pyproject.toml`). CLI primary commands are `sweep` and `prescribe` (`audit`/`fix` are deprecated aliases; both are unreleased on top of v0.4.0). Tests in `tests/`, run with `/tmp/claude-501/venv/bin/python -m pytest tests -q`; lint with `/tmp/claude-501/venv/bin/ruff check scripts/py`. Known env failure to ignore and mention: `tests/test_build_skill_zip.py` (sandbox temp-dir denial).

## Global Constraints

- Never fabricate: no invented stars, downloads, PyPI pages, scores, issue links or URLs. Do not claim the package is published on PyPI/npm; it is not. Install instructions must be true today (from git/source).
- Only commands that exist may be documented: `sweep`, `prescribe`, `geo` (and deprecated `audit`, `fix`). Do NOT add or document `apply`, `autopilot`, `connect`, `track`, `verify`, `doctor`, `mcp`, `undo`. `prescribe --write` stays unavailable (exit 2).
- `audit`/`fix`/`sweep`/`prescribe` stdout, stderr notice and exit codes must not change except where a task adds a new opt-in flag.
- Never touch the maintainer's own `.claude/skills/linkedin-post/` skill.
- No secrets, no network in tests, no new runtime dependencies (stdlib only for new code).
- Existing tests keep passing; ruff clean (line length 100). Do not push. Commit on branch `feat/autopilot-aliases`. Each task = one commit.

---

### Task 1: Packaging metadata and install truth (backlog item 2)

**Files:** Modify `scripts/py/pyproject.toml`, `scripts/py/omnirank/__init__.py` only if needed, `README.md`, `docs/getting-started.md`; add `tests/test_packaging.py`; add `scripts/py/README.md` if setuptools needs a readme file there.

Requirements:
1. `pyproject.toml` `[project]` gains: `readme`, `keywords` (from spec section 14: seo, aeo, geo, schema-org, json-ld, llms-txt, claude-code, agent-skills, structured-data, technical-seo), `classifiers` (Development Status :: 3 - Alpha, Environment :: Console, Intended Audience :: Developers, License :: OSI Approved :: MIT License, Programming Language :: Python :: 3.11/3.12/3.13, Topic :: Internet :: WWW/HTTP :: Indexing/Search), `[project.urls]` (Homepage, Repository, Issues, Changelog pointing to github.com/bemoshiur/OmniRank paths), `license` stays MIT. Description updated to: `Open-source SEO, AEO and GEO CLI: sweep a site, preview fixes, generate llms.txt and facts.json.` The package must ship the JSON schemas/templates it reads at runtime if any (check `omnirank` for files read via package paths and make sure `package-data` includes them; add a test proving a built wheel contains them if you can build one, otherwise assert the config).
2. One version source of truth check: a test asserts `pyproject.toml` version == `omnirank.__version__` == `.claude-plugin/plugin.json` version == `CITATION.cff` version (read CITATION.cff with plain text parsing; if CITATION.cff has no version line, assert only the other three and say so). Do not bump the version.
3. Build check: run `/tmp/claude-501/venv/bin/pip wheel scripts/py --no-deps --no-build-isolation -w "$TMPDIR/wheel"` (network is unavailable for build isolation). If it works, inspect the wheel (zipfile) for `omnirank/*.py`, entry point `omnirank = omnirank.cli:main`, and the metadata fields; if setuptools/wheel are missing from the venv or the build is blocked, say so in the report — do not install anything with the sandbox disabled.
4. README + docs/getting-started.md: add a truthful "Install" section: from git today (`pip install "git+https://github.com/bemoshiur/OmniRank.git#subdirectory=scripts/py"` and `uvx --from "git+https://github.com/bemoshiur/OmniRank.git#subdirectory=scripts/py" omnirank sweep https://example.com`), source install as it exists now, and a clearly labelled "PyPI: not published yet" line. Do not state `uvx omnirank` works. Keep rename notes intact.
5. Commit: `build: complete package metadata and document truthful install paths`.

### Task 2: Agent files and canonical skills with sync (backlog item 3)

**Files:** Create `AGENTS.md`, `CLAUDE.md`, `GEMINI.md` (repo root), `.agents/skills/audit/**` and `.agents/skills/geo-artifacts/**` (canonical copies of today's `skills/audit` and `skills/geo-artifacts`), `scripts/sync-skills.py`, `tests/test_sync_skills.py`; modify `.github/workflows/ci.yml` (add a drift-check step), `README.md` (one short "For agents" paragraph), `docs/claude-code-setup.md` if it lists skill paths.

Requirements:
1. Canonical source = `.agents/skills/<name>/`. Skill names stay `audit` and `geo-artifacts` (do not rename; the Claude Code plugin manifest points at `./skills/`). Mirrors generated by `scripts/sync-skills.py`: `skills/` (plugin path, must stay byte-identical to canonical), `.claude/skills/<name>`, `.codex/skills/<name>`, `.gemini/skills/<name>`, `.github/skills/<name>`. The script only manages directories named in the canonical set, never deletes or edits any other skill (e.g. `.claude/skills/linkedin-post`). Modes: default writes mirrors; `--check` writes nothing, prints each drifted path and exits 1 on drift, 0 when clean. Stdlib only, deterministic, relative-path-safe, refuses to run outside the repo root.
2. Add a generated-file header note ONLY where a format allows it without changing SKILL.md bytes (otherwise none; mirrors stay byte-identical). Put the "generated, do not hand-edit" statement in `AGENTS.md` and in the script's docstring.
3. `AGENTS.md` (short, < 60 lines) follows spec section 15 but only with real commands: check `omnirank --version`; if missing, install from git (see README Install section); `omnirank sweep .`-style usage is for URLs/config (`omnirank sweep <url>` or `--config`), show the summary; `omnirank prescribe <url> --root .` to preview diffs; never apply changes silently (there is no apply yet — say writing is not implemented and the agent must show diffs to the user); never handle secrets in chat; evidence rules (never fabricate, no guaranteed rankings or AI citations). `CLAUDE.md` and `GEMINI.md` are byte-identical pointers/copies generated by the same script (add them to the script's managed set and `--check`). Skill `description` frontmatter should already contain trigger phrases; only add trigger words (SEO, AEO, GEO, schema.org, JSON-LD, sitemap, robots, llms.txt, hreflang) if missing, and say what you changed.
4. Tests: `--check` is clean on the committed tree; a drift in a mirror makes `--check` exit 1 naming the path; the script leaves `.claude/skills/linkedin-post` untouched (byte-compare before/after in a temp copy); mirror dirs equal canonical. Use `tmp_path` copies of a minimal fixture tree, not the real repo, for the mutating tests.
5. CI: add a step `python scripts/sync-skills.py --check` to the existing lint/test job (read ci.yml first and place it correctly).
6. Run the script to generate everything, commit canonical + mirrors together. Commit: `feat: add AGENTS.md, canonical .agents/skills and a mirror sync script with drift check`.

### Task 3: Community-health gaps (backlog item 4)

**Files:** Create `GOVERNANCE.md`, `ROADMAP.md`, `.github/labels.yml`, `docs/good-first-issues.md`; modify `tests/test_community_health.py` (extend, keep existing tests), `README.md` (link only if a contributing section exists).

Requirements:
1. First inventory what already exists under `.github/` (CONTRIBUTING, CODE_OF_CONDUCT, SECURITY, SUPPORT, PULL_REQUEST_TEMPLATE, issue forms, CODEOWNERS, dependabot) and do not duplicate it. Spec section 3 lists root-level community files; the repo keeps them under `.github/`, which GitHub honours — keep that, do not move files.
2. `GOVERNANCE.md`: maintainer (S M Moshiur Rahman, TICON System Limited as already stated in repo files), decision process (maintainer decides; changes via PR), evidence rule (no unsourced claims), how to become a maintainer, contact via the address already in SECURITY.md. Do not invent committees, funding or contributor counts.
3. `ROADMAP.md`: derived from the mega-plan backlog, honest status per item (done / in progress / planned) using only what git history proves: items 0-1 partial, 2-5 this slice; everything else "planned". Include the evidence-tag vocabulary and the no-guarantee statement. No dates beyond what already exists.
4. `.github/labels.yml`: a label set (name, color, description) covering bug, enhancement, good first issue, help wanted, documentation, adapter, schema, aeo, connectors, ci, security, breaking, wontfix, question — valid YAML.
5. `docs/good-first-issues.md`: exactly 10 small, concrete, verifiable starter tasks grounded in the repo (e.g. real gaps visible in the parked list: a test asserting the deprecation notice never appears on stdout; wrapping an over-long test line; adding a missing rename note; etc. — verify each against the files before listing). Each: title, files, acceptance check. State plainly these are drafts: creating GitHub issues needs the maintainer's authenticated `gh`.
6. Tests: new files exist and are non-trivial; labels.yml parses (importorskip yaml) and has unique names; good-first-issues has 10 entries; GOVERNANCE/ROADMAP contain no "guarantee" promises (assert the no-guarantee statement is present in ROADMAP).
7. Commit: `docs: add governance, roadmap, label set and starter-issue drafts`.

### Task 4: SARIF and JUnit output plus composite GitHub Action (backlog item 5)

**Files:** Create `scripts/py/omnirank/formats.py`, `action.yml` (repo root), `docs/github-action.md`, `tests/test_formats.py`, `tests/test_action_yml.py`; modify `scripts/py/omnirank/cli.py` (new opt-in flags on `sweep` only, shared with the deprecated `audit` subparser), `docs/ci-integration.md`, `CHANGELOG.md` ([Unreleased] Added), `README.md` (short Action section).

Requirements:
1. `formats.py` (stdlib only): `to_sarif(report_dict) -> dict` (SARIF 2.1.0: one `run`, `tool.driver.name = "omnirank"`, version from `__version__`, a `rules` entry per distinct finding id, a `result` per finding with `ruleId`, `level` mapped from the report's severity (error/warning/note), `message.text` from the finding's observed/expected/fix, and a `locations[0].physicalLocation.artifactLocation.uri` using the finding's URL when present; findings with no location still emit a result) and `to_junit(report_dict) -> str` (XML via `xml.etree.ElementTree`: one `testsuite` per layer, one `testcase` per gate, `failure` element for each failing gate with the message; escaping must be correct). Read the real report structure from `scripts/py/omnirank/report.py` first; build only from fields that exist; never invent data.
2. CLI: `sweep --sarif PATH` and `sweep --junit PATH` write those files after the normal report (stdout, stderr notice and exit codes unchanged; flags absent => behaviour identical to today). Create parent dirs. The deprecated `audit` accepts them too (same parser helper).
3. Tests (no network; reuse respx helpers): SARIF validates structurally (required keys, version string, ruleIds unique in rules, every result ruleId has a rule); JUnit parses with ElementTree, counts match gates/failures, special characters (`<`, `&`, quotes, Bengali text) are escaped/round-trip; CLI writes both files and exit code/stdout are identical to a run without the flags.
4. `action.yml`: composite action named `OmniRank Sweep`, inputs `url` (required), `fail-on` (optional, space-separated gate ids), `sarif` (default `omnirank.sarif`), `junit` (default `omnirank.xml`), `python-version` (default 3.12); steps: setup-python, `pip install` from the action's own checkout path (`${{ github.action_path }}/scripts/py`), run `omnirank sweep` with those flags, expose `sarif-path` and `junit-path` outputs. Do not call `upload-sarif` inside the composite action (it needs the caller's `security-events: write`); `docs/github-action.md` shows the caller workflow using `github/codeql-action/upload-sarif` with the right `permissions`. Pin every third-party action to a major tag already used in `.github/workflows/ci.yml` (e.g. `actions/setup-python@v7`) — do not invent tags. Test (`tests/test_action_yml.py`): parse with yaml (importorskip), assert name/inputs/outputs/`runs.using == composite`, every step has `shell` where required.
5. Docs: `docs/github-action.md` + short pointers; CHANGELOG `### Added`. State plainly that Marketplace publishing is not done and that the SARIF display in the Security tab has not been verified on a real repository (it cannot be from here).
6. Commit: `feat: add SARIF and JUnit output and a composite GitHub Action`.
