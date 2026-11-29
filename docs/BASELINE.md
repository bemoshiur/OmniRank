# Baseline: OmniRank v0.4.0

Measured 2026-11-28 (`date -u +%F`). Tool version from `omnirank --version`: `omnirank 0.4.0`.
Environment: macOS sandbox, Python 3.14.7, venv at `/tmp/claude-501/venv` (editable install of `scripts/py[dev]`).

Scores from 0.3.0 and 0.4.0 are not comparable (CHANGELOG, v0.4.0 "Changed": gate weighting was rebalanced).

Note (crawler-policy / llms.txt [experimental] (not a ranking or citation lever) reframing, CHANGELOG [Unreleased]): the `geo` figures printed below (for example `geo 47`) predate that change. A missing `llms.txt`, `llms-full.txt` or `robots.txt` no longer costs `geo` points, so the same sites now score higher on `geo`; a missing `facts.json` costs the same 13 points as before.

## Commands and measured results

### 1. Tests

```
/tmp/claude-501/venv/bin/python -m pytest tests -q
```

Result: `1 failed, 770 passed in 5.54s`.

The one failure is `tests/test_build_skill_zip.py::test_build_produces_a_usable_zip`. Reproduced directly:

```
bash scripts/build-skill-zip.sh
```

```
mktemp: mkdtemp failed on /var/folders/q5/.../T/tmp.XXXXXXXXXX: Operation not permitted
```

The script's `mktemp` writes under `/var/folders`, which the measuring sandbox forbids; setting `TMPDIR` to a writable directory did not change that. This is an environment restriction, not a demonstrated code defect, but the test was NOT observed passing, so the honest baseline is 770 passed / 1 failed.

### 2. Lint

```
/tmp/claude-501/venv/bin/ruff check scripts/py
```

Result: `All checks passed!`

### 3. Audit of a local site: NOT MEASURED

Intended: serve `scripts/fixtures/demo-site` with
`python3 -m http.server 8765 --bind 127.0.0.1` and audit it.

The server could not start:

```
PermissionError: [Errno 1] Operation not permitted
```

(raised by `self.socket.bind(self.server_address)`). The sandbox denies binding local ports, and the restriction was not bypassed.

The audit command was still run, with nothing listening on the port:

```
/tmp/claude-501/venv/bin/python -m omnirank.cli audit http://127.0.0.1:8765 --out "$TMPDIR/baseline.json"
```

It printed `overall 71/100  geo 47  seo 96`, `1 URLs checked · 6 findings in 6 groups`, with `seo.page.unreachable` among the errors and 8 gates not evaluated. **These numbers describe an unreachable URL, not the demo site, and must not be used as a baseline score.** No score for the demo site exists yet.

## Not measured

- Audit score of the demo-site fixture (local port binding denied; see above).
- Any `fix`/`prescribe`/`sweep` output (they depend on a reachable audit target).
- `tests/test_build_skill_zip.py` passing state (blocked by sandbox `mktemp` restriction).
- Timing is single-run, not averaged; the `5.54s` figure is indicative only.
