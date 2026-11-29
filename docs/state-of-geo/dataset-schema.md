# State of GEO: dataset schema

Dataset not yet collected: this page describes the format only. Files written by
`scripts/state-of-geo/aggregate.py` into the output directory:

| File | Content |
|---|---|
| `dataset.csv` | One row per included site; UTF-8, LF line ends |
| `dataset.json` | The same rows plus the column list, with `schema` `omnirank.state-of-geo.dataset` and `version` 1 |
| `summary.json` | Counts, score statistics and finding prevalence; `schema` `omnirank.state-of-geo.summary` |
| `summary.md` | The same tables for people, with the pilot label, the selection-bias notice and the licence |

## Input: `manifest.json`

```json
{"schema": "omnirank.state-of-geo.manifest", "version": 1,
 "collected": "YYYY-MM-DD", "frame": "who could opt in and how they were reached",
 "entries": [{"file": "a.json", "optIn": true, "category": "blog", "publishHost": false}]}
```

`file` is a plain `*.json` name inside the input directory (no path, no symlink). `optIn`
is required. `category` is a free label of up to 41 characters. `publishHost` defaults to
false.

## Columns

| Column | Meaning |
|---|---|
| `site_id` | `site-0001`, `site-0002`, ... in file-name order |
| `host` | Hostname, only when the manifest entry has `publishHost: true`; otherwise empty |
| `category` | The manifest's label |
| `tool_version` | OmniRank version that produced the report |
| `urls_checked` | URLs the sweep checked |
| `overall` | Overall score, 0 to 100 |
| `seo`, `aeo`, `geo`, `perf`, `security` | Layer scores, empty if the layer did not run |
| `errors`, `warnings`, `infos` | Finding counts by severity |
| `f.<finding id>` | One column per finding id seen, holding how many findings of that id the site had (0 if none) |

All score columns are scores of the same sweep; there is no combined or blended "AI score".

## Summary tables

`scores.<layer>` holds `n`, `mean`, `median`, `min`, `max`, `p25` and `p75`. `findings` lists
each finding id with `sites` (sites with at least one), `share_percent` of included sites and
`findings` (total count), sorted by `sites` descending then id. `sites.excluded` counts
`no-opt-in`, `invalid-report` and `duplicate-host`.
