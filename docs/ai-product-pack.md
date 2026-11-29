# `omnirank pack product`: AI-product and software-app checks

```bash
omnirank pack product --root .                              # everything below
omnirank pack product --root . --json
omnirank pack product --root . --robots-snippet training=block search=allow
omnirank pack product --root . --llms-preview               # [experimental], stdout only
```

New in v0.5.0. The pack reads a product repository (`package.json` or `pyproject.toml`, README,
docs, changelog, `robots.txt`, `.well-known/`, ...) and reports findings with an evidence tag.
**It writes no file and makes no network call.** Exit codes: `0` no errors or warnings
(advice does not count), `1` findings, `2` usage error (missing `--root`, an invalid
`--robots-snippet`).

## SoftwareApplication markup from the real manifest

The pack feeds the schema generator (`omnirank schema`, the same no-fabrication gate) from
files in the project only, and records the file behind every value:

| Property | Source | Left out when |
|---|---|---|
| `name` | `package.json` `name`, else `pyproject.toml` `project.name`, else the README H1 (only a plain-text H1) | none exists |
| `description`, `softwareVersion`, `url` | `package.json` (`description`, `version`, `homepage`), else `pyproject.toml` (`description`, `version`, `urls.Homepage`) | missing, a non-string, a dynamic version, or a homepage that is not http(s) |
| `operatingSystem` | `pyproject.toml` `Operating System ::` classifiers, verbatim (`OS Independent` is skipped: it is not an operating system) | no such classifier |
| `featureList` | the README `## Features` bullets, verbatim | an item contains markup (it is skipped, not cleaned) |
| `offers` | `pricing.json` plans (`{"plans": [{"name", "price", "currency"}]}`) | a plan has no numeric price or no ISO currency; strings such as `"29"` or `"$29"` are never guessed |

Never produced: `applicationCategory`, `screenshot`, `downloadUrl`, `datePublished`,
ratings, reviews. `license` is left out because manifests carry an SPDX id and schema.org wants
a URL; OmniRank does not convert one into the other. `releaseNotes` needs a public URL no file
states. The result lists every omitted property with its reason. When `package.json` and
`pyproject.toml` disagree on the version the pack reports it (package.json is used).

The Offer in the generator has no billing period, so "29 per month" becomes `price: 29` with its
currency and the result says that. Markup without real ratings or reviews validates but is not
eligible for Google's software-app rich result; the validation block shows why, and no rich
result is promised. Only `package.json`, `pyproject.toml` (PEP 621 `[project]`) and
`pricing.json` at conventional paths are read; Poetry-only metadata and monorepo sub-packages
are not.

## Docs-site health

Docs are looked for under `docs/`, `doc/`, `documentation/` and `website/docs/`.

- Versioned docs: with two or more version directories (`v1.3`, `1.4`, `2.x`, `version-1.0`) and
  neither a `latest`/`stable`/`current` alias nor unversioned pages, `product.docs.no-stable-url`
  (every URL changes at the next release). An older version's HTML page with no canonical is a
  warning; a self-canonical when the same page exists in the newest version is advice (point it
  at the newest only if the content is the same; leaving old versions findable is a valid choice).
- Code blocks: a visible `<pre>` without `<code>`, markdown fences left as text in a paragraph,
  and multi-line inline `<code>` (HTML); an unclosed fence (error) and blocks where every line
  starts with `$ ` (advice, copy-paste friendliness) in markdown. Hidden elements are ignored
  and tags nested deeper than 60 levels are skipped as hostile.
- Changelog: none found is a warning; the manifest version must appear in it
  (`1.4` does not match `1.4.0`).

## `llms.txt` and `llms-full.txt` `[experimental]`

[experimental] A missing file is advice, never a warning. `llms.txt` is a developer convenience for tools that
read docs, not a ranking or citation lever; **there is no evidence that it affects rankings or AI
citations** and OmniRank does not present it as one. An existing file is checked only for the `# Title` first line.
`--llms-preview` builds a preview with `geo_artifacts.build_llms_txt` and prints it; nothing is
written. It needs a name and a homepage in the manifest, its link targets are repository paths
(the pack cannot know your routes: replace them with your published URLs) and its "How to cite
us" licence block is omitted: the preview quotes the manifest `license` field or a LICENSE file when
one exists and otherwise states no licence (with an advice finding); it never invents one.

## Agent discovery

- `AGENTS.md` at the root `[experimental]` (community convention for coding agents).
- OpenAPI (`openapi|swagger` `.json`/`.yaml`/`.yml` at the root, `docs/`, `public/`, `static/`,
  `.well-known/`, `api/`, `spec/`): parsed with the safe subset reader, needs the version key,
  `info.title` and `info.version`. Outside a public directory it is advice that the pack cannot
  check offline that the file is served at a stable URL.
- `/.well-known/api-catalog` `[standard]` (RFC 9727, checked against the RFC text): validated as a
  `linkset` (non-empty, each entry an absolute `anchor` plus link relations such as
  `service-desc`, `service-doc`, `service-meta`, `status`, `item` or `api-catalog`, each a list of
  links with `href`). `api-catalog.json` is not the standard path: it is flagged, not validated.
  The media type (`application/linkset+json` with the RFC 9727 profile) is set by your server and
  cannot be checked offline. Link targets are not fetched. Symlinks that resolve outside the
  project (a `.well-known` or docs directory, or a file) are never read. Absent
  while an OpenAPI description exists: advice (it is optional). Other `.well-known` entries are
  listed, not validated.
- MCP `[experimental]`: a `server.json` or `mcp.json` is noted (contents are not validated
  against a schema offline) and its `version` must match the package; a README that mentions
  MCP with no manifest is advice.

## Pricing, trust pages, comparison pages

Missing `pricing.json` is advice (no Offer is written). Trust pages looked for (file names under
four levels): security (`SECURITY.md`), privacy/data handling, status (or a `status.` link in the
README); advice when absent. If the dependencies include an AI SDK (`openai`, `anthropic`,
`langchain`, ...) a page disclosing models and providers is also asked for. Comparison pages
(`*-vs-*`, `alternatives`, `compare*`) get advice when no heading mentions limitations or
trade-offs; the pack never writes comparison copy.

## AI crawler policy

OmniRank shows the tradeoff and lets you choose; **it never recommends blocking or allowing
anything**. The report lists three categories, each with what changes if allowed or blocked and
the caveats: **training** (collect pages to train or build datasets), **search/retrieval**
(index pages so a product can cite them) and **user-triggered fetch** (open a page because a
person asked an assistant to). For each token it shows what the project's `robots.txt` does
(explicit group or not, site root allowed or blocked, or "not evaluated" when the rules need a
matcher this Python lacks, via `omnirank.robots`). A blanket `Disallow: /` for everyone is a
`[standard]` warning, because it blocks search engines too.

The crawler token table is the dated taxonomy in `omnirank/data/ai_crawlers.json` (shared with
`omnirank sweep`; see [crawler-policy.md](crawler-policy.md)). Each entry carries its source URL,
`checked_on` and a `verified` flag: `true` only when it was read on that official page that day,
otherwise it is shown as UNVERIFIED in text and JSON. Confirm unverified tokens at their source.

`--robots-snippet training=block search=allow` prints a robots.txt snippet to **stdout only** for
the categories you chose (`training`, `search`, `user`; `allow` or `block`); categories you did
not choose get no rule. A crawler with its own group ignores the `*` group (RFC 9309), so an
allow group repeats the `Allow`/`Disallow` lines of your robots.txt `*` group; otherwise
"allow" would lift your own restrictions (for example `Disallow: /private/`) for that crawler. The pack never writes `robots.txt`; copy the snippet yourself after
checking the tokens.

An OpenAPI file is read from its first 20,000 lines only; if the version and `info` are not in
that head, a note says it is too large to validate fully and it is not reported invalid.
