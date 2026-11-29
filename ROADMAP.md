# Roadmap

This is a plan, not a promise. Nothing here is a guarantee of what will ship, in which
order, or when. There are no dates; items change or drop as evidence and capacity change.
The status column reflects what the git history and tests in this repository currently
show, nothing more.

Status words: **done** (shipped and tested), **in progress** (partly shipped or being
worked on), **planned** (not started).

## Evidence tags

Every finding OmniRank reports carries one tag:

- `[standard]` required by a specification or search-engine documentation (robots, sitemap,
  canonical, valid JSON-LD).
- `[guideline]` stated in official documentation but advisory.
- `[correlational]` studies show an association only (freshness, semantic HTML, brand
  mentions).
- `[experimental]` no solid evidence (for example llms.txt (not a ranking or citation lever) as a citation lever).

`[correlational]` and `[experimental]` items are never presented as causes of ranking or
citation.

## Backlog

| # | Item | Status | What the repository shows |
|---|---|---|---|
| 0 | Baseline recorded in `docs/BASELINE.md` | in progress | Baseline committed; the demo-site audit is unmeasured |
| 1 | Command renames (sweep, prescribe, then others) | in progress | `sweep`, `prescribe` and `apply` exist, `audit` and `fix` are deprecated aliases; the other names are not implemented |
| 2 | Package metadata for `uvx omnirank` | in progress | Package metadata and install docs committed (`pyproject.toml`, `tests/test_packaging.py`); not published to PyPI; clean-machine install not verified |
| 3 | `AGENTS.md`, mirrored skills, sync script | done | `AGENTS.md`, `.agents/skills/` and `scripts/sync-skills.py` with a drift check |
| 4 | Community files, labels, starter issues | in progress | Governance, this roadmap, `.github/labels.yml` and starter-issue drafts are committed; the labels and issues are not yet created on GitHub |
| 5 | GitHub Action, SARIF and JUnit output | in progress | `sweep --sarif/--junit` and a composite `action.yml` are committed with tests; not published to the GitHub Marketplace; SARIF display in the Security tab not verified on a real repository |
| 6 | Schema generator suite and validators | in progress | `omnirank schema generate/validate/list` cover the full catalog in the plan table (core types plus Product, software, LocalBusiness, Service, Event, media, Course, JobPosting, Recipe, Book, Movie, Dataset, FAQPage/HowTo as content structure, QAPage, DiscussionForumPosting, Review, TechArticle/APIReference/WebAPI, Speakable `[experimental]`) with tests; eligibility tables exist only for types Google documents; there is no CLI path that writes generated markup into a site (JSON-LD injection exists only as the adapters' Python API, see item 7) |
| 7 | `apply --write` with undo, framework adapters | in progress | `omnirank apply` (dry run by default, `--write` journaled, hash-checked and all-or-nothing) and `omnirank undo` exist with idempotency and round-trip tests; framework adapters for plain HTML, Next.js App Router (`metadata` export, JSON-LD script) and Astro (page `<head>` or layout props) turn title, description, canonical, Open Graph, robots, lang and JSON-LD edits into source edits with refusal on anything computed; `apply` routes the canonical fixes on Next.js and Astro pages through them, and the other edits are a Python API with no CLI flag yet; `prescribe --write` still exits 2 |
| 8 | AEO on-page rewriter | in progress | `omnirank aeo <url|--file PATH> [--root .] [--json]` checks the 12 on-page rules and prints findings with `file:line`, before/after text, an evidence tag and one unified diff; rewrites only move, trim or restate text already on the page and missing facts become `OMNIRANK-TODO` blocks (a test asserts no content word is added). It writes nothing; routing the diff through `omnirank apply` (`drafted` tier) is not built; heuristics are English and Bengali oriented and read static HTML only |
| 9 | Blog and AI-product packs | in progress | `omnirank pack blog` (frontmatter, dates, links, clusters, feeds, images, archives, refresh warning, optional Search Console CSV for cannibalization and decay) and `omnirank pack product` (SoftwareApplication from the real manifest, docs health, agent discovery, trust pages, AI-crawler tradeoff view with an unverified minimal token table) exist, are read-only and have tests on fixtures; the Search Console API, OG-image generation, WordPress content are not built (the dated crawler taxonomy of item 14 now backs the pack) |
| 10 | Connect: Search Console, setup helper, `doctor` | in progress | `omnirank connect gsc` (sites, sitemaps list/get/submit/delete with dry-run writes, y/N and an action log, Search Analytics with `startRow` pagination, URL Inspection with a local daily quota count, offline derived reports, verification-token instructions, Indexing API refusal), `connect gsc login` (Desktop OAuth, token cache outside the project, mode 0600), `connect google-cloud` and `omnirank doctor` exist with mocked contract tests; never run against a real Google account; service-account signing needs the optional `cryptography` package and is untested against Google; the OAuth device flow is refused for Search Console because Google does not offer its scopes there |
| 11 | Connect: GA4, Bing, IndexNow, Yandex, Naver | helpers done; real-account verification not run | `omnirank connect ga4` (offline tag check; read-only Data API presets incl. AI referrals as a lower bound; Admin API data streams and key events; no Measurement Protocol), `connect bing` (API key from the environment, stats, crawl issues, inbound links, quota-aware sitemap/URL submission, GSC import guidance) and `connect indexnow` (key, root-confined key file, git-diff changed URLs through the locator, 10,000-URL chunks, mass-resubmit cap) exist with mocked contract tests; `connect yandex` (official Webmaster API v4: hosts, summary, sitemaps, verification instructions, gated add-host/verify/add-sitemap; auth scheme word UNVERIFIED) and `connect naver` (guided checklist plus offline readiness report; no Naver API found, Naver details UNVERIFIED) also exist; all connectors tested against mocks only and never run against a real account |
| 12 | Track: Search Console history, BYOK AI tracking | tracker built; real-run verification not done | `omnirank track [--since 7d]` saves read-only Search Console snapshots in `.omnirank/history/` and prints deltas from stored numbers; `omnirank track ai` (Gemini, Claude, OpenAI, Perplexity with your own keys) reports per engine mention rate, citation rate, order of first mention, heuristic sentiment, competitor co-mentions, run-to-run variance and cross-engine source overlap, with a cost estimate before any spend, `y/N`, and a `--max-cost` ceiling. Tested only against mocked APIs; no "5-run report" from real engines has been generated yet; the Perplexity prices and several response details are UNVERIFIED |
| 13 | MCP server | server built; real-client verification not done | `omnirank mcp [--root DIR] [--allow-private-network]`: a stdlib-only, read-only MCP server over stdio (legacy `initialize` and the 2026-07-28 per-request protocol) exposing `sweep`, `prescribe`, `apply_preview` (dry run only), `schema_generate/validate/list`, `aeo`, `pack_blog`, `pack_product`, offline presence-only `doctor`, `track_estimate` and confined `naver_check`; no write, undo, connector or spending tool. Paths confined to the root, SSRF-guarded fetches, schema-checked arguments, clean stdout. Tested with a scripted client over pipes; never run with Claude Code, Codex or Gemini CLI, so the client snippets are unverified |
| 14 | Crawler-taxonomy guardrail, llms.txt [experimental] (not a ranking or citation lever) reframed | in progress | Dated taxonomy `omnirank/data/ai_crawlers.json` (checked 2026-11-29; 19 entries read on official pages, Bingbot UNVERIFIED); `sweep` reports robots.txt per category (training/search/user fetch) as informational `crawler-policy` findings that never fail a build or recommend either way; config `crawlerPolicy` with a warning on mismatch; `sweep --crawler-snippet` prints a snippet to stdout; llms.txt is `[experimental]` and info-only everywhere. robots.txt is advisory and checking real behaviour needs the log analyzer (item 20, not built); Bytespider, Cohere and others are not in the table; Google's llms.txt statement is unverified here |
| 15 | Pages site, comparison page | planned | |
| 16 | Launch checklist | planned | |
| 17 | Consulting call-to-action in reports | planned | |
| 18 | No-install web scanner | planned | |
| 19 | Crawler parity (large crawls, optional JS render) | planned | |
| 20 | AI-bot log analyzer, GA4 AI-referral attribution | planned | |
| 21 | First-party keyword engine from Search Console | planned | |
| 22 | Tracker upgrades, cost estimator | planned | The cost estimator shipped with item 12; prompt discovery from Search Console queries is not built |
| 23 | Content brief and scoring | planned | |
| 24 | Reports, weekly monitor Action, portfolio mode | planned | |
| 25 | Backlink and entity helper, local pack | planned | |
| 26 | First CMS connector | planned | |
| 27 | "State of GEO" benchmark | planned | |

Want to help? See [docs/good-first-issues.md](docs/good-first-issues.md) and
[CONTRIBUTING.md](.github/CONTRIBUTING.md). Decisions follow [GOVERNANCE.md](GOVERNANCE.md).
