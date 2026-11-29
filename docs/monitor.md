# Weekly monitor (`omnirank monitor` + the `monitor/` Action)

Compares the latest sweep with the previous one and, on a regression, prints an issue body or
(only when you ask) opens a GitHub issue and/or posts to a Slack incoming webhook.

> **NOT RUN on a real GitHub repository.** The command, the issue body, the confirmation
> flow and the Action's structure are covered by offline tests. The composite Action itself
> (cache restore, `gh`-less issue creation through the REST API, the Slack post) has not been
> run on GitHub or against Slack. Treat the first scheduled run as a trial and read its log.

## A regression is

* a finding that is new since the previous run with severity `error` or `warning` (an
  `info` finding is not one), or
* a drop of any layer's score.

Layers that have no earlier score are not compared. A first run has no baseline: it records
nothing and exits 0.

## Command

```bash
omnirank monitor --input .omnirank/reports --root .            # prints the issue body
omnirank monitor --github-issue                                # dry run: prints the request
omnirank monitor --github-issue --send                         # asks [y/N]
omnirank monitor --github-issue --slack --send --yes           # CI: confirmed in advance
omnirank monitor --issue-body out/issue.md                     # also write the body (in --root)
```

* Dry run is the default. `--send` sends; without `--yes` it asks, and on a non-terminal it
  refuses (exit 2). The exact request is printed first and every decision is appended to
  `.omnirank/connect-log.jsonl` (the same flow as `omnirank connect`).
* `GITHUB_TOKEN` (needs `issues: write`) and `GITHUB_REPOSITORY` (or `--repo owner/name`),
  `OMNIRANK_SLACK_WEBHOOK` come from the environment only. They are registered for
  redaction, never accepted as flags, never printed or logged.
* Hosts are pinned (`api.github.com`, `hooks.slack.com`), redirects are not followed and a
  POST is never retried (a retry could open a second issue).
* Nothing is sent when there is no regression. `--fail-on-regression` exits 1 on one.
* `--min-drop N` (default 1): a layer score must fall by at least N points to count as a
  regression by itself; a new error or warning finding always counts. The `overall` number
  is never treated as a layer.
* In directory mode the files used (`current=`, `previous=`) are printed to stderr. If the
  NEWEST report file is invalid, unreadable or a symlink out of the directory, `monitor`
  exits 2 and does not say "no regression"; `report` and `portfolio` warn loudly.
* `--repo` / the Slack webhook are validated before `--issue-body` writes anything.
* Text from audited pages is untrusted: in the issue body it sits in code spans (no
  `@mentions`, no HTML); in Slack it is entity-escaped (no `<!channel>`).

## The Action

`monitor/action.yml` is a composite action: install OmniRank, restore the previous result
from the Actions cache, sweep, compare, notify, and let the cache save the new result.
Copy `monitor/weekly-workflow.example.yml` to `.github/workflows/` of the repository you
want to watch:

```yaml
permissions:
  contents: read
  issues: write
jobs:
  monitor:
    runs-on: ubuntu-latest
    steps:
      - uses: bemoshiur/OmniRank/monitor@<TAG-OR-SHA>
        with:
          url: https://example.com
          github-issue: "true"        # explicit opt-in (the default is "false")
          slack-webhook: ${{ secrets.OMNIRANK_SLACK_WEBHOOK }}   # optional
```

Replace `<TAG-OR-SHA>` in `uses:` with a release tag or a full commit SHA of this
repository; do not follow a moving branch. The Action sends nothing unless you set
`github-issue: "true"` or pass `slack-webhook`.

Inputs reach the shell only through `env:` (never interpolated into the script), the webhook
is never passed as an argument, and the only permissions it needs are `contents: read` and
`issues: write`. The Actions cache is the history: if it is evicted, the next run is a new
baseline. For a durable history, commit `.omnirank/monitor/previous.json` yourself instead.
