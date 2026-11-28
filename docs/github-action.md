# GitHub Action

OmniRank ships a composite GitHub Action at the root of this repository (`action.yml`).
It installs OmniRank from the action's own checkout, runs `omnirank sweep`, and writes a
SARIF 2.1.0 file and a JUnit XML file.

## Status, stated plainly

- It is **not published to the GitHub Marketplace**. Use it by repository reference, as below.
- The SARIF output has been checked structurally by this repository's tests. It has **not
  been verified on a real repository**: whether findings display correctly in the GitHub
  Security tab (code scanning) is untested, and cannot be tested from the development
  environment.
- OmniRank is not on PyPI; the action installs from source.

## Inputs and outputs

| Input | Required | Default | Meaning |
|---|---|---|---|
| `url` | yes | | Site root to sweep |
| `fail-on` | no | none | Space-separated gate ids; an error finding on one fails the step |
| `sarif` | no | `omnirank.sarif` | Where to write the SARIF report |
| `junit` | no | `omnirank.xml` | Where to write the JUnit XML report |
| `python-version` | no | `3.12` | Python used to run OmniRank |

Outputs: `sarif-path` and `junit-path`.

The action does not call `github/codeql-action/upload-sarif`: that step needs the
caller's `security-events: write` permission, so the calling workflow does it.

## Example workflow

```yaml
name: OmniRank
on:
  pull_request:
  push:
    branches: [main]

permissions:
  contents: read

jobs:
  sweep:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      security-events: write   # needed by upload-sarif
    steps:
      - id: sweep
        uses: bemoshiur/OmniRank@main
        with:
          url: https://example.com
          fail-on: h1 canonical
        continue-on-error: true   # still upload results when a gate fails

      - uses: github/codeql-action/upload-sarif@v3
        if: always()
        with:
          sarif_file: ${{ steps.sweep.outputs.sarif-path }}

      - uses: actions/upload-artifact@v4
        if: always()
        with:
          name: omnirank-junit
          path: ${{ steps.sweep.outputs.junit-path }}
```

Replace `@main` with a tag or commit SHA you trust. With `continue-on-error: true` the
job passes even when a gate fails; drop it (and use `if: always()` on the later steps)
if a failing gate should fail the job.

Private repositories need GitHub Advanced Security for code scanning; public ones do not.

## What the files contain

- **SARIF**: one run, driver `omnirank`, one rule per distinct finding id, one result per
  finding. `error`, `warning` and `info` map to SARIF `error`, `warning` and `note`. The
  page URL is the result's location.
- **JUnit**: one `testsuite` per layer, one `testcase` per gate that has findings, a
  `failure` for a gate with an error finding. A report lists findings, not passing gates,
  so gates that ran clean do not appear. Gates OmniRank could not evaluate appear as
  skipped test cases.

The same files are available from the CLI: `omnirank sweep URL --sarif out.sarif --junit out.xml`.
