# GitHub repository setup

Settings that live on GitHub, not in the repository: description, website, topics, social
preview, Discussions and Issues. None of this has been applied yet; every command below is
for the maintainer to run after `gh auth login`. Nothing here changes code.

`scripts/setup-repo.sh` predates this page (it still describes v0.1.0 and lists roadmap
topics such as `smm`); prefer the values below.

## 1. Description and website

Recommended description (289 characters, under GitHub's 350 limit):

```text
Open-source CLI that checks a site's real HTML for SEO, AEO and GEO signals, previews each fix as a diff, applies it only with --write (journaled, undoable), and validates schema.org JSON-LD. Read-only MCP server and Claude Code skills included. Dry run by default; no ranking is promised.
```

Website field: `https://bemoshiur.github.io/OmniRank/`, but only once GitHub Pages actually
serves `docs/site/` (see [integration/pages.md](integration/pages.md) and
[launch-checklist.md](launch-checklist.md); the address is UNVERIFIED until then). Until
Pages is live, leave the field empty rather than point it at a 404.

## 2. Topics

Twenty topics, lowercase and hyphenated (GitHub allows at most 20). `llms-txt` names an
[experimental] format that is not a ranking or citation lever; it is listed because people
search for it, not as a claim.

| Topic | Why |
|---|---|
| `seo` | Core layer |
| `aeo` | Core layer (answer-engine optimisation) |
| `geo` | Core layer (generative-engine optimisation) |
| `answer-engine-optimization` | Long form of `aeo` |
| `generative-engine-optimization` | Long form of `geo` |
| `technical-seo` | What the gates check |
| `seo-audit` | What `sweep` does |
| `ai-search` | Audience for the GEO layer |
| `llms-txt` | `omnirank geo` writes the file ([experimental], not a ranking or citation lever) |
| `schema-org` | `omnirank schema` |
| `json-ld` | `omnirank schema` |
| `structured-data` | `omnirank schema validate` |
| `web-crawler` | `omnirank crawl` |
| `google-search-console` | `omnirank connect gsc` |
| `indexnow` | `omnirank connect indexnow` |
| `cli` | Distribution form |
| `python` | Implementation language |
| `mcp-server` | `omnirank mcp` |
| `claude-code` | Plugin and skills |
| `agent-skills` | `skills/` and `.agents/skills/` |

## 3. Commands (run after `gh auth login`)

Description, discussions and issues:

```bash
gh repo edit bemoshiur/OmniRank \
  --description "Open-source CLI that checks a site's real HTML for SEO, AEO and GEO signals, previews each fix as a diff, applies it only with --write (journaled, undoable), and validates schema.org JSON-LD. Read-only MCP server and Claude Code skills included. Dry run by default; no ranking is promised." \
  --enable-issues \
  --enable-discussions
```

Website, once Pages serves the site:

```bash
gh repo edit bemoshiur/OmniRank --homepage "https://bemoshiur.github.io/OmniRank/"
```

Topics, replacing the whole list in one call (so stale topics such as `smm`, `cursor` or
`nextjs` from the old script are removed):

```bash
# llms-txt: an [experimental] format, not a ranking or citation lever.
gh api --method PUT -H "Accept: application/vnd.github+json" \
  /repos/bemoshiur/OmniRank/topics \
  -f "names[]=seo" -f "names[]=aeo" -f "names[]=geo" \
  -f "names[]=answer-engine-optimization" -f "names[]=generative-engine-optimization" \
  -f "names[]=technical-seo" -f "names[]=seo-audit" -f "names[]=ai-search" \
  -f "names[]=llms-txt" -f "names[]=schema-org" -f "names[]=json-ld" \
  -f "names[]=structured-data" -f "names[]=web-crawler" \
  -f "names[]=google-search-console" -f "names[]=indexnow" -f "names[]=cli" \
  -f "names[]=python" -f "names[]=mcp-server" -f "names[]=claude-code" \
  -f "names[]=agent-skills"
```

Check the result:

```bash
gh repo view bemoshiur/OmniRank --json description,homepageUrl,repositoryTopics,hasDiscussionsEnabled
```

Labels already defined in [`.github/labels.yml`](../.github/labels.yml) can be created with
`gh label create <name> --color <hex> --description "<text>"` for each entry.

## 4. Social preview, logo and README assets

GitHub has no API for the social preview image; it is uploaded by hand.

1. Export [`docs/assets/social-preview.svg`](assets/social-preview.svg) (fixed dark
   palette, now with the logo mark on the right) to a 1280x640 PNG under 1 MB, for example
   `rsvg-convert -w 1280 -h 640 docs/assets/social-preview.svg -o social-preview.png` (from
   `brew install librsvg`), or open the SVG in a browser at 1280x640 and take a screenshot.
   No PNG of this design is committed: no SVG renderer was available where it was made.
2. Repository **Settings → General → Social preview → Edit → Upload an image**.
3. Check it by pasting the repository URL into a chat app and looking at the unfurl.

The older [`.github/assets/og.png`](../.github/assets/og.png) (rendered from
`og-template.svg`) also names the roadmap SMM layer; the new design names only what ships.

Brand and README assets, all committed under [`docs/assets/`](assets/):

| Asset | Use |
|---|---|
| `logo-light.svg` / `logo-dark.svg` | README header, through `<picture>` with `prefers-color-scheme` (light text on dark backgrounds and the reverse) |
| `logo.svg` | Adaptive wordmark for places that render one SVG for both themes |
| `logo-mark.svg`, `favicon.svg` | Square mark; the project site in `docs/site/assets/` uses copies of both |
| `demo-*.svg`, `demo-*.gif` | Animated README demos replaying real captures; regenerate with `python scripts/render-terminal-animation.py --gif` after `scripts/capture-terminal.py` |
| `terminal/*.txt`, `terminal/*.svg` | The real captures and their static renders |

If you change the mark, update `docs/site/assets/logo-mark.svg` and
`docs/site/assets/favicon.svg` too, then run `python scripts/build-site.py --check`.
GitHub's own avatar for the organisation or user is separate and is not changed by any of
this.

## 5. Discussions and Issues

- **Issues:** templates exist in [`.github/ISSUE_TEMPLATE/`](../.github/ISSUE_TEMPLATE/)
  (bug report, feature request, adapter request) and `config.yml` disables blank issues and
  sends questions to Discussions and vulnerabilities to the private security policy.
- **Discussions:** enable it (command above), then keep the default **Q&A**, **Ideas** and
  **Show and tell** categories; `config.yml` already links to `/discussions`.
- **Security:** [`.github/SECURITY.md`](../.github/SECURITY.md) is in place; turn on
  **Settings → Code security → Private vulnerability reporting** so its link works.
- **Community files** already present: [`CODE_OF_CONDUCT.md`](../.github/CODE_OF_CONDUCT.md),
  [`CONTRIBUTING.md`](../.github/CONTRIBUTING.md),
  [`PULL_REQUEST_TEMPLATE.md`](../.github/PULL_REQUEST_TEMPLATE.md),
  [`SUPPORT.md`](../.github/SUPPORT.md), [`CITATION.cff`](../CITATION.cff).

## 6. Profile pin

Pin OmniRank on the maintainer's GitHub profile (**Profile → Customize your pins**). The
pinned card shows the description and the primary language, so set the description first.

## 7. Release notes

Release notes come from [`CHANGELOG.md`](../CHANGELOG.md); the `v*` tag workflow in
[`.github/workflows/release.yml`](../.github/workflows/release.yml) builds and attaches the
skill archive. Copy the version's CHANGELOG section into the release body rather than
writing new claims there.
