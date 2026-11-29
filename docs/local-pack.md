# `omnirank pack local`: local SEO checks

```bash
omnirank pack local --root ./site
omnirank pack local --root ./site --json
```

Unreleased. Offline, read-only. Reads pages and `omnirank.config.json` (`site`, `nap`).

- **NAP consistency** `[correlational]`: name, phone and address gathered from config,
  LocalBusiness JSON-LD, `tel:` links, `<address>` elements and footers, compared after
  normalisation: Bengali/Arabic-Indic digits, phone punctuation, `(0)` trunk digits,
  extensions, country-code vs national forms (a national number of at least 7 digits must be
  the suffix of the international one), English street abbreviations (st, rd, ave ...),
  legal suffixes. The address test is a token match on the reference street and postal code
  (a heuristic). Free-text phones are read only from footers and `<address>` elements.
- **Hours** `[guideline]`: config `nap.openingHours` (`Mo-Fr 09:00-17:00`) versus markup;
  markup times the page does not show.
- **LocalBusiness proposal**: built by the schema generator's gate only from config values
  and existing markup (config wins); everything missing is listed as a gap. It validates with
  the project's validator. **It never emits `Review` or `AggregateRating`.**
- **Review markup safety** `[guideline]`: a business's own `aggregateRating`/`review` is
  flagged as self-serving; ratings or reviewers the page does not show are errors; ratings out
  of range are errors. Source URL given, checked_on UNVERIFIED (not fetched).
- **Google Business Profile checklist (MANUAL)**: steps only a person can do; nothing is
  looked up.

Not covered: multi-location sites (one NAP reference is assumed), non-English street
abbreviations, geocoding, citation-site checks. Exit codes: 0 / 1 findings / 2 usage error.
