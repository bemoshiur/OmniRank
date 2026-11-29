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
* `allowPrivate` (optional, default false): the sweep runs from your machine, so it is
  kept off local and internal hosts in two layers.
  1. When the file is loaded, and again before each sweep for the URL actually swept (a
     per-site `config` file's `site.url` can differ from `url`), a host that is
     `localhost`, an `.internal`/`.local`/`.localhost` name or a private, loopback,
     link-local (including the cloud metadata address), shared or reserved IP literal
     (decimal, hex and short forms included) is refused.
  2. Every request of the sweep (start page, `sitemap.xml`, child sitemaps and every page
     URL a sitemap lists, on any host) goes through the same egress guard as
     `omnirank crawl` and `omnirank mcp`: the host must resolve, and only to public
     addresses; the address actually connected to is checked again (DNS rebinding); a
     redirect target a gate fetches gets the same check; environment proxies are not
     used. A refused request is never sent; a refused page shows up as unreachable.

  Set `"allowPrivate": true` on a site only when you really mean to sweep a local or
  internal host; it switches off both layers for that site, including for any other host
  its sitemap lists. Residual limit: sitemap URLs are not restricted to the site's own
  host, so a sitemap can still point the sweep at any other public host.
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

`--min-drop N` (default 1) sets how many points a layer must lose to count as a regression by
itself. In directory mode a site whose newest report is unusable shows `error` (it is not
compared against an older run), and one broken folder never stops the roll-up.

`--fail-on-regression` exits 1 if any site regressed or broke its policy; otherwise a
completed roll-up exits 0. Unusable input exits 2.

## Not done

No hosted dashboard, no scheduling (use the [weekly monitor](monitor.md) or cron), no parallel
sweeps, no merging of reports across sites.
