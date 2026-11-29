# OmniRank documentation

Every page here is verified against the v0.1.1 source in `scripts/py/omnirank/`,
`schemas/`, and `skills/` — flags, gate ids, severities, and defaults are transcribed from
code and JSON Schema, not recalled from memory, and every command shown was actually run.
Where a claim could not be verified, it was left out rather than guessed.

New here? Start with the [project README](../README.md) (what OmniRank is and is not,
quickstart, safety rails, verified-vs-not status), then
[getting-started.md](getting-started.md).

## Pages

| Page | What it covers |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | How the modules fit: the Source → Sweep → Prescribe → Apply → Track pipeline, connectors, MCP and the safety rails (Mermaid) |
| [GITHUB_SETUP.md](GITHUB_SETUP.md) | Repository description, topics, social preview and Discussions settings, with the `gh` commands to apply them |
| [getting-started.md](getting-started.md) | Zero-to-first-audit: install, run one audit, read the result, exit codes |
| [configuration.md](configuration.md) | Every `omnirank.config.json` field, generated from the JSON Schema, with a complete example |
| [audit-guide.md](audit-guide.md) | The `audit` skill and CLI in depth: every gate, the scoring formula, a worked example |
| [fix-preview.md](fix-preview.md) | `omnirank prescribe`: the two-axis fix model, what is fixable today, and why this release writes nothing |
| [apply.md](apply.md) | `omnirank apply` and `omnirank undo`: dry run by default, what `--write` refuses, the journal, undo, exit codes |
| [schema-generator.md](schema-generator.md) | `omnirank schema generate`, `list` and `validate`: the no-fabrication gate, the full type catalog, sources, gaps, eligibility limits |
| [blog-pack.md](blog-pack.md) | `omnirank pack blog`: frontmatter and date checks, link suggestions, feeds, refresh warning, Search Console CSV input |
| [ai-product-pack.md](ai-product-pack.md) | `omnirank pack product`: SoftwareApplication from the real manifest, docs health, agent discovery, AI-crawler tradeoffs |
| [connect/README.md](connect/README.md) | `omnirank connect` and `omnirank doctor`: dry-run writes, y/N, the action log, redaction, credential locations |
| [connect/gsc.md](connect/gsc.md) | `omnirank connect gsc`: sites, sitemaps, Search Analytics, URL Inspection quota, offline reports, verification helper, Indexing API rule |
| [connect/google-cloud.md](connect/google-cloud.md) | Guided Google Cloud setup and the OAuth scopes used |
| [connect/ga4.md](connect/ga4.md) | `omnirank connect ga4`: offline tag check, read-only Data API reports (AI referrals as a lower bound), Admin API reads |
| [connect/bing.md](connect/bing.md) | `omnirank connect bing`: API key handling, crawl/query/page stats, crawl issues, backlinks, quota-aware URL submission |
| [connect/indexnow.md](connect/indexnow.md) | `omnirank connect indexnow`: key, key file, changed-URL submission from git (Google does not use IndexNow) |
| [connect/yandex.md](connect/yandex.md) | `omnirank connect yandex`: OAuth token handling, hosts, summary, sitemaps, verification helper (never claims success), gated writes |
| [connect/naver.md](connect/naver.md) | `omnirank connect naver`: guided checklist and offline readiness report (no Naver API is used) |
| [track.md](track.md) | `omnirank track` (Search Console snapshots and deltas) and `omnirank track ai` (BYOK AI-answer tracking: cost estimate first, y/N, spending ceiling, per-engine numbers, never blended) |
| [logs.md](logs.md) | `omnirank logs`: AI-crawler hits from your access logs (nginx/Apache, Cloudflare, Vercel, gzip), per-bot frequency and wasted crawl, user-agent claims vs operator IP ranges, privacy rules, budgets |
| [keywords.md](keywords.md) | `omnirank keywords`: striking distance, decay, cannibalization, query clusters and questions from your own Search Console data (no paid index, no invented volume) |
| [brief.md](brief.md) | `omnirank brief`: content brief and own-page score from a SERP file or your own Serper/DataForSEO key (paid call: estimate, y/N, log); `[experimental]` heuristics |
| [backlinks.md](backlinks.md) | `omnirank backlinks import`: GSC / Bing / Ahrefs Webmaster Tools / generic link export summary (no link index, no network) |
| [entity-pack.md](entity-pack.md) | `omnirank pack entity`: sameAs coverage, name/description consistency, manual presence checklist, outreach starting list |
| [local-pack.md](local-pack.md) | `omnirank pack local`: NAP consistency, hours, LocalBusiness proposal via the schema gate, review-markup safety, manual GBP checklist |
| [report.md](report.md) | `omnirank report`: single-file HTML, Markdown, PDF or Looker-Studio CSV from a sweep report; branding options; the consulting line |
| [monitor.md](monitor.md) | `omnirank monitor` and the `monitor/` composite Action: regression check, dry-run GitHub issue / Slack notification (Action NOT RUN) |
| [portfolio.md](portfolio.md) | `omnirank portfolio`: roll-up over many sites under site, time and sample caps |
| [cms/wordpress.md](cms/wordpress.md) | `omnirank cms wordpress`: read, plan, confirmed apply and undo through the WordPress REST API (mock-tested; staging check NOT RUN) |
| [mcp.md](mcp.md) | `omnirank mcp`: read-only MCP server over stdio (allow-listed tools, path confinement, SSRF rules, protocol notes, unverified client snippets) |
| [scanner.md](scanner.md) | `omnirank scanner`: public read-only web scanner service and README badge (safety model, API, budgets, rate limits; NOT DEPLOYED) |
| [crawl.md](crawl.md) | `omnirank crawl`: polite site crawler (robots.txt, rate limit, budgets, SSRF guard), redirect chains, broken links, orphans, duplicates, hreflang, link graph, custom extraction, JSON/CSV/SARIF; `--render` NOT RUN against a real browser |
| [aeo-onpage.md](aeo-onpage.md) | `omnirank aeo`: the 12 on-page answer-engine rules, sourced diff proposals, the no-invented-copy rule, TODO blocks, limits |
| [crawler-policy.md](crawler-policy.md) | AI-crawler policy in `sweep`: dated taxonomy, per-category robots.txt state, `crawlerPolicy`, `--crawler-snippet` |
| [geo-artifacts-guide.md](geo-artifacts-guide.md) | Generating `llms.txt` [experimental] (not a ranking or citation lever) / `llms-full.txt` / `facts.json`, the OpenNext/CloudFront 403 trap, verifying production |
| [ci-integration.md](ci-integration.md) | GitHub Actions, GitLab CI, and shell examples; choosing `--fail-on` gates without gating on inert or warning-only ones |
| [claude-code-setup.md](claude-code-setup.md) | Installing as a Claude Code plugin (ZIP or clone) and the real trigger phrases for each skill |
| [troubleshooting.md](troubleshooting.md) | Real error text for the most likely failures, with the fix for each |
| [faq.md](faq.md) | 16 direct, honest answers — including what OmniRank does not do |
| [launch-checklist.md](launch-checklist.md) | Off-repo launch tasks as a manual checklist (every item NOT DONE) |
| [state-of-geo/README.md](state-of-geo/README.md) | State of GEO benchmark: method, dataset schema, aggregator (no data collected) |
| [site/](site/) | Source of the static project site (`python scripts/build-site.py`; GitHub Pages deployment UNVERIFIED) |

## Project assets

| Path | What it is |
|---|---|
| [assets/logo.svg](assets/logo.svg), [logo-dark.svg](assets/logo-dark.svg), [logo-light.svg](assets/logo-light.svg), [logo-mark.svg](assets/logo-mark.svg), [favicon.svg](assets/favicon.svg) | Logo mark and wordmark (adaptive, dark-background and light-background variants) and the favicon |
| [assets/terminal/](assets/terminal/) | Real CLI captures (`scripts/capture-terminal.py`) and the static SVGs drawn from them (`scripts/render-terminal-svg.py`) |
| [assets/demo-sweep.svg](assets/demo-sweep.svg), [demo-prescribe-apply.svg](assets/demo-prescribe-apply.svg), [demo-geo.svg](assets/demo-geo.svg) (+ `.gif`) | Animated replays of those captures (`scripts/render-terminal-animation.py`) |
| [assets/hero.svg](assets/hero.svg), [assets/social-preview.svg](assets/social-preview.svg) | Banner and the social-preview source; upload steps in [GITHUB_SETUP.md](GITHUB_SETUP.md) |

## Reading order, by what you're doing

**Auditing a site once, no CI, no repo integration:**
1. [getting-started.md](getting-started.md) — install and run your first audit
2. [audit-guide.md](audit-guide.md) — understand every finding and the score
3. [faq.md](faq.md) — the honest boundaries (what a score does and doesn't mean)

**Wiring OmniRank into CI as a build gate:**
1. [getting-started.md](getting-started.md) — confirm it runs locally first
2. [configuration.md](configuration.md) — commit a real `omnirank.config.json`, especially `audit.failOn`
3. [audit-guide.md](audit-guide.md) — read the gate reference and scoring section before picking gates
4. [ci-integration.md](ci-integration.md) — the actual workflow YAML and `--fail-on` guidance
5. [geo-artifacts-guide.md](geo-artifacts-guide.md) — if generating GEO artifacts as part of the build, the `prebuild`-hook trap that silently ships a stale corpus
6. [troubleshooting.md](troubleshooting.md) — keep this open for the first few red builds

**Contributing to OmniRank itself:**
1. [CONTRIBUTING.md](../.github/CONTRIBUTING.md) — dev setup, the checks CI runs, and the non-negotiables: real-only data,
   no claiming an unevaluated gate passed, `env:` secrets only, permanent finding ids,
   test-driven development
2. [audit-guide.md](audit-guide.md) and [geo-artifacts-guide.md](geo-artifacts-guide.md) —
   the current behaviour a change must not silently break
3. [configuration.md](configuration.md) — the schema a new field must extend correctly
   (`additionalProperties: false` everywhere — a new field needs a schema change, not just
   a code change)
4. [claude-code-setup.md](claude-code-setup.md) — how the skill is packaged, if the change
   touches `skills/` or `.claude-plugin/`

## What this documentation is not

It is not marketing copy. Every "is not" statement in `README.md`'s "What it is, and what
it is not" section is upheld here too — nothing in these pages claims OmniRank forces
rankings, sends outreach, submits to indexing APIs beyond their real scope, or generates
unreviewed content. Where the code has a gap — a gate that's schema-validated but not yet
wired in, a config field that's accepted but not yet consumed — these pages say so
explicitly rather than describing the intended behaviour as if it already shipped.
