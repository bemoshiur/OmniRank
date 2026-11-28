# Good first issue drafts

These ten tasks are **drafts**. They are not GitHub issues yet: creating them needs the
maintainer's authenticated `gh` (or the web UI), and no issue links exist. Each was checked
against the files named in it when this page was written; re-check before starting, the
repository moves. Apply the `good first issue` label from [`.github/labels.yml`](../.github/labels.yml)
when they are created. Read [CONTRIBUTING.md](../.github/CONTRIBUTING.md) first.

Run the checks with `python -m pytest tests -q` and `python -m ruff check scripts/py`
(line length is 100, set in `scripts/py/pyproject.toml`). `tests/test_build_skill_zip.py`
can fail in a restricted sandbox because of temp-directory permissions; that is an
environment limit, not your change.

### 1. Wrap the over-long line in `tests/test_cli_aliases.py`

- **Files:** `tests/test_cli_aliases.py` (line 32, 111 characters, the
  `respx.get(f"{SITE}/").mock(...)` call in `test_sweep_matches_audit_on_a_failing_site`)
- **Acceptance check:** no line in the file is longer than 100 characters
  (`awk 'length>100' tests/test_cli_aliases.py` prints nothing); the test still passes.

### 2. Wrap the over-long test name in `tests/test_geo_artifacts.py`

- **Files:** `tests/test_geo_artifacts.py` (line 18, 103 characters, the
  `test_geo_command_without_config_prints_the_no_licence_notice_and_grants_nothing`
  definition)
- **Acceptance check:** no line in the file is longer than 100 characters; the test is
  collected under the same name or a shorter accurate one, and passes.

### 3. Assert the deprecation notice never appears on stdout

- **Files:** `tests/test_cli_aliases.py` (the existing tests check stderr only), and the
  notice text in `scripts/py/omnirank/cli.py` (`DEPRECATED_ALIASES`)
- **Acceptance check:** a new test runs `audit` and `fix` and asserts the deprecation
  sentence is absent from captured stdout; it fails if the notice is moved to stdout.

### 4. Bring the supported-versions table in SECURITY.md up to date

- **Files:** `.github/SECURITY.md` ("Supported versions" lists only `0.1.x`; its scope
  paragraph says "v0.1.0 ships only the `audit` and `geo-artifacts` skills"),
  `scripts/py/pyproject.toml` (version `0.4.0`)
- **Acceptance check:** a pull request that proposes a table matching the current version
  line for the maintainer to approve (supported versions are the maintainer's decision),
  and a scope paragraph that does not state anything the code contradicts. A test or grep
  shows no remaining "v0.1.0 ships only" sentence.

### 5. Replace stale "v0.1.1" statements in the docs

- **Files:** `docs/ci-integration.md` (line 11, "not published to PyPI as of v0.1.1"),
  `docs/claude-code-setup.md` (line 136, "not present in v0.1.1")
- **Acceptance check:** each sentence is re-verified against the current package
  (`omnirank.__version__` is `0.4.0`) and either corrected or reworded without a version
  number; no new claim is added that you did not run yourself.

### 6. Reconcile the README roadmap table with what v0.4.0 shipped

- **Files:** `README.md` ("Roadmap" section: the table gives `offsite-entity` a "v0.4"
  target, but the package is already 0.4.0 and that skill is not present; only the
  `aeo-onpage` slip is explained below the table)
- **Acceptance check:** the note under the table covers every row whose target version is
  at or below the current version, states plainly that these have not shipped, and the
  repository tests (`tests/test_docs.py`, `tests/test_repo_docs.py`) still pass.

### 7. Merge the two install paragraphs in the README "Install" section

- **Files:** `README.md` (lines 50-75: the git/`uvx` install block, then a second paragraph
  that repeats "not published to PyPI, npm or a container registry")
- **Acceptance check:** the section states the not-on-PyPI fact once, keeps every command
  that is currently shown, and each command still works as written.

### 8. Test that `sync-skills.py` refuses a symlinked mirror

- **Files:** `scripts/sync-skills.py` (`write()` refuses a symlinked destination),
  `tests/test_sync_skills.py` (no test mentions `symlink`)
- **Acceptance check:** a new test makes a mirror skill directory a symlink in a temporary
  fixture, runs the script, and asserts a non-zero exit with the "refusing to replace
  symlink" message and that the symlink target is untouched.

### 9. Make the packaged-schema test check the real file

- **Files:** `tests/test_packaging.py` (`test_package_data_includes_schemas` only asserts
  that the string `"schemas/*.json"` is in `pyproject.toml`)
- **Acceptance check:** the test also resolves that glob against
  `scripts/py/omnirank/` and asserts it matches `omnirank.config.schema.json`, so renaming
  the file or the directory makes the test fail.

### 10. Lint `scripts/sync-skills.py` in CI and `make lint`

- **Files:** `.github/workflows/ci.yml` (line 32 runs `ruff check scripts/py`),
  `Makefile` (`lint` target, same scope); `scripts/sync-skills.py` currently passes
  `ruff check` with no findings
- **Acceptance check:** both places also lint `scripts/sync-skills.py`; `make lint` and
  the CI command exit 0 locally. Do not widen the scope to `tests/`, which has existing
  findings.
