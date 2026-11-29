# Integration notes: task `scanner` (backlog 18, B1)

## (a) CHANGELOG `[Unreleased]` bullets

### Added
- `omnirank scanner serve`: a rate-limited, robots-respecting public read-only web scanner
  (stdlib HTTP server around a pure `handle_request` function): `GET /` form, `GET /scan?url=`
  JSON Readiness report, `GET /r/<id>` shareable content-hash results, `GET /badge.svg`
  README badge. Public sites only (SSRF guard with connect-time DNS pinning), same-host
  fetches, ports 80/443, per-scan request/byte/time/page budgets, per-IP and global token
  buckets, concurrency cap, no accounts/tracking/telemetry. **Not deployed**; deployment
  as a worker is documented but untested (`docs/scanner.md`).
- `omnirank scanner badge-url --service URL --url URL [--format markdown|html|url]`: prints
  the README badge snippet.
- `omnirank/netguard.py`: the egress (SSRF) layer shared by `omnirank mcp` and the scanner.

### Security
- Fetch byte limits now apply to **decoded** bytes: requests offer only `gzip, deflate`,
  compressed bodies are decoded alongside the download in bounded steps and cut at the
  limit (decompression bombs), and any other `Content-Encoding` is refused. This also
  applies to `omnirank mcp` (behaviour otherwise unchanged; its messages and
  `--allow-private-network` hint are kept).

## (b) README / ROADMAP / AGENTS.md / docs index text

- `docs/README.md` table row (after the `mcp.md` row):
  `| [scanner.md](scanner.md) | `omnirank scanner`: public read-only web scanner service and README badge (safety model, API, budgets, rate limits; NOT DEPLOYED) |`
- README commands list: `omnirank scanner serve` — local public-scanner service (not
  deployed); `omnirank scanner badge-url` — README badge snippet.
- ROADMAP item 18 (B1): "Scanner service and badge generator built and tested in-process;
  NOT DEPLOYED (no public instance, no real-site scan, worker deployment untested)."
- AGENTS.md (+ mirrors via `scripts/sync-skills.py`): "`omnirank scanner serve` fetches URLs
  for anyone who can reach it: bind loopback (non-loopback needs `--public`), keep it
  behind a proxy/worker you control. All URL fetching for untrusted input goes through
  `omnirank.netguard`."
- `docs/mcp.md` (optional): note that fetch limits count decoded bytes and only
  `gzip, deflate` are accepted.

## (c) CLI registration

`scripts/py/omnirank/cli.py`: two additive edits — `add_scanner_parser(sub)` after the mcp
parser, and dispatch `if args.command == "scanner": return run_scanner(args)` (from
`omnirank.scanner.cli`). Subcommands: `scanner serve`, `scanner badge-url`. MCP tool lists
untouched (the scanner is not an MCP tool).
