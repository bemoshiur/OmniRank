# Good first issues

These are open on GitHub with the `good first issue` label. Each states the files, what to
do and an acceptance check, and each was checked against the repository on 2026-11-29; the
repository moves, so re-check the files before you start. Read
[CONTRIBUTING.md](../.github/CONTRIBUTING.md) first.

| Issue | Task |
|---|---|
| [#37](https://github.com/bemoshiur/OmniRank/issues/37) | Wrap the over-long line in `tests/test_cli_aliases.py` |
| [#38](https://github.com/bemoshiur/OmniRank/issues/38) | Assert that the deprecation notice never appears on stdout |
| [#39](https://github.com/bemoshiur/OmniRank/issues/39) | Update the supported-versions table and scope text in `SECURITY.md` |
| [#40](https://github.com/bemoshiur/OmniRank/issues/40) | Replace stale "v0.1.1" statements in the docs |
| [#41](https://github.com/bemoshiur/OmniRank/issues/41) | Test that `sync-skills.py` refuses a symlinked mirror |
| [#42](https://github.com/bemoshiur/OmniRank/issues/42) | Make the packaged-schema test check the real file |
| [#43](https://github.com/bemoshiur/OmniRank/issues/43) | Lint `scripts/sync-skills.py` in CI and `make lint` |

Run the checks with `python -m pytest tests -q` and `python -m ruff check scripts/py`
(line length is 100, set in `scripts/py/pyproject.toml`). `tests/test_build_skill_zip.py`
can fail in a restricted sandbox because of temp-directory permissions; that is an
environment limit, not your change.

New ones are opened from the "Good first issue" template in
[`.github/ISSUE_TEMPLATE/`](../.github/ISSUE_TEMPLATE/good_first_issue.yml).
