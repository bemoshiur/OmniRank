# `omnirank pack entity`: entity-footprint checklist

```bash
omnirank pack entity --root ./site
omnirank pack entity --root ./site --backlinks links.csv --outreach-csv   # CSV only
```

New in v0.5.0. Reads HTML/markdown pages and `omnirank.config.json` under `--root`. Offline,
read-only, **no live lookups**. Everything is `[correlational]`; nothing promises rankings or
AI citations.

- **sameAs coverage.** Organization (and LocalBusiness) JSON-LD `sameAs` plus config `sameAs`
  versus the profile URLs your visible links point to (LinkedIn, GitHub, X, Facebook,
  Instagram, YouTube, Crunchbase, Wikipedia, Wikidata, a few directories). Share/intent links
  and hidden links are not profiles. The URL patterns are heuristics.
- **Consistency.** The name across config, schema, `og:site_name`, footer copyright, home
  title/H1 and the About page; description overlap (word Jaccard, threshold 0.15, a
  heuristic) between schema, meta description and the About paragraph.
- **Presence checklist (MANUAL).** Wikidata, Wikipedia, Crunchbase, LinkedIn, GitHub,
  directories. The report says only whether your own pages link to them; a platform is never
  reported as having or lacking a profile. Guidance URLs are marked UNVERIFIED (not fetched).
- **Outreach starting list.** With `--backlinks`, the referring domains of an imported export
  grouped by TLD category (education, government, organisation, commercial/generic,
  country). Not contact data, nothing scraped, no quality judgement. CSV cells are
  formula-injection safe.

Exit codes: 0 no errors/warnings, 1 findings, 2 usage error.

Pages must be regular files of at most 5 MiB; FIFOs, devices, sockets and symlinks are skipped
with a note. Hidden-element detection matches the schema extractor (including `opacity:0`,
`font-size:0`, off-screen positioning, `.sr-only`/`.visually-hidden`, clipping).
