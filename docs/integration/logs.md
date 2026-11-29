# Integration notes: task `logs` (backlog 20, B3 + B4)

Branch `feat/s5-logs`. For the controller to fold into the shared files during integration.

## (a) CHANGELOG `[Unreleased]` → `### Added`

```markdown
- `omnirank logs FILE... [--format auto|combined|common|cloudflare|vercel|json] [--root DIR]
  [--ip-ranges [TOKEN=]FILE] [--keep-query] [--top N] [--json]` — AI-crawler activity from
  your own access logs (nginx/Apache combined and common, Cloudflare Logpush NDJSON, Vercel
  log-drain NDJSON; gzip detected by magic bytes). Per crawler: hits, unique URLs, status
  codes, hits per day, most-crawled paths, wasted crawl (redirects, 4xx, 5xx, parameter URLs)
  and hits by purpose (training / search / user-fetch). Streaming with line, byte, time and
  gzip-expansion budgets; malformed, binary and oversized lines are counted, never guessed;
  conservative format detection. Every count is labelled "claimed by user-agent"; an
  optional check against operator-published IP ranges marks hits verified or mismatched
  (reverse DNS is not built). IP addresses are never printed; query strings are dropped by
  default and e-mail addresses / token-like segments masked. Read-only and offline.
  Vercel requests are counted once per request (function output repeats them); memory is
  bounded (100,000 tracked paths per crawler, bounded auto-detection). The crawler token
  table is still the UNVERIFIED one from `packs/crawlers.py`.
- `omnirank connect ga4 ai-referrals --property ID [--since 28d] [--json]` — sessions,
  engaged sessions and key events from AI-assistant referrers (data/ai_referrers.json) next
  to the Organic Search trend for the window ending yesterday: totals, per assistant, AI
  sessions per 100 organic sessions, first half vs second half. Two read-only `runReport`
  calls; always a LOWER BOUND. The existing `report --preset ai-referrals` is unchanged.
```

## (b) README / ROADMAP / AGENTS.md text

README, command list (next to `track`):

```markdown
- `omnirank logs access.log` — which AI crawlers fetched what, from your own server logs
  (counts are claimed by user-agent unless checked against operator IP ranges; IPs are
  never printed). See [docs/logs.md](docs/logs.md).
- `omnirank connect ga4 ai-referrals --property ID` — AI-assistant referrals next to the
  Organic Search trend (a lower bound). See [docs/connect/ga4.md](docs/connect/ga4.md).
```

docs/README.md, "Pages" table, after the `track.md` row (not edited on this branch to avoid
conflicts with other tasks):

```markdown
| [logs.md](logs.md) | `omnirank logs`: AI-crawler hits from your access logs (nginx/Apache, Cloudflare, Vercel, gzip), per-bot frequency and wasted crawl, user-agent claims vs operator IP ranges, privacy rules, budgets |
```

ROADMAP: mark backlog item 20 (B3 log analyzer, B4 GA4 AI-referral attribution) as shipped
(unreleased), with the open items: dated crawler taxonomy reconciliation (one-line change in
`omnirank/logs/bots.py::taxonomy()`), reverse-DNS verification not built, Cloudflare/Vercel
field names checked against the vendor docs on 2026-11-29 but not against a live export, no
real logs or GA4 property tested (NOT RUN).

AGENTS.md (command list for agents):

```markdown
- `omnirank logs FILE... --json` — read-only, offline AI-crawler log report (exit 0 ok,
  1 a file was TRUNCATED by a budget, 2 usage error). Files must be inside `--root`.
- `omnirank connect ga4 ai-referrals --property ID --json` — read-only GA4 Data API,
  AI referrals vs Organic Search (LOWER BOUND; exit 1 when TRUNCATED).
```

## (c) CLI registration summary

- `scripts/py/omnirank/cli.py`: `add_logs_parser(sub)` from `omnirank.logs.runner` after the
  MCP parser, and a `if args.command == "logs": return run_logs(args)` dispatch branch
  (7 added lines; nothing else changed).
- `scripts/py/omnirank/connect/runner_more.py` (additive edit approved by the controller): one handler `_ga4_ai_referrals` (lazy-imports
  `connect/runner_ga4_ai.py`), one `GA4` dict entry and one `add_parser` call inside
  `add_parsers` (additive; the dispatch dict was the only way to add a `connect ga4`
  subcommand). `connect/ga4.py` itself is NOT edited: the new logic is in
  `connect/ga4_ai.py`, reusing `Ga4Client.run_report`, `preset()`, `load_ai_referrers()`,
  `ai_referral_summary()` and `LOWER_BOUND_CAVEAT`.
- New modules: `omnirank/logs/{__init__,parse,bots,privacy,ipranges,paths,analyze,runner}.py`,
  `omnirank/connect/{ga4_ai,runner_ga4_ai}.py`. No new dependencies, no data files.
- MCP: both commands are read-only and could be allow-listed by the controller (`logs` reads
  local files under the root; `connect ga4 ai-referrals` needs Google credentials). Not added
  on this branch.
- Crawler-taxonomy reconciliation: when `omnirank/crawlers.py` + `data/ai_crawlers.json`
  merge, change only `omnirank/logs/bots.py::taxonomy()` (and `taxonomy_checked_on()`); the
  tests in `tests/test_logs_analyze.py::test_the_taxonomy_comes_through_one_adapter...`
  assert `checked_on is None` and will need updating to the dated table's value.
