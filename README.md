<div align="center">

<a href="https://github.com/bemoshiur/OmniRank">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/logo-light.svg">
    <img src="docs/assets/logo-light.svg" alt="OmniRank" width="288" height="64">
  </picture>
</a>

### One page. Every engine.

An open-source CLI that checks your site's real HTML for the signals search engines, answer
engines and AI crawlers read, and shows each fix as a diff before anything is written.

[![CI](https://github.com/bemoshiur/OmniRank/actions/workflows/ci.yml/badge.svg)](https://github.com/bemoshiur/OmniRank/actions/workflows/ci.yml)
[![License](https://img.shields.io/github/license/bemoshiur/OmniRank)](LICENSE)
[![Content: CC BY 4.0](https://img.shields.io/badge/docs-CC%20BY%204.0-lightgrey.svg)](LICENSE-CONTENT)
[![Python 3.11 | 3.12 | 3.13](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-3776AB.svg)](scripts/py/pyproject.toml)
[![MCP: read-only server](https://img.shields.io/badge/MCP-read--only%20server-555.svg)](docs/mcp.md)
[![Claude Code: plugin + skills](https://img.shields.io/badge/Claude%20Code-plugin%20%2B%20skills-5A32FB.svg)](docs/claude-code-setup.md)

**[Docs](docs/README.md)** · **[Quickstart](#quickstart)** · **[Commands](#commands)** · **[Safety](#safety-and-trust)** · **[Roadmap](ROADMAP.md)** · **[Contributing](.github/CONTRIBUTING.md)**

<img src="docs/assets/demo-sweep.svg" alt="Animated replay of a real captured run of omnirank sweep on the demo fixture site: overall 95/100, two canonical errors, a compression warning, and the fix for each group." width="100%">

<sub>Every frame replays real captured output from <a href="docs/assets/terminal/"><code>docs/assets/terminal/</code></a>. Nothing is typed by hand.</sub>

</div>

---

OmniRank scores a website's live HTML against the concrete rules that search engines,
answer engines and generative AI systems use to crawl and read content, locates each
mechanical fix in your source files, and writes it only when you pass `--write`. It can also
generate `llms.txt` [experimental] (not a ranking or citation lever), `llms-full.txt` and
`facts.json`: agent- and developer-convenience files that state your site's facts and reuse
terms. Nothing here promises rankings or AI citations.

<details>
<summary><b>Table of contents</b></summary>

- [Why OmniRank](#why-omnirank)
- [See it work](#see-it-work)
- [Features](#features)
- [How it works](#how-it-works)
- [Quickstart](#quickstart)
- [Commands](#commands)
- [Safety and trust](#safety-and-trust)
- [Honest status: verified vs not](#honest-status-verified-vs-not)
- [What it is, and what it is not](#what-it-is-and-what-it-is-not)
- [Integrations](#integrations)
- [Every gate OmniRank checks](#every-gate-omnirank-checks)
- [Download and install OmniRank](#download-and-install-omnirank)
- [Use OmniRank as a CI gate](#use-omnirank-as-a-ci-gate)
- [Roadmap](#roadmap)
- [FAQ](#faq)
- [Documentation](#documentation)
- [Contributing, security and support](#contributing-security-and-support)
- [Credits & Standards](#credits--standards)
- [Cite OmniRank](#cite-omnirank)
- [Contact](#contact)
- [Licence](#licence)

</details>

## Why OmniRank

**The problem.** A page is read by three kinds of machine at once: classic search crawlers
(Googlebot, Bingbot), answer engines (AI Overviews, voice assistants) and generative AI
systems. Teams usually check them with separate tools, get scores without the source line to
change, and have no safe way to apply the change and roll it back.

**The approach.** OmniRank audits one artifact, your rendered HTML, against rules it can
point to (specifications, search-engine documentation, published studies), and tags every
finding with how strong that evidence is. It then turns each mechanical finding into a
unified diff against the file that owns it, writes nothing unless you ask, journals every
write so `omnirank undo` can restore it, and never invents data it could not source.

| Layer | Audience | What it wants | What OmniRank does |
|---|---|---|---|
| **SEO** | Googlebot, Bingbot | Crawlable, canonical, correctly sized metadata, valid structured data | Checks `h1`, `canonical`, title/description length, OpenGraph, JSON-LD |
| **AEO** | AI Overviews, Copilot, voice assistants | A short, liftable, factual answer near the top of the page | Checks for a 40–60 word AnswerBlock, an FAQ section, `speakable` markup and 12 on-page rules |
| **GEO** | ChatGPT, Claude, Perplexity, Gemini | Machine-readable facts and a stated reuse licence (no promise of citations) | Generates and verifies `llms.txt` [experimental] (not a ranking or citation lever), `llms-full.txt`, `facts.json` with a licence statement |

## See it work

Each animation below replays a capture made by
[`scripts/capture-terminal.py`](scripts/capture-terminal.py), which runs the real CLI
in-process against the committed fixture site
[`scripts/fixtures/demo-site/`](scripts/fixtures/demo-site/) through a mock transport (no
network). [`scripts/render-terminal-animation.py`](scripts/render-terminal-animation.py)
adds only the typing and line-by-line timing; with reduced motion you see the final frame.
A capture cut short says so on its last line.

**`prescribe` → `apply --write` → `undo`:** the exact diff, written with a journal, then
restored. (`apply` runs on a scratch git copy of the fixture.)

<img src="docs/assets/demo-prescribe-apply.svg" alt="Animated replay of three real captured runs: omnirank prescribe printing two canonical diffs and writing nothing, omnirank apply --write writing the two files and printing the journal and undo command, and omnirank undo --last restoring both files." width="100%">

<details>
<summary><b>More captures:</b> <code>geo</code>, <code>aeo</code>, <code>schema validate</code>, <code>doctor</code>, and the GIF versions</summary>

**`geo`: generate the GEO files, and say plainly when no reuse licence is granted**

<img src="docs/assets/demo-geo.svg" alt="Animated replay of omnirank geo writing llms.txt and llms-full.txt ([experimental] convenience files, not a ranking or citation lever) and facts.json, with a notice that no reuse licence was set." width="100%">

**`aeo`: on-page answer-engine rules, with an evidence tag on every finding**

<img src="docs/assets/terminal/aeo.svg" alt="Terminal output of omnirank aeo on a fixture page: an experimental answer-length finding with a TODO block instead of invented copy, and a guideline finding with advice only." width="100%">

**`schema validate`: valid markup versus markup that lacks Google's rich-result properties**

<img src="docs/assets/terminal/schema.svg" alt="Terminal output of omnirank schema validate on docs/site/index.html: valid, with seven missing recommended or required properties listed." width="100%">

**`doctor --offline`: setup check that never prints a secret**

<img src="docs/assets/terminal/doctor.svg" alt="Terminal output of omnirank doctor in offline mode on a clean machine: dependencies ok, every credential absent, values never shown." width="100%">

Animated GIF versions of the three replays (dark theme, same captures) are in
[`docs/assets/`](docs/assets/): [`demo-sweep.gif`](docs/assets/demo-sweep.gif),
[`demo-prescribe-apply.gif`](docs/assets/demo-prescribe-apply.gif),
[`demo-geo.gif`](docs/assets/demo-geo.gif). Regenerate everything with:

```bash
PYTHONPATH=scripts/py python scripts/capture-terminal.py   # re-run the CLI, rewrite the captures
python scripts/render-terminal-svg.py                      # static SVGs
python scripts/render-terminal-animation.py --gif          # animated SVGs (+ GIFs, needs Pillow)
```

</details>

**Dogfooding.** OmniRank sweeps its own project site: [`docs/site/`](docs/site/), served
offline by the same capture script, scores **95/100**
([capture](docs/assets/terminal/dogfood.txt)). The points it loses are `perf` (no
compression), because the mock transport sends no `Content-Encoding` or security headers.
That offline score is not a measurement of a deployed site. The public site is live at
<https://bemoshiur.github.io/OmniRank/> (deployed with GitHub Pages on 2026-11-29); sweeping it
live gave **100/100** across 11 URLs, with only `info` findings left: GitHub Pages sends no
`X-Content-Type-Options` or `Referrer-Policy` header, and no AI-crawler policy is chosen. One
measurement on one day, not a promise about ranking or citation.

## Features

| | Feature | What you get |
|:---:|---|---|
| 🔎 | **Sweep** | SEO, AEO, GEO, performance, security and structured-data gates over your real HTML, grouped by severity with `observed` / `expected` / `fix`; JSON, SARIF 2.1.0 and JUnit output |
| 🩹 | **Prescribe** | Each mechanical finding located in the source file that owns it, printed as a unified diff (static HTML, Next.js App Router, Astro) |
| ✍️ | **Apply and undo** | Dry run by default; `--write` is hash-checked, atomic, all-or-nothing, confined to `--root` and journaled; `omnirank undo` restores |
| 🧩 | **Schema.org JSON-LD** | `schema generate` from values found on the page, config, frontmatter or your data file; gaps listed, never invented; `schema validate` separates invalid markup from missing rich-result properties |
| 💬 | **AEO on-page** | 12 answer-engine rules with an evidence tag, `file:line`, before/after and a diff that only moves or trims existing text |
| 🗂️ | **GEO files** | `llms.txt` [experimental] (not a ranking or citation lever), `llms-full.txt`, `facts.json` with an explicit reuse-licence statement |
| 🕷️ | **Crawl** | Polite crawler: robots.txt obeyed, rate-limited, SSRF-guarded; redirects, broken links, orphans, duplicates, hreflang |
| 🔌 | **Connectors** | Search Console, GA4, Bing Webmaster, IndexNow, Yandex, Naver checklist, WordPress; read-only by default, writes need `--send` and `y/N` |
| 📈 | **Track** | Search Console deltas; sampled AI-answer tracking with your own keys, a cost estimate first and a spending ceiling |
| 🤖 | **Agents** | Read-only MCP server over stdio; Claude Code plugin and skills; `AGENTS.md` for coding agents |

## How it works

```mermaid
flowchart LR
    subgraph SRC["Source"]
        URL["Live site<br/>(URL + sitemap.xml)"]
        REPO["Project files<br/>(--root, --file)"]
        CFG["omnirank.config.json"]
    end
    subgraph SWEEP["Sweep (read-only)"]
        AUDIT["audit_site()"]
        GATES["gates/<br/>seo · aeo · geo · jsonld · perf<br/>security · onpage · site · contradictions"]
        REPORT["JSON / SARIF / JUnit"]
    end
    subgraph PRESCRIBE["Prescribe (writes nothing)"]
        LOC["locator<br/>finding → source file"]
        FIXES["fixes/<br/>canonical · schema"]
    end
    subgraph APPLY["Apply (dry run unless --write)"]
        ENGINE["apply engine + adapters<br/>html · nextjs · astro"]
        JOURNAL["journal → undo"]
    end
    subgraph TRACK["Track (read-only, BYOK)"]
        HIST["Search Console deltas"]
        AI["sampled AI answers<br/>cost ceiling"]
    end
    URL --> AUDIT
    CFG --> AUDIT
    AUDIT --> GATES --> REPORT
    REPORT --> LOC
    REPO --> LOC
    LOC --> FIXES --> ENGINE --> JOURNAL
    REPORT --> HIST --> AI
```

Module-level diagrams, the connector layer and the safety rails are in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Quickstart

```bash
# 1. Install from PyPI into a virtual environment
python3 -m venv .venv && source .venv/bin/activate
pip install omnirank

# 2. Score a site (read-only; writes a JSON report under .omnirank/)
omnirank sweep https://example.com

# 3. See the diffs it would make in your repository (writes nothing)
omnirank prescribe https://example.com --root .

# 4. Apply them: a dry run unless you add --write; every write is journaled
omnirank apply https://example.com --root .
omnirank apply https://example.com --root . --write
omnirank undo --last --root .
```

Exit codes: `0` clean · `1` a `--fail-on` gate failed (or there is something to fix) · `2`
usage or config error. Check your setup any time with `omnirank doctor --offline`; it never
prints a secret. More install options: [Download and install OmniRank](#download-and-install-omnirank).

> **Renamed in v0.5.0:** `audit` is now `sweep` and `fix` is now `prescribe`. The old names
> `omnirank audit` and `omnirank fix` still work for one more release and print a notice to
> stderr. Before v0.4.0 `fix` only previewed diffs; v0.5.0 added `apply --write`.

## Commands

| Command | What it does | Writes or sends? |
|---|---|---|
| `omnirank sweep <url>` | Scores SEO, AEO, GEO, perf, security and structured-data gates; JSON, SARIF, JUnit | Writes a report under `.omnirank/` |
| `omnirank prescribe <url> --root .` | Locates each mechanical finding in your source and prints the diff | Nothing |
| `omnirank apply` / `omnirank undo` | Writes the `prescribe` diffs; restores them from the journal | Dry run unless `--write` |
| `omnirank geo <url>` | Generates `llms.txt` [experimental] (not a ranking or citation lever), `llms-full.txt`, `facts.json` | Writes those three files to `--out` |
| `omnirank schema generate\|list\|validate` | Schema.org JSON-LD from real page data; gaps listed, never invented | Nothing |
| `omnirank aeo` | 12 on-page answer-engine rules with evidence tags and proposed diffs | Nothing |
| `omnirank pack blog\|product\|entity\|local` | Read-only checks over a blog, an AI-product repo, entity and local SEO files | Nothing |
| `omnirank crawl <url>` | Polite crawler: redirects, broken links, orphans, duplicates, hreflang | Sends GET requests; writes reports to `--out` |
| `omnirank connect …` | Search Console, GA4, Bing, IndexNow, Yandex, Naver | Read-only; writes are dry runs unless `--send`, then `y/N` |
| `omnirank track` / `track ai` | Search Console deltas; sampled AI-answer tracking with your own keys | `track ai` spends money only after an estimate and `y/N` |
| `omnirank keywords` / `brief` / `logs` / `backlinks` | Your own Search Console data, content briefs, AI-crawler hits from access logs, link exports | Read-only (`brief` with a SERP provider is a paid call, confirmed first) |
| `omnirank report` / `monitor` / `portfolio` | Single-file reports, regression checks, many sites in one table | `report` writes one file; `monitor --send` asks first |
| `omnirank cms wordpress …` | Read, plan, apply and undo SEO fields over the WordPress REST API | `apply`/`undo` write to a live site: dry run unless `--send`, confirmed, journaled |
| `omnirank mcp --root .` | Read-only MCP server over stdio for AI agents | Nothing |
| `omnirank doctor` | Python, dependencies, config, credential presence | Nothing (optional `--fix-gitignore` asks first) |

<details>
<summary><b>Command details and examples</b> (schema, aeo, packs, connectors, tracking, more)</summary>

### Generate and validate Schema.org JSON-LD

```bash
omnirank schema generate Article --file post.html --config omnirank.config.json
omnirank schema generate Event --file event.html --data event.json
omnirank schema list
omnirank schema validate https://example.com/blog/post
```

`generate` builds one linked `@graph` and emits a property only when its value is on the
page, in the config, in markdown frontmatter or in a `--data` JSON file you supply.
Everything it could not source is listed as a gap, never invented. `validate` reports
invalid markup separately from valid markup that lacks properties Google documents for rich
results. Neither command writes files, and schema markup is not claimed to increase AI
citations. See [docs/schema-generator.md](docs/schema-generator.md).

### Check a page's on-page AEO rules

```bash
omnirank aeo https://example.com/guide --root .
omnirank aeo --file public/guide.html --json
```

Evaluates twelve on-page answer-engine rules (answer first, question headings,
self-contained passages, sourced facts, real lists and tables, definition sentences, entity
consistency, freshness, author, semantic HTML, quote-ability, language) and prints each
finding with `file:line`, before/after text and an evidence tag, plus one unified diff. It
never invents copy: a missing fact becomes an `<!-- OMNIRANK-TODO: ... -->` block. It
writes nothing, and `[correlational]` findings are not claimed to cause citations. See
[docs/aeo-onpage.md](docs/aeo-onpage.md).

### Check a blog or an AI-product repository

```bash
omnirank pack blog --root content/ --gsc-csv gsc/now.csv --gsc-prev-csv gsc/before.csv
omnirank pack product --root . --robots-snippet training=block search=allow
```

Read-only. `pack blog` validates frontmatter and dates, finds duplicate slugs and date
mismatches, suggests internal links from text already in your posts, and (from an optional
Search Console CSV) lists cannibalization candidates. `pack product` builds
SoftwareApplication markup only from your manifest and `pricing.json`, checks docs health
and agent-discovery files, and shows the tradeoff of each AI-crawler category without
recommending one. See [docs/blog-pack.md](docs/blog-pack.md) and
[docs/ai-product-pack.md](docs/ai-product-pack.md).

### Apply fixes, and undo them

```bash
omnirank apply https://example.com --root .            # dry run: prints the diff, writes nothing
omnirank apply https://example.com --root . --write    # writes, journaled
omnirank undo --last --root .                          # restores the files
```

`apply` runs the same plan as `prescribe` and writes only the `mechanical` fixes located
with `exact` confidence (`inferred` with `--allow-inferred`), into `.html`/`.htm` files; on
Next.js App Router and Astro pages it writes the canonical fixes through a framework adapter,
refusing anything computed. It refuses paths outside `--root` or through symlinks, `.env`
files, keys, lockfiles and files with uncommitted changes (`--force` overrides the last).
Writes are hash-checked, atomic, all-or-nothing and journaled in `.omnirank/journal/`; a
second run writes nothing. `prescribe --write` still exits 2. See [docs/apply.md](docs/apply.md).

### Connect Google Search Console, and check your setup

```bash
omnirank connect google-cloud                                   # print the setup steps
omnirank connect gsc login --client-file ~/.config/omnirank/client.json
omnirank doctor                                                 # never prints a secret
omnirank connect gsc query --site https://example.com/ --start 2026-10-01 --end 2026-10-31 \
  --dimensions query page --json > rows.json
omnirank connect gsc report --rows rows.json                    # offline
omnirank connect gsc sitemaps submit --site https://example.com/ \
  --sitemap https://example.com/sitemap.xml                     # dry run: sends nothing
```

Reads Search Console over its REST API: properties, sitemaps, Search Analytics (paginated),
URL Inspection (with a local count that stops before Google's documented daily quota) and
offline reports. The only writes, sitemap submit and delete, are dry runs unless `--send`,
print the exact request, need `y/N` (or `--yes`), refuse on a non-interactive stdin without
`--yes`, and are logged without secrets. The Indexing API is refused for everything but
JobPosting and BroadcastEvent. Tested against mocked responses only, never a real account.
See [docs/connect/README.md](docs/connect/README.md).

### GA4, Bing Webmaster Tools, IndexNow, Yandex and Naver

```bash
omnirank connect ga4 tags --root . --expect-id G-XXXXXXXXXX    # offline tag check
omnirank connect ga4 report --property 123456789 --start 2026-10-01 --end 2026-10-31 \
  --preset ai-referrals                                         # read-only; a lower bound
OMNIRANK_BING_API_KEY=... omnirank connect bing crawl-stats --site https://example.com/
omnirank connect indexnow submit --host example.com --key KEY \
  --changed-since origin/main --sitemap public/sitemap.xml      # dry run: sends nothing
OMNIRANK_YANDEX_TOKEN=... omnirank connect yandex hosts
omnirank connect naver checklist --site https://example.com            # no network
```

GA4 is read-only (an offline tag check, Data API reports, Admin API reads; AI-assistant
referrals are a lower bound because referrers are often stripped; Measurement Protocol is
not built). Bing reads stats and submits within the live quota (dry run first). IndexNow
submits only URLs whose files changed in git and refuses mass resubmission; Google does not
use IndexNow. Yandex uses the official Webmaster API v4 with gated writes; Naver has no
official API OmniRank could verify, so `connect naver` is a checklist plus an offline
report. Nothing was run against real accounts.

### Track Search Console history and AI answers

```bash
omnirank track --since 7d                                  # Search Console: deltas vs the previous run
omnirank track ai --prompts prompts.json --estimate        # cost estimate only: no key, nothing sent
omnirank track ai --prompts prompts.json --max-cost 0.50   # estimate, then y/N, then run
omnirank track discover --gsc-csv queries.csv              # preview prompts + cost estimate
```

`track ai` uses your own Gemini, Claude, OpenAI or Perplexity API keys (environment
variables only), sends each prompt at least 5 times per engine and reports per engine,
never blended: "your brand appeared in X of Y runs", citation rate, order of first mention,
a heuristic sentiment label and run-to-run variance. It is sampled model output, not
user-panel data. A real run always prints a cost estimate from a dated pricing table, needs
`y/N` or `--yes`, and checks `--max-cost` before each call. Tested against mocked responses
only. See [docs/track.md](docs/track.md).

### More commands

Each of these is tested on fixtures and mocked APIs only. The last column says what has
**not** been run or checked; take it literally.

| Command | What it does | Writes or spends? | Not run / unverified |
|---|---|---|---|
| `omnirank keywords --gsc-csv FILE` | Striking distance, decay, cannibalization, clusters and questions from your own Search Console data; no volume is ever invented ([docs](docs/keywords.md)) | Read-only | `--property` never run against a real account |
| `omnirank brief "keyword" --serp-file serp.json` | Content brief from SERP data; heuristics, not ranking factors ([docs](docs/brief.md)) | `--serp-provider` is a **paid** call with your key: estimate, `[y/N]`, `--max-cost`, logged | Live provider calls NOT RUN |
| `omnirank logs access.log` | Which AI crawlers fetched what, from your own server logs; IPs never printed ([docs](docs/logs.md)) | Read-only, offline | No real logs tested |
| `omnirank backlinks import links.csv` | Summary of a link export you already have ([docs](docs/backlinks.md)) | Read-only, offline | Vendor column names UNVERIFIED |
| `omnirank pack entity` / `pack local` | Entity footprint and local SEO from your site files ([entity](docs/entity-pack.md), [local](docs/local-pack.md)) | Read-only, offline | Guideline sources not fetched (UNVERIFIED) |
| `omnirank report [--format html\|md\|pdf\|csv]` | Single-file report from a sweep report ([docs](docs/report.md)) | Writes one file inside `--root` | PDF needs weasyprint or wkhtmltopdf |
| `omnirank monitor [--send]` | Weekly regression check against the previous sweep ([docs](docs/monitor.md)) | Dry run by default; `--send` after confirmation | The `monitor/` Action and real GitHub/Slack calls NOT RUN |
| `omnirank portfolio <dir\|config>` | One table over many sites ([docs](docs/portfolio.md)) | Keeps history on disk | Private-host check is literal only |
| `omnirank cms wordpress read\|plan\|apply\|undo` | SEO titles, descriptions and canonicals over the WordPress REST API ([docs](docs/cms/wordpress.md)) | `apply`/`undo` write to a live site, confirmed and journaled | Mock server only; staging check NOT RUN |
| `omnirank scanner serve` | A local, rate-limited read-only web scanner ([docs](docs/scanner.md)) | Binds loopback unless `--public` | NOT DEPLOYED: no public instance exists |
| `omnirank crawl https://example.com/` | Polite site crawl with budgets, JSON/CSV/SARIF ([docs](docs/crawl.md)) | Many GET requests to the site you name (public addresses only unless `--allow-private-network`) | No real public site crawled; `--render` NOT RUN |

</details>

## Safety and trust

| Rail | What it means in practice |
|---|---|
| **Dry run by default** | `apply`, connector writes, `cms wordpress apply` and `monitor --send` change nothing without an explicit flag. `prescribe` never writes. |
| **Confirm before any write or spend** | Writes print the exact request and need `y/N` (or `--yes`); a non-interactive stdin without `--yes` is refused. `track ai` prints a cost estimate and stops at `--max-cost`. |
| **Journaled, reversible file writes** | `apply --write` is hash-checked, atomic, all-or-nothing and confined to `--root`; it refuses symlinks, `.env` files, keys, lockfiles and files with uncommitted changes. `omnirank undo` restores. |
| **Egress (SSRF) guard** | The MCP server, scanner, crawler and portfolio refuse private, loopback and cloud-metadata addresses unless `--allow-private-network`. |
| **No fabricated data** | No invented ratings, reviews, statistics or search volumes. `schema generate` lists gaps instead of filling them; `AggregateRating` without a real `ratingCount` is an error. An unevaluated gate is reported as not evaluated, never as passed. |
| **Credentials stay in the environment** | Config holds `env:NAME` pointers only; the OAuth token cache is mode 0600 and refused inside the repository; logs are redacted; `doctor` reports where a credential comes from, never its value. |
| **Read-only MCP** | `omnirank mcp` exposes no write, undo, login, connector or spending tool; paths are confined to `--root`. |
| **Evidence tags** | Every finding carries `[standard]`, `[guideline]`, `[correlational]` or `[experimental]`; the last two are never presented as causes of ranking or citation. |

**What we do not claim.** OmniRank does not promise rankings, AI citations or traffic;
no tool controls how search and answer engines rank or quote content. `llms.txt` [experimental]
is not a ranking or citation lever. Connectors were tested against mocked APIs, not real
accounts. Scores are OmniRank's own model, not a search engine's. How these rails map to
modules: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md); how to report a vulnerability:
[SECURITY.md](.github/SECURITY.md).

## Honest status: verified vs not

| Area | Verified | Not verified / not done | Roadmap |
|---|---|---|---|
| `sweep`, `prescribe`, `apply`/`undo`, `schema`, `aeo`, packs | Tests in CI on fixtures and mocked HTTP | Not checked across a broad set of real-world sites and repositories; adapters beyond HTML, Next.js and Astro not built | [items 6–9](ROADMAP.md#backlog) |
| Connectors (GSC, GA4, Bing, IndexNow, Yandex, Naver, WordPress) | Mocked contract tests | Never run against a real account | [items 10, 11, 26](ROADMAP.md#backlog) |
| `track ai` | Mocked engines, cost estimator tests | No real-provider run yet | [items 12, 22](ROADMAP.md#backlog) |
| MCP server | Scripted client over pipes | Not run with a real MCP client | [item 13](ROADMAP.md#backlog) |
| `crawl` | 55-page local fixture site | No real public site; `--render` NOT RUN | [item 19](ROADMAP.md#backlog) |
| GitHub Action, SARIF | `action.yml` and SARIF output tested | Listed on the Marketplace (OmniRank Sweep, v0.5.0); Security-tab display not verified | [item 5](ROADMAP.md#backlog) |
| Distribution | `pip install omnirank` (PyPI, v0.5.0); skill archive built by CI on tags | a clean-machine `pip install omnirank` has not been checked yet; no public scanner | [items 2, 15, 18](ROADMAP.md#backlog) |

The full plan, with a status for every item, is [ROADMAP.md](ROADMAP.md) (a plan, not a
promise).

## What it is, and what it is not

| OmniRank is | OmniRank is not |
|---|---|
| A local CLI and library that reads your HTML and source files | A hosted SaaS, rank tracker or backlink index |
| Rule-based gates with evidence tags and stated limits | A predictor of rankings or AI citations |
| A diff-first fixer for mechanical issues (canonical, schema), with undo | An automatic content writer: missing facts become TODO blocks |
| Bring-your-own-key for paid APIs, with estimates and ceilings | A source of keyword volumes or third-party traffic data |
| Free and open source (MIT code, CC BY 4.0 docs) | A replacement for editorial judgement or a browser-based performance lab (no Core Web Vitals) |

It does not send cold email, does not misuse the Google Indexing API (it refuses every type
but `JobPosting` and `BroadcastEvent`), and does not generate thin programmatic pages.

## Integrations

Only what exists in this repository; status as in the table above.

| Integration | Where | Status |
|---|---|---|
| **Claude Code** plugin and skills (`audit`, `geo-artifacts`) | [`.claude-plugin/`](.claude-plugin/plugin.json), [`skills/`](skills/), [setup](docs/claude-code-setup.md) | Shipped; skill archive on each `v*` tag |
| **Coding agents** (`AGENTS.md`, mirrored skills for Claude, Codex, Gemini, GitHub) | [`AGENTS.md`](AGENTS.md), `scripts/sync-skills.py` | Shipped; CI checks drift |
| **MCP** (stdio, read-only tools) | [docs/mcp.md](docs/mcp.md) | Built; client snippets unverified |
| **GitHub Action** (composite) and **SARIF / JUnit** | [`action.yml`](action.yml), [docs/github-action.md](docs/github-action.md) | Built; listed on the Marketplace as OmniRank Sweep |
| **Weekly monitor** Action | [`monitor/action.yml`](monitor/action.yml), [docs/monitor.md](docs/monitor.md) | Built; NOT RUN |
| **Google Search Console**, **GA4** | [docs/connect/gsc.md](docs/connect/gsc.md), [docs/connect/ga4.md](docs/connect/ga4.md) | Mock-tested |
| **Bing Webmaster**, **IndexNow** | [docs/connect/bing.md](docs/connect/bing.md), [docs/connect/indexnow.md](docs/connect/indexnow.md) | Mock-tested |
| **Yandex Webmaster**, **Naver** checklist | [docs/connect/yandex.md](docs/connect/yandex.md), [docs/connect/naver.md](docs/connect/naver.md) | Mock-tested / offline |
| **WordPress** REST API | [docs/cms/wordpress.md](docs/cms/wordpress.md) | Mock-tested |
| **Gemini, Claude, OpenAI, Perplexity** (your keys, `track ai`) | [docs/track.md](docs/track.md) | Mock-tested |

## Every gate OmniRank checks

43 gate names exist in the config schema; 18 can fail a build (error-capable) and 25 cannot
(16 warning-only, 8 info-only, one mixes warning and info). Picking `--fail-on h1 canonical
schema` is a better start than listing all 43. Full detail:
[audit-guide.md](docs/audit-guide.md#gate-reference) and
[ci-integration.md](docs/ci-integration.md#choosing---fail-on-gates--and-why-gate-on-everything-is-a-trap).

<details>
<summary><b>Gate tables</b>: SEO, AEO, GEO, structured data, security, site-level, indexability, performance, on-page</summary>

**SEO**

| Gate | Rule | Severity |
|---|---|---|
| `h1` | Exactly one `<h1>` | error |
| `canonical` | Present, absolute, self-referencing | error |
| `title-length` | Present, ≤60 characters | error if missing, warning if over |
| `description-length` | Present, ≤160 characters | error if missing, warning if over |
| `og` | `og:title` and `og:image` present | warning |
| `hreflang` | If any hreflang, an `x-default` exists | warning |
| `image-dims` | Every `<img>` has width and height | warning |

**AEO**

| Gate | Rule | Severity |
|---|---|---|
| `answer-block` | 40–60 word plain-prose element exists, no lists inside | error |
| `faq` | ≥3 pairs as `<dl>`/`<dt>`/`<dd>` or `<details>` | warning |
| `speakable` | Every `speakable.cssSelector` resolves to real markup | error |

**GEO**

| Gate | Rule | Severity |
|---|---|---|
| `llms-txt` | `/llms.txt` (not a ranking or citation lever) returns 200 — [experimental], informational: never costs score or fails a build | info |
| `llms-full` | `/llms-full.txt` returns 200 — [experimental], informational | info |
| `facts-json` | `/facts.json` returns 200 and parses | error |
| `ai-allowlist` | `robots.txt` does not `Disallow: /` any AI crawler — informational: a deliberate block is a legitimate choice | info |
| `citation-licence` | `llms.txt` contains a licence or attribution statement — [experimental], informational | info |
| `crawler-policy` | What `robots.txt` does per AI-crawler category; never recommends allowing or blocking ([crawler-policy.md](docs/crawler-policy.md)) | info (warning only for a configured mismatch) |

**Structured data**

| Gate | Rule | Severity |
|---|---|---|
| `schema` | At least one valid `application/ld+json` block with `@type` | error |
| `schema-fabrication` | `AggregateRating` has a real `ratingCount`; every `Review` has an `author` | error |
| `schema-required` | Google's rich-result properties are present for the types that need them | warning |

**Security** (four header gates are info-only inventory, never graded)

| Gate | Rule | Severity |
|---|---|---|
| `hsts` | `Strict-Transport-Security` present, `max-age` ≥ 180 days | info |
| `nosniff` | `X-Content-Type-Options: nosniff` present | info |
| `csp` | A `Content-Security-Policy` exists, by header or meta | info |
| `referrer-policy` | A `Referrer-Policy` header exists | info |
| `mixed-content` | An `https://` page requests a blockable subresource over `http://` | error |
| `mixed-content` | An `https://` page requests a passive subresource over `http://` | warning |
| `https-redirect` | The site's `http://` origin 3xx-redirects to `https://` | error |

**Site-level (cross-URL)**

| Gate | Rule | Severity |
|---|---|---|
| `duplicate-title` | Two or more crawled pages share a `<title>` | warning |
| `duplicate-description` | Two or more crawled pages share a meta description | warning |
| `noindex-in-sitemap` | A crawled `noindex` page is also listed in `sitemap.xml` | error |
| `canonical-cluster` | A canonical points at a page that itself canonicalises elsewhere | warning |
| `hreflang-reciprocity` | An `hreflang` alternate does not link back | warning |

**Indexability contradictions** (both halves come from the site's own declarations)

| Gate | Rule | Severity |
|---|---|---|
| `robots-sitemap` | A sitemap URL is `Disallow`-ed by the site's own `robots.txt` | error |
| `canonical-target` | A canonical points at a page that is noindexed, 404s/410s, or redirects | error / warning |
| `hreflang-noindex` | An `hreflang` alternate points at a page that is noindexed | error |

**Performance** (one HTTP response, no browser)

| Gate | Rule | Severity |
|---|---|---|
| `response-time` | Full response ≥ 2000 ms (warning) or ≥ 5000 ms (error); not time-to-first-byte | warning / error |
| `page-weight` | Raw HTML exceeds 500,000 bytes | warning |
| `compression` | No `gzip`/`deflate` `content-encoding` | warning |
| `render-blocking` | More than 2 blocking `<script>` tags in `<head>` | warning |

`perf` never measures Largest Contentful Paint, Cumulative Layout Shift, Interaction to Next
Paint or a Lighthouse score: OmniRank has no browser. See
[faq.md](docs/faq.md#does-omnirank-measure-core-web-vitals).

**On-page**

| Gate | Rule | Severity |
|---|---|---|
| `image-alt` | Every `<img>` has an `alt` attribute (an empty `alt=""` is never flagged) | warning |
| `heading-order` | The heading outline never skips more than one level | warning |
| `link-text` | Every link has an accessible name that is not a generic phrase | warning / info |
| `lang` | `<html>` declares a non-empty `lang` | error |

</details>

## Download and install OmniRank

From PyPI (inside a virtual environment):

```bash
pip install omnirank
```

Or run it once without installing, using `uv`:

```bash
uvx omnirank sweep https://example.com
```

To try the newest unreleased code instead, install from git:

```bash
pip install "git+https://github.com/bemoshiur/OmniRank.git#subdirectory=scripts/py"
```

<details>
<summary><b>Other ways to install</b>: Claude Code skill archive, source checkout</summary>

**Packaged skill for Claude Code, no clone required:**

```bash
curl -LO https://github.com/bemoshiur/OmniRank/releases/latest/download/omnirank-skill.zip
unzip omnirank-skill.zip -d ~/.claude/plugins/
```

The archive is built by [`scripts/build-skill-zip.sh`](scripts/build-skill-zip.sh) and
published on every `v*` tag. It contains the plugin manifest, both skills, the Python
package, JSON Schemas and the config template. Build it yourself with
`./scripts/build-skill-zip.sh` (writes `dist/omnirank-skill-<version>.zip`). See
[claude-code-setup.md](docs/claude-code-setup.md) for the real trigger phrases.

**Source checkout, for development** (Homebrew and other PEP 668-managed Pythons refuse a
bare `pip install`, so activate a venv first):

```bash
git clone https://github.com/bemoshiur/OmniRank.git && cd OmniRank
python3 -m venv .venv && source .venv/bin/activate && make install
python3 -m omnirank.cli sweep https://example.com
```

Requirements: Python 3.11 or newer (CI tests 3.11, 3.12 and 3.13). Node 22+ only for the
optional in-repo Node GEO generator.

</details>

## Use OmniRank as a CI gate

`omnirank sweep --fail-on <gates>` exits `1` when a named gate has an error-severity finding
and `0` otherwise. `--sarif` and `--junit` write the same report for code-scanning and test
dashboards, and the repository root holds a composite Action (`uses: bemoshiur/OmniRank@main`).

```yaml
jobs:
  omnirank:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install omnirank
      - run: omnirank sweep --config omnirank.config.json --fail-on h1 canonical schema facts-json
```

GitLab CI, a generic shell script and gate selection: [ci-integration.md](docs/ci-integration.md);
the Action: [docs/github-action.md](docs/github-action.md).

## Roadmap

The live plan is [ROADMAP.md](ROADMAP.md): a plan, not a promise, with no dates. The
original skill roadmap below is kept for continuity; none of these skills exist in the
installed package today (only `audit` and `geo-artifacts` do), and every target version is
directional.

| Skill | Target | What it will do |
|---|---|---|
| `aeo-onpage` | planned | Emit JSON-LD by entity type; draft AnswerBlocks and FAQs (the read-only `omnirank aeo` command covers the rule checks today) |
| `indexing` | planned | IndexNow, GSC URL Inspection, Bing Submit as a skill (the `connect` commands exist; the skill does not) |
| `offsite-entity` | planned | `sameAs` gap analysis, mention-gap detection, outreach drafts for human review |
| `measure` | planned | Rank tracking plus AI-answer testing across engines |
| `smm-content` | planned | Repurpose published pages into platform-native assets |
| `smm-publish` | planned | Gated publishing: dry run by default, human approval required |

What shipped when is in the [CHANGELOG](CHANGELOG.md): v0.4.0 added the security,
indexability-contradiction and on-page layers and `omnirank fix` (now `prescribe`); v0.5.0
added `apply`/`undo`, connectors, tracking, MCP and the commands above
([release notes](docs/RELEASE_NOTES_0.5.0.md)).

## FAQ

<details>
<summary>Does OmniRank guarantee rankings? (No.)</summary>

No. Nothing can guarantee a ranking: search and answer engines rank content using signals
no third-party tool controls. OmniRank scores a site against checkable signals those engines
are known to use and returns a prioritised list of gaps. See [faq.md](docs/faq.md).
</details>

<details>
<summary>Will llms.txt [experimental] get my site quoted by ChatGPT or Perplexity? (No: it is not a ranking or citation lever.)</summary>

No. `llms.txt` [experimental] and `llms-full.txt` follow the community
[llms.txt convention](https://llmstxt.org/) and are an agent/developer-convenience
interface, not a ranking or citation lever (Google has said it does not use them; attributed
to the owner's notes, unverified here). The licence statement records the reuse permissions
you choose; there is no evidence that publishing the files changes citations or rankings.
</details>

<details>
<summary>Is my site's data sent anywhere when I run a sweep?</summary>

No. OmniRank runs on your machine or CI runner and only requests the site you point it at.
There is no telemetry. Connectors and `track ai` call third-party APIs only when you run
them, with your own credentials.
</details>

<details>
<summary>Does OmniRank edit my site automatically?</summary>

No. `sweep` and `prescribe` never write. `apply` is a dry run unless you pass `--write`, and
then writes only located mechanical fixes, journaled so `omnirank undo` restores them.
`geo` writes only the three files it generates into the `--out` directory.
</details>

<details>
<summary>Can I run it without a config file?</summary>

Yes. `omnirank sweep <url>` and `omnirank geo <url>` work with just a URL. Without a
configured `geo.license`, `geo` states that no reuse licence is granted and prints a notice;
set one in a config to grant rights. See
[geo-artifacts-guide.md](docs/geo-artifacts-guide.md#the-citation-licence-block).
</details>

<details>
<summary>Why does my site score 0 on one layer?</summary>

Each gate's cost is capped (`min(15, 10*errors + 3*warnings)`) and divided by the layer's
own scoring surface, so a layer reaches 0 only when every one of its scoring gates is
maxed. A small layer such as `security` (two scoring gates) floors more easily than `seo`.
Details in [audit-guide.md](docs/audit-guide.md).
</details>

More answers in [docs/faq.md](docs/faq.md) and [troubleshooting.md](docs/troubleshooting.md).

## Documentation

Start at the [documentation index](docs/README.md). Most-used pages:
[getting-started](docs/getting-started.md) ·
[configuration](docs/configuration.md) ·
[audit-guide](docs/audit-guide.md) ·
[apply](docs/apply.md) ·
[schema-generator](docs/schema-generator.md) ·
[aeo-onpage](docs/aeo-onpage.md) ·
[connect](docs/connect/README.md) ·
[track](docs/track.md) ·
[mcp](docs/mcp.md) ·
[ci-integration](docs/ci-integration.md) ·
[architecture](docs/ARCHITECTURE.md) ·
[troubleshooting](docs/troubleshooting.md).

## Contributing, security and support

- **Contributing:** read [CONTRIBUTING.md](.github/CONTRIBUTING.md) first: dev setup, the
  test-first workflow and the non-negotiables (real-only data, never claiming an unevaluated
  gate passed, `env:` secrets only). Starter tasks: [docs/good-first-issues.md](docs/good-first-issues.md).
- **Governance:** [GOVERNANCE.md](GOVERNANCE.md) · **Conduct:** [CODE_OF_CONDUCT.md](.github/CODE_OF_CONDUCT.md)
- **Security:** report privately, as described in [SECURITY.md](.github/SECURITY.md).
- **Support:** [SUPPORT.md](.github/SUPPORT.md).
- **For agents:** [`AGENTS.md`](AGENTS.md) tells coding agents how to run OmniRank safely
  (`CLAUDE.md` and `GEMINI.md` are generated copies). Edit skills only in `.agents/skills/`;
  `python scripts/sync-skills.py` mirrors them and CI runs it with `--check`.

## Credits & Standards

OmniRank implements and builds on public standards and published research:

- [schema.org](https://schema.org): structured-data vocabulary
- [IndexNow](https://www.indexnow.org/): URL submission protocol
- [llms.txt](https://llmstxt.org/) [experimental] (not a ranking or citation lever): the proposal for AI-readable site indexes
- [Sitemaps XML](https://www.sitemaps.org/) and the Robots Exclusion Protocol (RFC 9309)
- [**arXiv 2311.09735**](https://arxiv.org/abs/2311.09735): *GEO: Generative Engine
  Optimization* (Princeton, KDD 2024)
- [**arXiv 2509.10762**](https://arxiv.org/abs/2509.10762): *GEO-16*, generative-engine
  optimisation criteria

Correlations from that research are observational, drawn largely from English-language
datasets, and are treated as directional. Validate empirically per site.

## Cite OmniRank

Citation metadata is in [CITATION.cff](CITATION.cff); GitHub's **Cite this repository**
button reads it.

## Contact

**S M Moshiur Rahman**, Director, Business & Operations, TICON System Limited, Dhaka

| | |
|---|---|
| 💼 LinkedIn | [in/in-moshiur](https://www.linkedin.com/in/in-moshiur/) |
| ✉️ Email | [moshiur@ticonsys.com](mailto:moshiur@ticonsys.com) |
| 🌐 Web | [ticonsys.com](https://ticonsys.com) |
| 💻 GitHub | [@bemoshiur](https://github.com/bemoshiur) |

For bugs and feature requests, use [Issues](https://github.com/bemoshiur/OmniRank/issues/new/choose)
so the answer stays searchable for the next person.

## Licence

Code is [MIT](LICENSE). Documentation and the content corpus exposed via `llms.txt`
[experimental] (not a ranking or citation lever) and `llms-full.txt` are
[CC BY 4.0](LICENSE-CONTENT).
