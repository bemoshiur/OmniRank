# Tracking (`omnirank track`)

Unreleased (newer than v0.4.0). Two parts:

- `omnirank track`: saves a Search Console snapshot (read-only) and prints what changed since
  the previous run.
- `omnirank track ai`: asks AI answer engines a fixed set of prompts with **your own API
  keys** and reports, per engine, how often your brand appears. It spends your money, so it
  always prints a cost estimate first and asks before it sends anything.

```bash
omnirank track --since 7d                                   # Search Console deltas
omnirank track ai --prompts prompts.json --estimate         # cost only: no key, nothing sent
omnirank track ai --prompts prompts.json                    # estimate, then y/N, then run
omnirank track ai --report 2026-11-29-0a1b2c3d              # re-print a saved run (offline)
omnirank track ai --resume 2026-11-29-0a1b2c3d              # finish a stopped run
```

Both write only inside `<root>/.omnirank/` (git-ignored; `omnirank doctor` checks the
`.gitignore` entry). A `.omnirank` folder or sub-folder that is a symlink, or one that
resolves outside the project, is refused. Files are written atomically (temporary file, then
rename) and are never followed through a symlink.

## Search Console history: `omnirank track`

| Flag | Default | Meaning |
|---|---|---|
| `--since Nd` | `7d` | Window length, 1d to 480d |
| `--end YYYY-MM-DD` | 3 days before today | Last day of the window. Search Console data arrives a few days late. The 3-day default is an assumption, not a figure Google publishes; pick your own end date with this flag |
| `--site PROPERTY` | `indexing.gscProperty` in the config | `https://example.com/` or `sc-domain:example.com` |
| `--top N` | 10 | Number of movers to list (1-100) |
| `--root`, `--config`, `--json` | | As for other commands |

It needs read access to Search Console, set up as in [connect/gsc.md](connect/gsc.md)
(`omnirank connect gsc login`, or `OMNIRANK_GOOGLE_ACCESS_TOKEN`). It makes three read-only
Search Analytics queries: the property totals, the top 1,000 queries and the top 1,000 pages
by clicks. The result is stored as
`.omnirank/history/gsc-<property hash>-<end>-<N>d.json` with `schema`
`omnirank.track.gsc-snapshot` and `version` 1.

The deltas compare the new snapshot with the latest saved snapshot for the **same property
and the same window length** that ends earlier:

```
Search Console https://example.com/ 2026-11-20..2026-11-26 (7 days, web)
  compared with the previous run's snapshot 2026-11-13..2026-11-19
  clicks 112 (+12 vs previous run)
  impressions 3900 (-100 vs previous run)
  CTR 2.87% (+0.37 percentage points)
  average position 11.9 (-0.6; lower is better) — Search Console reports an average over impressions, not an exact daily rank
```

- Every change is the difference of two stored numbers.
- The first run prints "No previous snapshot" and saves a baseline. It shows no change at all.
- A query or page that is in only one snapshot's top list is counted as new or dropped,
  never as a change from 0.
- If the two windows overlap, the report says by how many days.
- A saved snapshot that is unreadable, belongs to another property or window, or holds a
  non-finite number (NaN or infinity) is skipped with a note; it is never compared.
- Query and page text comes from Search Console, so control characters are removed before
  it is printed.
- Run it weekly, by hand or from a scheduler you control.
- Search Console position is an average, not a daily rank. This is the free form of rank
  tracking (spec item B8); no SERP API is used.

## AI answer tracking: `omnirank track ai`

### What it measures, and what it does not

OmniRank sends each prompt to each engine's API several times, with web search or
grounding switched on. For every engine it reports these numbers separately:

- **Mention rate:** "your brand appeared in X of Y runs". The brand is `site.name` (or
  `--brand`), plus `site.legalName` and `track.brandAliases`. Matching ignores case and
  counts whole words only, so "Acme" does not match "Acmeology". Text is NFC-normalized.
  A letter, vowel sign or digit right after the name continues the word, so a longer word
  is never a mention, in any script.
  - **Bengali:** Bengali attaches case endings directly to a name. For a name written in
    Bengali script, one common ending may follow it: র, ের, এর, কে, রে, তে, ে, য়, য়ে, এ,
    দের, রা, ও, ই, টি, টা, টির, টার, গুলো, গুলি, গুলোর, গুলির. So অ্যাকমির, অ্যাকমিকে and
    অ্যাকমিতে count, but অ্যাকমিওলজি does not. This list is a [heuristic] made by hand from
    common grammar. It is UNVERIFIED against a corpus and lives in
    `track/constants.py`.
  - **Not covered:** stacked endings (অ্যাকমিকেই), spelling variants, transliterations
    ("Acme" written as অ্যাকমি) and other Indic scripts' endings. Add those forms to
    `track.brandAliases`. Latin names stay strict: "Acmes" is not "Acme"; add "Acmes" as an
    alias if you want it counted.
- **Citation rate:** the share of runs whose cited sources include your site. Your site is
  the host of `site.url`, its sub-domains and `track.brandDomains`. The rate is counted only
  over runs where the API returned citation data. If an engine never returns citations, the
  rate is **n/a**; it is never guessed.
- **Order of first mention:** among the tracked names that appear (your brand and your
  competitors), the position at which your brand is first named: 1 means named first. This
  is not a search ranking.
- **Sentiment [heuristic]:** counts a short English and Bengali word list in the sentences
  that name your brand. The label is positive, negative, mixed or neutral. It does not
  handle negation or sarcasm.
- **Competitor co-mentions:** for each competitor (the top-level `competitors` list or
  `--competitor`), how many runs named it, and how many of those also named you.
- **Run-to-run variance:** per prompt, the sample variance of "brand mentioned" (0 or 1)
  across the runs. The report shows the mean over prompts and the number of prompts whose
  answers changed between runs.
- **Cross-engine source overlap:** the Jaccard index of the cited domains for each pair of
  engines. It is reported on its own lines. It is **not** combined into any score. The
  value is n/a when an engine's API returned no citation data at all, or when neither
  engine cited any domain. It is 0.00 when one engine cited domains and the other returned
  citation data with no domains.

There is no blended "AI score" and no "your ranking is N". The results come from sampling
model answers through each provider's API. **This is not user-panel data**: it does not show
what real users were shown. Answers also **vary from run to run**, so treat small
differences as noise. The report repeats both points.

### Prompt file

```json
{"version": 1,
 "prompts": [
   {"id": "branded-1",  "category": "branded",    "text": "What is Acme?"},
   {"id": "category-1", "category": "category",   "text": "What are the best invoicing tools?"},
   {"id": "cmp-1",      "category": "comparison", "text": "Acme vs Globex: which is better?"},
   {"id": "how-1",      "category": "how-to",     "text": "How do I send an invoice online?"},
   {"id": "local-bn",   "category": "local",      "text": "ঢাকায় সেরা হিসাব সফটওয়্যার কোনটি?"}
 ]}
```

Rules (anything else is an error, nothing is sent):

- Categories: `branded`, `category`, `comparison`, `how-to`, `local`.
- Ids are `[a-z0-9][a-z0-9-]{0,63}` and unique.
- Text is 1 to 2,000 characters, with no control characters except newline and tab.
- A file holds at most 200 prompts and is at most 1 MB.
- No other keys are allowed.

Writing the prompts is up to you. Discovering prompts from your Search Console queries is a
later roadmap item and is not built.

### Engines and keys

Keys are read from the environment only. They are never stored in the config and never
printed. `omnirank doctor` shows only whether each key is set.

| Engine | `--engines` name | Key variable | Endpoint and key transport | Default model |
|---|---|---|---|---|
| Gemini | `gemini` | `GEMINI_API_KEY` | `POST https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent`, key in the `x-goog-api-key` header (never the `key=` query parameter), Google Search grounding on | `gemini-3.1-flash-lite` |
| Claude | `anthropic` (or `claude`) | `ANTHROPIC_API_KEY` | `POST https://api.anthropic.com/v1/messages`, `x-api-key` header, `anthropic-version: 2023-06-01`, web search tool `web_search_20250305` limited to 1 search per call | `claude-haiku-5-5` |
| OpenAI | `openai` | `OPENAI_API_KEY` | `POST https://api.openai.com/v1/responses`, `Authorization: Bearer`, `web_search` tool | `gpt-4.1-mini` |
| Perplexity | `perplexity` | `PERPLEXITY_API_KEY` | `POST https://api.perplexity.ai/v1/sonar`, `Authorization: Bearer` | `sonar` |

Each client may only connect to its own host. It never follows a redirect and sends each
call **once**: a generation call costs money, so a 429 or 5xx response is reported, not
retried. The endpoints and request shapes were read from the providers' documentation on
2026-11-29. Nothing has been run against a real account (see the smoke test below).

Choose other models with `track.models.<engine>` in the config. A model that is not in
OmniRank's pricing table needs a `track.pricing.<engine>` entry. Without one, OmniRank
refuses to run rather than guess its price.

### The cost estimate and the spending rules

1. **The estimate is always printed first.** `--estimate` stops there: it needs no key,
   sends nothing and writes nothing. Without `--engines`, `--estimate` covers all four
   engines. A real run uses every engine whose key is set.
2. **Per call:**
   - input tokens = UTF-8 bytes of the prompt ÷ 2 [heuristic] + an assumed tool overhead
     (Gemini 50, Claude 600, OpenAI 200, Perplexity 50) + the search-result tokens assumed
     per search;
   - output tokens = the full `--max-output-tokens` cap (default 800), which is also sent to
     the API;
   - cost = input × input price + output × output price + one search fee + any per-request
     fee.

   The batch estimate is prompts × runs, per engine. The total adds up money only. Free
   tiers are ignored.
3. **The ceiling.** `--max-cost USD` defaults to 1.00 and can be at most 1000. A batch whose
   estimate is above it is refused before you are asked anything.
4. **Confirmation.** The command prints the engines, endpoints, models, the number of calls
   and where the results will go, then asks `Spend this? [y/N]`. Only `y` or `yes`
   proceeds; anything else exits 1 with nothing sent. `--yes` confirms in advance and the
   estimate is still printed. If stdin is not a terminal and `--yes` is not given, the run
   is **refused** (exit 2).
5. **The decision is logged first.** It is appended to `.omnirank/connect-log.jsonl`
   (connector `track-ai`). `approved` is written **before** the first paid call, so if the
   log cannot be written, nothing is spent. A `finished` line records the calls made and
   the amount spent.
6. **The running check.** Before every call, the money spent so far plus that call's
   estimate must stay within the ceiling, or the batch stops. "Spent so far" uses the
   API's reported usage where it exists (tokens, searches) and the estimate otherwise.
   A failed call counts at its estimate, because whether it was billed is unknown. One
   call can cost more than its estimate, for example when Gemini or OpenAI search
   several times. That call can push the total past the ceiling once, and the batch then
   stops with a message.
7. **Stopping on errors.**
   - The first 401 or 403 from any engine stops the whole batch (exit 2); OmniRank does
     not keep trying a bad key.
   - A 429 stops that engine.
   - Three failures in a row stop that engine.
   - One batch is at most 2,000 calls, and `--runs` is at most 50.
8. **Resuming.** Each finished call is saved immediately. A stopped or interrupted batch
   continues with `--resume RUN_ID`, which sends only the calls without a saved answer and
   prints a new estimate first.
   - `--max-cost` applies to the **whole run**: the resume prints "already spent ~$X",
     summed from the saved `cost_usd` of the run's results, starts its running total
     there, and refuses if that amount plus the new estimate is above the ceiling.
   - The saved manifest is validated as strictly as fresh input: prompts, brand, aliases,
     competitors, domains, engines, models (each must still have a price), runs and the
     output cap. A manifest that fails any check is refused (exit 2) and nothing is sent.
   - Saved result files with unexpected types are ignored and counted; `--report` says how
     many.
   - Every cost added to the running total is at least 0, and a non-finite (NaN or
     infinite) price or token count is an error, so a tampered value can never make a run
     look cheaper.

**At least 5 runs** per prompt per engine are required (`--runs`, default 5). To use fewer,
pass `--allow-few-runs`; a warning then says the variance estimates are unreliable.

### Pricing table: verify before relying

The prices live in `scripts/py/omnirank/track/constants.py`, each with its source URL and
check date (2026-11-29). OmniRank never fetches prices at run time.

| Engine | Model | Input / output per MTok | Extra | Source |
|---|---|---|---|---|
| Gemini | `gemini-3.1-flash-lite` | $0.25 / $1.50 | grounding $14 per 1,000 searches (after a monthly free tier, which is ignored) | aistudio.google.com/docs/pricing |
| Claude | `claude-haiku-5-5` | $0.10 / $0.50 (prompts up to 100,000 tokens) | web search $10 per 1,000; search results billed as input (10,000 tokens per search **assumed**) | platform.claude.com/docs/en/about-claude/pricing |
| OpenAI | `gpt-4.1-mini` | $0.40 / $1.60 | web search $10 per 1,000 calls; a fixed 8,000 input tokens per search call for this model. **UNVERIFIED:** whether the API's reported `usage.input_tokens` already includes that block; the actual cost uses usage as reported, so it may be low if it does not | developers.openai.com/api/docs/pricing |
| Perplexity | `sonar` | $1 / $1 **UNVERIFIED** | request fee $12 per 1,000 assumed (the highest of $5/$8/$12) **UNVERIFIED** | third-party summaries; Perplexity's pricing page did not show Sonar prices on 2026-11-29 |

The table also has `gemini-3-flash-preview` and `claude-sonnet-5-5`. To override with your
own prices:

```json
{"track": {
  "brandAliases": ["অ্যাকমি"],
  "brandDomains": ["acme.com.bd"],
  "models": {"anthropic": "claude-sonnet-5-5"},
  "pricing": {"openai": {"model": "gpt-4.1-mini", "inputPerMTok": 0.40, "outputPerMTok": 1.60,
                         "perSearch": 0.01, "searchInputTokens": 8000,
                         "checkedOn": "2026-12-01", "source": "my invoice"}}}}
```

### What is stored

Every run lives in `.omnirank/ai-runs/<run-id>/` (mode 0700, files 0600):

- `manifest.json` holds the brand, prompts, engines and models, runs, and the estimate.
- One file per call holds the answer text, cited domains, reported usage, the cost and
  whether it came from usage or the estimate, the mention analysis, and the raw API
  response. These are kept for your audit.

Before anything is written:

- Fields with secret-looking names are masked.
- Every string goes through the same `redact()` used by `connect`.
- The final text is checked to contain nothing `redact()` would still mask. Request headers
  are never stored.
- If the answer text itself contained something secret-looking (for example
  `api_key=...`), it is masked on disk and the file says `text_redacted: true`. The
  analysis was done on the text as received.

Model output is treated as data. It is searched and stored, never executed, never used in a
path or shell command, and never printed to the terminal (only numbers derived from it are).

### Exit codes

- 0: done (or `--estimate`/`--report`).
- 1: not finished. You declined, the ceiling was reached, or an engine stopped after a 429
  or repeated failures. `--resume` continues the run.
- 2: usage error, refusal (non-terminal stdin, estimate above the ceiling, missing key),
  or the first authentication error.

### Manual smoke test (NOT RUN)

Nobody has run this against real accounts yet. Use your own keys and a tiny budget:

1. `omnirank doctor --offline`: the four `*_API_KEY` lines say `present` for the keys you
   set, and no value is shown.
2. Write a two-prompt file (one English, one Bengali) and run
   `omnirank track ai --prompts p.json --engines gemini --runs 5 --estimate`. Check the
   prices against the provider's current pricing page.
3. Run `omnirank track ai --prompts p.json --engines gemini --runs 5 --max-cost 0.50`,
   answer `y`, then check the provider's usage dashboard against the printed "spent"
   figure.
4. Open a result file in `.omnirank/ai-runs/<run-id>/` and confirm that it has no key and
   that the citation domains look right. For Gemini, check how grounding source links
   appear; OmniRank assumes redirect links on `vertexaisearch.cloud.google.com` with the
   source domain in the title.
5. Repeat step 3 for `anthropic`, `openai` and `perplexity`. Perplexity says its Sonar API
   is being moved to its Agent API, so the client may need changes.
6. `omnirank track --since 7d` twice, on different days, for a property you own.
