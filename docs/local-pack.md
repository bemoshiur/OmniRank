# `omnirank pack local`: local SEO checks

```bash
omnirank pack local --root ./site
omnirank pack local --root ./site --json
```

New in v0.5.0. Offline, read-only. Reads pages and `omnirank.config.json` (`site`, `nap`).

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

## Review-fix behaviour

- **Multi-location is refused, not merged.** If the config and the LocalBusiness markup (or
  several pages' markup) describe different entities (a conflicting phone or address), the pack
  reports `local.multi-location`, lists the entities and generates **no** proposal. Config gaps
  are never filled from another location's markup. Run it once per location root; an
  `--entity` selector is not built.
- **Addresses compare as ordered tokens.** A structured reference (street, postal code) must
  appear as a contiguous street run plus the postal code: "House 5, Road 12" is not "12 Road
  5". No postal code at all is `incomplete` (advice), a different one is a mismatch. Free text
  against free text uses ordered-sequence similarity (>= 0.85). Cases run in the tests:
  `12 Road 5, Dhaka 1205` match; `১২ Rd. ৫, Dhaka ১২০৫` match; `Floor 3, 12 Road 5, Dhaka 1205,
  Bangladesh` match; `House 5, Road 12, Dhaka 1205` mismatch; `12 Road 5, Dhaka 1209` mismatch;
  `12 Road 5, Dhaka` incomplete. Limits: a legitimate reorder ("Road 5, House 12") is a false
  positive; the same street in another city with the same postal code is a false negative;
  abbreviations are English only.
- **Hidden means what the schema extractor means**, plus `font-size:0`, off-screen
  positioning and clipping. A hidden `tel:` link is never NAP or the proposal's phone.
- **Phones**: unprefixed numbers need a separator (an unbroken digit run is a registration
  number, not a phone); a national number matches an international one only with 8+ national
  digits and a country prefix of at most 4 digits.
- **Hours**: two-letter English day codes, ranges may wrap (`Sa-Th`); equal open/close times
  (`24:00-24:00`) are refused; Bengali or full weekday names are reported as unparsed.
- **Standalone `Review` nodes** whose `itemReviewed` is the business are checked like own
  review markup. The proposal carries `warnings` when visible NAP conflicts with the markup.

Not covered: multi-location sites (one NAP reference is assumed), non-English street
abbreviations, geocoding, citation-site checks. Exit codes: 0 / 1 findings / 2 usage error.
