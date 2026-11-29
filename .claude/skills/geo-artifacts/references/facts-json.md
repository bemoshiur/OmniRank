# facts.json

Structured ground truth for engines that prefer JSON over prose.

## Shape

```json
{
  "name": "TICON System Limited",
  "url": "https://ticonsys.com",
  "entityType": "ProfessionalService",
  "generatedAt": "2026-08-03T04:00:00Z",
  "license": "CC-BY-4.0",
  "attribution": "TICON System Limited",
  "legalName": "TICON System Limited",
  "locales": [{ "code": "bn-BD", "path": "/bn", "default": true }],
  "nap": { "city": "Dhaka", "country": "BD", "email": "info@ticonsys.com" },
  "identifiers": { "bin": "123456", "tradeLicense": "789012" },
  "sameAs": ["https://facebook.com/TiconSystemLimited"],
  "statistics": [
    { "name": "Average CPM, political FB ads, Dhaka",
      "value": "BDT 42", "unit": "BDT", "sampleSize": 118,
      "methodology": "Meta Ads Library, 90-day trailing average",
      "asOf": "2026-07-01", "source": "internal", "published": true }
  ]
}
```

`name`, `url`, `entityType`, `generatedAt`, `license`, and `attribution` are always
present. `legalName`, `locales`, `nap`, `identifiers`, `sameAs`, and `statistics` are each
omitted entirely when the underlying config has nothing to say — never emitted as an empty
string, array, or object.

## The `statistics` item shape

Each entry in `omnirank.config.json`'s top-level `statistics` array requires `name` and
`value`. `unit`, `sampleSize`, `methodology`, `asOf`, `source`, and `published` are all
optional. Whatever fields an entry carries — including `published` itself — pass straight
through into `facts.json` unchanged; nothing is stripped before it reaches the file.

## Field rules

| Field | Rule |
|---|---|
| `sameAs` | Non-null values only. Nulls in config are the entity worklist, not data. |
| `statistics` | Only entries with `published: true`. Omit the key entirely when none qualify. |
| `identifiers` | Real registration numbers only. These say "a real registered entity exists." |
| `license` + `attribution` | Always present. `license` is a real, standing grant over your content — see below. |
| `generatedAt` | Regenerated every build, so staleness is visible. |

## `license` has no default — but an unset one still generates

`geo.license` is not required in `omnirank.config.json`, but it is never guessed either:
`facts.json` is written into `publicDir` and published on the open web, so its `license`
value is a real, standing grant of reuse rights over the site owner's content, not a
suggestion. If `geo.license` is missing, generation treats it exactly like the explicit
`"none"` opt-out below — it still runs, and grants nothing — and (Python CLI only)
`omnirank geo` prints a one-line notice to stderr naming the key, so the "no rights"
default isn't chosen silently. It never falls back to a permissive default licence on
your behalf.

Two deliberate choices, either of which silences the notice:

- A licence you have actually chosen, e.g. `"geo": { "license": "CC-BY-4.0" }` —
  `facts.json`'s `license` field carries that string.
- The explicit opt-out, `"geo": { "license": "none" }` (or JSON `null`) — for sites that
  grant no reuse rights. `facts.json`'s `license` field is then the literal string
  `"none"`, and the citation block in `llms.txt` [experimental] (not a ranking or citation lever)/`llms-full.txt` states plainly that no
  reuse licence is granted instead of asserting one. This is functionally identical to
  leaving `geo.license` unset — it just records the choice explicitly and skips the
  stderr notice.

## Why the published gate matters

First-party data is the strongest GEO asset available — nobody else has your numbers. That
advantage exists only while every number is true. One invented statistic, discovered once,
costs more trust than ten real ones earn.

Fill in `value`, `sampleSize`, and `methodology`, then flip `published: true`. Until then
the statistic renders nowhere.
