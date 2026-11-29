# State of GEO: methodology

Status: **dataset not yet collected.** No site has been swept for this benchmark. This page
fixes the method before any data exists, so the method cannot be bent to fit the results.
Evidence tags follow the project's scheme (standard, guideline, correlational,
experimental). The scores come from OmniRank's checks; they are readiness signals, not
rankings, and the benchmark makes no claim that a score causes a rank or an AI citation.

## Question

What fraction of participating sites have each finding that OmniRank's `sweep` reports, and
how are the layer scores distributed? It describes participants. It does not describe "the
web".

## Sampling frame

The frame is **site owners who volunteer**. The call for sites is published in the places
named in the [launch checklist](../launch-checklist.md); that list is part of the method
and is recorded in the manifest's `frame` text when data is collected. It is not a random
sample of any population, so no confidence interval or margin of error is published, and
none may be derived from it.

## Opt-in

- A site is swept for this dataset only after its owner agrees in writing (an issue, a
  pull request to the manifest, or an email kept by the maintainer).
- Each report is listed in `manifest.json` with `optIn: true`. A report without an opt-in is
  excluded and counted in the summary (`no-opt-in`).
- **Hostnames are published only with explicit permission** (`publishHost: true`). All
  other rows carry a sequential identifier such as `site-0007`. Identifiers are assigned in
  file-name order and are not derived from the hostname.
- One report per host. A second report for the same host is excluded and counted
  (`duplicate-host`).
- Public read-only scans of sites whose owners did not opt in are never part of the
  dataset.

## Selection bias (disclosed)

Owners who opt in are, on average, more likely to care about SEO and readiness than the
typical site owner. Expect scores to be higher and common findings to be rarer than they
would be across the web. Self-selection through the places the call is posted adds a second
bias toward developer-run and English-language sites. The summary prints this notice on
every run, and any post using the data must repeat it.

## What is measured

- Each site is swept once with a recorded OmniRank version (`omnirank sweep`). A site is
  swept at the sample size in its configuration; the number of URLs checked is a column.
- Scores from different versions are not comparable (gate weights have changed between
  releases). The summary flags mixed versions; publish one version per table.
- Sweeps that could not fetch the site, or that returned no score, are `invalid-report` and
  excluded, never scored as zero.
- Findings that depend on a server header are measured as the server returned them on the
  day.

## Statistics

Means, medians, minimum, maximum and the quartiles are computed in exact arithmetic.
Quartiles use linear interpolation between closest ranks. Rounding is half up to one
decimal. "Share of sites" is the number of included sites with at least one finding of that
id divided by the number of included sites; a finding that fires on many pages of one site
counts once.

## Size

The target is **500 or more sites**. Below that the summary is labelled **pilot, not a
benchmark**. Do not quote a pilot as a finding about anything beyond its participants.

## Publication and licence

Dataset and summary tables are released under **CC BY 4.0** (see `LICENSE-CONTENT`),
together with the manifest (without private contact details), this method and the OmniRank
version. Corrections are made by publishing a new dated version, not by silent edits.

## Reproduce

```bash
python scripts/state-of-geo/aggregate.py --in collected/ --out publish/
```

The same input gives byte-identical output; the tests check this with a fixture whose
every number is computed by hand.

## Cost comparison (spec 13.7)

The cost page compares nothing until a fixed prompt set has been run. The plan is to run
`omnirank track ai` once on a fixed prompt set and publish the token cost recorded in the
run's result files, using `scripts/state-of-geo/cost_comparison.py`. Only calls priced from
the token usage the API reported count as measured; estimated and failed calls are counted
separately. Until then every cell reads **not measured yet**, and the page states no saving
and copies no vendor price.

## Not done

- No data has been collected and no site has been asked.
- The call for participation and the opt-in procedure are not published.
- No real `omnirank track ai` run has been recorded for the cost page.
