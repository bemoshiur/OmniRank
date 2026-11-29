# OmniRank 0.5.0 release notes

Date: 2026-11-29. Status: **prepared, not published.** No tag, PyPI upload, GitHub release,
Marketplace listing or Pages deploy has been made; see [RELEASING.md](RELEASING.md).
The authoritative list of changes is the `[0.5.0]` section of
[CHANGELOG.md](../CHANGELOG.md). This page is the short version plus what was NOT verified.

## Highlights

- **New names.** `omnirank sweep` (was `audit`) and `omnirank prescribe` (was `fix`).
  Same flags, output and exit codes. The old names still work for one more release.
- **Fixes can be written, and undone.** `omnirank apply` is a dry run by default;
  `apply --write` writes the `mechanical` fixes with hash checks, an all-or-nothing write
  and a journal, and `omnirank undo` restores from that journal. Plain HTML, Next.js App
  Router and Astro adapters refuse anything computed. `prescribe` still writes nothing.
- **CI output.** `sweep --sarif` and `--junit`, and a composite GitHub Action
  (`action.yml`, "OmniRank Sweep").
- **Schema.org.** `omnirank schema generate / validate / list`: a no-fabrication
  generator (a value is emitted only with a recorded source; the rest is listed as a gap)
  and a validator that separates "invalid" from "valid but not eligible".
- **Read-only analysis commands.** `aeo` (twelve on-page answer-engine rules, sourced
  diffs), `pack blog` / `pack product` / `pack entity` / `pack local`, `crawl` (polite
  crawler with SSRF guard on every hop), `keywords` (your own Search Console data),
  `brief`, `logs` (AI-crawler activity from your own access logs), `backlinks import`,
  `report`, `monitor`, `portfolio`, `scanner`.
- **Connectors and tracking.** `connect gsc / ga4 / bing / indexnow / yandex / naver`,
  `connect google-cloud`, `doctor`, `track` and `track ai` (your own API keys, cost
  estimate and `y/N` before any spend). Writes are dry runs unless `--send`.
- **MCP server.** `omnirank mcp`: stdlib-only, read-only tools over stdio.
- **AI crawler policy.** `sweep` reports what `robots.txt` does for training, search and
  user-triggered crawlers as `info` findings, with a dated crawler taxonomy
  (`omnirank/data/ai_crawlers.json`, checked 2026-11-29) and an optional `crawlerPolicy`
  config that turns a contradiction into a warning.
- **Security hardening.** Decoded-byte fetch limits (decompression bombs), IP-literal
  checks after IDNA normalisation, no `git status` filter execution in `apply`, and
  unsafe Unicode shown escaped in write confirmations and logs.

## Upgrade notes

- **`audit` and `fix` are deprecated aliases.** They still run, but print
  `omnirank: "audit" is now "sweep"; the old name still works for one more release.`
  (likewise for `fix`) to **stderr**. Scripts that treat any stderr output as failure
  should switch to `sweep` / `prescribe` now; the aliases go away in the next release.
- **`crawl --regex-budget` is now `--extract-budget`** (it covers CSS and XPath too).
  `crawl` was never in a release, so there is no alias; this only affects people who ran
  it from `main`.
- **Fetches accept only gzip and deflate.** Requests send
  `Accept-Encoding: gzip, deflate`; a response in `br`, `zstd` or a stacked encoding
  (`gzip, br`) is refused without decoding and the page is reported as not fetched
  (this applies to `omnirank mcp` too). Byte limits now count decoded bytes.
- **Scores can shift.** The llms.txt [experimental] (not a ranking or citation lever)
  gates and the AI-allowlist gates are now `info`, so a site missing only those files
  scores higher than under 0.4.0; `llms-txt`, `llms-full` and `ai-allowlist` in
  `failOn` can no longer fail a build. Scores from 0.4.0 and 0.5.0 are not comparable.
- **`crawlers.allowAI` is deprecated** (it was never read). Use `crawlerPolicy`.
- **Exit codes.** `schema generate --page` and `schema validate <url>` exit 2 (not 1)
  when the page cannot be fetched; `apply` exits 2 when nothing could be fetched.
- Python 3.11 or newer is still required.

## Not verified / needs real accounts

Copied from [ROADMAP.md](../ROADMAP.md) and the CHANGELOG. Everything below was tested only
against fixtures, mocks, fakes or a scripted client:

- **PyPI / clean install:** the package is not on PyPI; a clean-machine `pip install` /
  `uvx omnirank` from PyPI has not been done (a local wheel install was smoke-tested, below).
- **GitHub Action:** not published to the Marketplace; the SARIF display in the GitHub
  Security tab has not been seen on a real repository. The `monitor/` Action and its real
  GitHub issue / Slack calls are NOT RUN.
- **Search Console (`connect gsc`, `track`, `keywords --property`, `track discover`):**
  never run against a real Google account or property; service-account signing (needs the
  optional `cryptography` package) is untested against Google.
- **GA4, Bing, IndexNow, Yandex, Naver connectors:** mocked contract tests only; never run
  against a real account. Yandex's auth scheme word and the Naver details are UNVERIFIED.
- **`track ai`:** mocked APIs only; no real multi-run report generated; Perplexity prices
  and several response details are UNVERIFIED.
- **`brief`:** live Serper / DataForSEO smoke test NOT RUN; Serper endpoint, header and
  price UNVERIFIED.
- **MCP server:** tested with a scripted client over pipes; never run inside Claude Code,
  Codex or Gemini CLI, so the client config snippets are unverified.
- **`crawl`:** a 55-page local fixture and mocks only; no real public site crawled.
  `--render` is NOT RUN against real Playwright/Chromium, and whether Chromium's own
  speculative connections are contained is UNVERIFIED.
- **`logs`, `connect ga4 ai-referrals`:** no real logs or GA4 property; Cloudflare and
  Vercel field names checked against vendor docs, not a live export.
- **`backlinks import`, `pack entity`, `pack local`:** vendor export column names and
  Google guideline URLs UNVERIFIED; no real exports.
- **`cms wordpress`:** mock server only; real staging-site check NOT RUN; Yoast and Rank
  Math meta keys UNVERIFIED.
- **`scanner`:** built, NOT DEPLOYED; badge rendering by real clients untested.
- **Crawler taxonomy:** Bingbot is UNVERIFIED; Google's statement about llms.txt [experimental] (not a
  ranking or citation lever) is attributed
  to the owner's notes, not read on Google's page.
- **Pages site:** GitHub Pages deployment UNVERIFIED (not known to be enabled).
- **Launch checklist:** every off-repo launch item is NOT DONE.

## Locally built artifacts (not published)

Built on 2026-11-29 from this branch. `python -m build` and `twine` could not be installed
in the build sandbox (PyPI unreachable, and the install was not permitted), so the wheel
and sdist below were produced by a **stdlib-only fallback builder** that mirrors
`scripts/py/pyproject.toml` (same files, package data and entry point; Metadata 2.1).
They are for local smoke testing only. **Publish the artifacts built by
`.github/workflows/release.yml` (`python -m build` + `twine check --strict`), not these;**
their bytes and hashes will differ. The wheel and sdist below are byte-reproducible
(fixed timestamps); the skill zip is not (`zip` stores build-time mtimes).

| File | Size (bytes) | sha256 |
|---|---|---|
| `omnirank-0.5.0-py3-none-any.whl` | 675699 | `73c9997d7fe0ad351c7d9d27c92f110d3ee271d467f83161d51d06800d97f167` |
| `omnirank-0.5.0.tar.gz` | 571901 | `75028191c35089f1950d1dacecbda57723fab8117c9885c63ced33de12c101c7` |
| `omnirank-skill-0.5.0.zip` | 735002 | `d54b8e574884367f72092d7e1fd495e546eaef75b860862dfb14909a9627e20d` |

Contents checked: the wheel holds every `omnirank/**.py` module plus
`omnirank/data/ai_crawlers.json`, `omnirank/data/ai_referrers.json` and
`omnirank/schemas/omnirank.config.schema.json`, and an `omnirank` console script; the
sdist holds the same plus `PKG-INFO`, `pyproject.toml`, `README.md` and `LICENSE`. The
repository-level `templates/` and `schemas/report.schema.json` are not part of the Python
package (no module reads them); they ship in the skill zip.

Smoke test (fresh venv, wheel installed with `--no-deps`; dependencies supplied from a
local copy because PyPI was unreachable): `omnirank --version` prints `omnirank 0.5.0`;
`omnirank --help` lists all 24 subcommands; `omnirank doctor` exits 0 (0 problems);
`omnirank sweep` against the `scripts/fixtures/demo-site` fixture served through a
mocked HTTP transport (no network, no local port) exits 0 and writes a report, including
the crawler-policy section from the packaged taxonomy; `omnirank mcp --help` works, and an
`initialize` + `tools/list` exchange over stdio returns server version 0.5.0 and its tool
list. `twine check`: NOT RUN (twine unavailable).
