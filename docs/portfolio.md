# `omnirank portfolio`

A roll-up table for many sites (an agency, or a company with several properties). Local only:
no hosted dashboard, no account, nothing is uploaded.

```bash
omnirank portfolio portfolio.json                 # sweeps each site, prints the table
omnirank portfolio portfolio.json --format json   # or csv
omnirank portfolio ./clients                      # offline: reads reports already on disk
```

## Config

```json
{
  "sites": [
    {"name": "Acme", "url": "https://acme.example"},
    {"name": "Globex", "url": "https://globex.example",
     "config": "globex/omnirank.config.json",
     "policy": {"failOn": ["sitemap-health"]}}
  ]
}
```

* `name` (unique, 1 to 80 printable characters) and `url` (`http(s)://host[/path]`, no
  credentials) are required.
* `config` (optional) is a per-site `omnirank.config.json`, a relative path inside the
  portfolio file's directory.
* `policy.failOn` (optional) lists gate ids; a site with an error finding on one of them is
  marked `(policy)` in the table.
* `root` (optional) is recorded as a label in the JSON output only.

## How it runs

Sites are swept one after another, never in parallel, under caps: at most 50 sites in the
file, `--max-sites` (default 25) swept per run, `--max-seconds` (default 1800) in total and
`--sample-size` (default 100, ceiling 200) pages per site. A site that was not reached
because a cap was hit is `skipped`, never shown as passing. A site whose sweep failed is
`error` (message redacted) and the roll-up continues.

Each site's result is kept in `.omnirank/portfolio/` next to the config (`--root` to
change); the next run compares against it, so `NEW REGR` counts new error and warning
findings since then. The first run has no baseline and says so. In directory mode every
sub-directory is a site and its two newest reports are compared.

`--fail-on-regression` exits 1 if any site regressed or broke its policy; otherwise a
completed roll-up exits 0. Unusable input exits 2.

## Not done

No hosted dashboard, no scheduling (use the [weekly monitor](monitor.md) or cron), no parallel
sweeps, no merging of reports across sites.
