# Integration notes: `reports` task (backlog 24 B10 + B11, 17 consulting CTA)

## (a) CHANGELOG `[Unreleased]` bullets

* Added `omnirank report`: a single-file HTML (no external assets, CSP, print-optimized),
  Markdown, Looker-Studio CSV or (when weasyprint/wkhtmltopdf is installed) PDF report from a
  sweep report, with per-layer readiness, the evidence legend, prioritized findings,
  before/after deltas and an honest limits section. `--white-label NAME` / `--no-branding`
  remove OmniRank branding only; findings and evidence are never altered.
* Added a consulting footer line ("Want us to implement it? → https://cal.com/ticonsys/meeting")
  to HTML and Markdown reports, on by default, off with `--no-cta` or config
  `report.cta: false`; never written to JSON, SARIF, JUnit or CSV.
* Added `omnirank monitor` and the `monitor/` composite Action (weekly cron example): compares
  the latest sweep with the previous one and, on a regression, builds an issue body and, only
  with `--send`, opens a GitHub issue / posts to a Slack webhook through the shared
  confirmation flow (dry run default, tokens from the environment only).
* Added `omnirank portfolio <dir|config>`: a local roll-up table (score per layer, new
  regressions) over many sites, sweeps run sequentially under site, time and sample caps.
* Config schema: new optional `report.cta` boolean.

## (b) README / ROADMAP / AGENTS.md text

README, features/commands section:

```
omnirank report [--format html|md|pdf|csv] [--white-label NAME|--no-branding] [--no-cta]
omnirank monitor [--github-issue] [--slack] [--send]      # weekly regression monitor
omnirank portfolio <dir|config> [--format table|json|csv]  # many sites, local only
```

README footer (consulting CTA, backlog item 17), plain text:

```
Want us to implement it? → https://cal.com/ticonsys/meeting
```

ROADMAP: mark B10 (reports and monitoring) and B11 (portfolio mode) done; the hosted
dashboard stays out of scope ("no hosted dashboard in v1").

AGENTS.md / CLAUDE.md / GEMINI.md: "`omnirank report`, `monitor` and `portfolio` live in
`scripts/py/omnirank/report_cmd/` (not `report.py`, which is the data model). Output text
from audited pages is untrusted: HTML-escape, code-span or formula-guard it. Notifications
are WRITES: use `connect/confirm.py`, dry run by default."

Docs added: `docs/report.md`, `docs/portfolio.md`, `docs/monitor.md`.

## (c) CLI registration summary

* `scripts/py/omnirank/cli.py`: two additive hunks: `add_report_parsers(sub)` at the end of
  `_build_parser`, and a dispatch branch `args.command in {"report", "monitor", "portfolio"}`
  calling `report_cmd.runner.run_command`.
* New package `scripts/py/omnirank/report_cmd/` (model, delta, render, files, pdf, notify,
  portfolio, runner). New `monitor/action.yml` and `monitor/weekly-workflow.example.yml`.
* Schemas: `report.cta` added to BOTH `schemas/omnirank.config.schema.json` and
  `scripts/py/omnirank/schemas/omnirank.config.schema.json` (kept byte-identical).
* MCP: nothing registered. `report` WRITES a file by default (only `--out -` writes
  nothing), so it is MCP-safe only if the MCP wrapper forces `--out -` and a non-pdf format.
  `portfolio` directory mode is read-only; `portfolio` with a config file runs network
  sweeps and writes history. `monitor` without `--send` is read-only; `monitor --send` must
  never be exposed.
* OPEN OWNER QUESTION (spec section 19 Q8): is the consulting CTA on by default? Default ON
  is the controller's ruling pending owner confirmation. Flip: set `CTA_DEFAULT_ON = False`
  in `report_cmd/render.py`; the README line is the controller's to add or not.
* Action pinning: `monitor/action.yml` uses `actions/cache@v4` (a major-version tag; the
  repo's ci.yml uses `actions/checkout@v7` and `actions/setup-python@v7`). UNVERIFIED: v4
  was not checked against the Actions marketplace from this offline environment, and no SHA
  is recorded. It is used only to carry `previous.json` between scheduled runs; if you
  prefer no extra action, drop the cache step and commit `previous.json` instead. Pin it by
  full SHA before relying on it. The example workflow uses a `<TAG-OR-SHA>` placeholder for
  this repo's own action, and `github-issue` defaults to `"false"` (explicit opt-in).
* Tests: `tests/test_report_cmd_{core,notify,portfolio,cli,monitor_action}.py` plus
  `tests/_report_cmd_support.py`.
