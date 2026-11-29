# OmniRank architecture

How the pieces fit, mapped to the real modules under `scripts/py/omnirank/`. Every box
names a module or package that exists in this repository; nothing here is planned work.
For what is verified against real accounts and what is not, see the README's
"Status" section and [ROADMAP.md](../ROADMAP.md).

## The pipeline: Source → Sweep → Prescribe → Apply → Track

```mermaid
flowchart LR
    subgraph SRC["Source"]
        URL["Live site<br/>(URL + sitemap.xml)"]
        REPO["Project files<br/>(--root, --file)"]
        CFG["omnirank.config.json<br/>(config.py)"]
    end

    subgraph SWEEP["Sweep (read-only)"]
        FETCH["fetch.py<br/>HTTP client"]
        AUDIT["audit.py<br/>audit_site()"]
        GATES["gates/<br/>seo · aeo · geo · jsonld · perf<br/>security · onpage · site · contradictions<br/>crawler_policy · hygiene"]
        REPORT["report.py · formats.py<br/>JSON / SARIF / JUnit"]
    end

    subgraph PRESCRIBE["Prescribe (writes nothing)"]
        LOC["locator.py<br/>finding → source file"]
        FW["framework.py<br/>static · Next.js · Astro"]
        FIXES["fixes/<br/>canonical · schema"]
    end

    subgraph APPLY["Apply (dry run unless --write)"]
        ENGINE["apply/engine.py"]
        ADAPT["adapters/<br/>html · nextjs · astro · jsx"]
        JOURNAL["apply/journal.py<br/>undo"]
    end

    subgraph TRACK["Track (read-only, BYOK)"]
        HIST["track/history.py · storage.py<br/>Search Console deltas"]
        AI["track/engines.py · cost.py<br/>sampled AI answers, cost ceiling"]
    end

    URL --> FETCH --> AUDIT
    CFG --> AUDIT
    AUDIT --> GATES --> REPORT
    REPORT --> LOC
    REPO --> LOC
    LOC --> FW --> FIXES
    FIXES --> ENGINE --> ADAPT
    ENGINE --> JOURNAL
    REPORT --> HIST
    HIST --> AI
```

Side commands read the same sources without joining the main line: `schema/`
(`schema generate|list|validate`), `aeo/` (12 on-page rules, proposed diffs),
`geo_artifacts.py` (`omnirank geo`: `llms.txt` [experimental] (not a ranking or citation
lever), `llms-full.txt`, `facts.json`), `packs/` (blog, product, entity, local, backlinks),
`crawl/` (polite site crawler), `keywords/`, `brief/`, `logs/`, `report_cmd/` (report,
monitor, portfolio), `scanner/` and `cms/` (WordPress).

## Connectors, MCP and the safety rails

```mermaid
flowchart TB
    CLI["cli.py<br/>omnirank &lt;command&gt;"]
    MCP["mcp_server.py<br/>omnirank mcp (stdio, read-only tools)"]

    subgraph CONNECT["connect/ (Search Console, GA4, Bing, IndexNow, Yandex, Naver)"]
        HTTP["http.py · urlcheck.py"]
        SECRETS["secrets.py · google_auth.py<br/>env: pointers, token cache 0600 outside repo"]
        CONFIRM["confirm.py<br/>confirm_and_run(): dry run → y/N or --yes → action log"]
        DOCTOR["doctor.py<br/>presence only, never prints a secret"]
    end

    subgraph GUARDS["Safety rails"]
        DRY["Dry run by default<br/>apply · connect writes · cms apply · monitor --send"]
        NET["netguard.py<br/>http(s) only, no private / loopback / metadata<br/>addresses unless --allow-private-network"]
        ROOTC["Path confinement<br/>--root only; refuses symlinks, .env, keys, lockfiles"]
        COST["track cost ceiling<br/>estimate → y/N → --max-cost"]
    end

    CLI --> CONNECT
    CLI --> GUARDS
    MCP --> NET
    MCP --> ROOTC
    CONNECT --> CONFIRM
    CONFIRM --> DRY
    CLI -->|"portfolio, scanner"| NET
    CLI -->|"apply --write"| ROOTC
    CLI -->|"track ai"| COST
```

Where each rail lives:

| Rail | Module | What it does |
|---|---|---|
| Confirm flow | `connect/confirm.py` (`confirm_and_run`) | A write is a dry run unless `--send`; prints the exact request; needs `y/N` or `--yes`; refuses a non-interactive stdin without `--yes`; logs without secrets |
| Egress guard | `netguard.py` | Used by `mcp_server.py`, `scanner/` and `report_cmd/portfolio.py`; `crawl/runner.py` applies its own private-address check |
| Dry-run default | `apply/engine.py`, `cms/`, `report_cmd/notify.py` | Nothing is written or sent without an explicit flag |
| Journal and undo | `apply/journal.py` | Every `apply --write` is hash-checked, atomic and journaled in `.omnirank/journal/` |
| Secrets | `connect/secrets.py` | Config holds `env:NAME` pointers only; `doctor` reports where a credential comes from, never its value |

## Tests and generated files

- `tests/` mirrors the modules above (for example `tests/test_netguard.py`,
  `tests/test_connect_confirm.py`, `tests/test_apply_engine.py`). Connectors are tested
  against mocked responses only.
- `scripts/build-site.py` regenerates the JSON-LD, sitemap and GEO files of `docs/site/`
  with OmniRank's own `schema generate`; `--check` fails CI on drift.
- `scripts/capture-terminal.py` records the real CLI output shown in the README
  (`docs/assets/terminal/*.txt`), and `scripts/render-terminal-svg.py` draws those
  captures as SVG.
