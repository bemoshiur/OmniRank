# Integration notes: task `wordpress` (backlog 26, B12)

## (a) CHANGELOG `[Unreleased]` bullets

- **Added** `omnirank cms wordpress read|plan|apply|undo`, the first CMS connector (WordPress REST
  API, Application Passwords over HTTPS, credentials from `OMNIRANK_WP_USER` /
  `OMNIRANK_WP_APP_PASSWORD`). It reads SEO title, description, canonical, robots and schema;
  plans changes only from mechanical, applicability-safe `sweep` findings
  (`seo.canonical.missing`, `seo.canonical.relative`) or a human-written edits file; and writes
  only the detected SEO plugin's title, description or canonical. It writes a field only when
  the site exposes it for REST writes. Writes are dry runs unless `--send`, are confirmed
  through the `connect` write contract, are checked against a hash of the value before each
  write, are never retried, are read back afterwards, and are journaled under
  `.omnirank/journal/cms-wordpress/` for `undo`. Yoast and Rank Math meta key names and plugin
  detection are UNVERIFIED; the real staging-site check is NOT RUN (see
  `docs/cms/wordpress.md`).

- **Security** Write confirmations and the `connect` action log never show C0/C1 control
  characters, LRM/RLM/ALM, bidi overrides/isolates or the BOM raw. They appear as `?` in
  summaries and URLs, and as `\uXXXX` escapes in JSON bodies and log lines. This applies to
  all connectors. ZWJ and ZWNJ are kept.
- **Fixed** `omnirank cms wordpress` (security review):
  - The journal now reflects what happened on the site. A change is `unknown` until it is
    read back; then it becomes `applied`, `not-applied` or `modified-unexpected` (with the
    stored value recorded). All three non-final states can be undone after checking the live
    value.
  - The precondition is checked again after confirmation, immediately before each POST, in
    both apply and undo.
  - Plan links are validated.

- **Fixed** `omnirank cms wordpress` (re-review):
  - A failed POST that leaves a third value is journaled as a non-undoable `conflict`. The exit
    code is 2 and the log says `failed`.
  - A 2xx answer followed by the old value is `unknown`, not `not-applied`.
  - Read-backs send `Cache-Control: no-cache`.
  - A crash after the POST leaves an `in-progress` journal that undo accepts.
  - Undo records a sanitised read-back and stays restorable. Undoing a `modified-unexpected`
    change shows the stored value and needs explicit confirmation.
- **Security** The result JSON that `connect` prints after a write is also escaped. The unsafe
  set now also covers U+200B, U+2028/9, U+2060-2064, U+FFF9-FFFB and the tag characters.
  ZWNJ, ZWJ and U+FE0F are kept.

## (b) README / ROADMAP / AGENTS.md text

README, in the command list:

> `omnirank cms wordpress read|plan|apply|undo --site https://…`: read and (with confirmation)
> fix SEO titles, descriptions and canonicals on a WordPress site through its REST API. Dry run
> by default; see [docs/cms/wordpress.md](docs/cms/wordpress.md). Try it on a staging copy first.

ROADMAP: mark backlog item 26 / B12 "first CMS connector (WordPress)" as done (code + mock-server
tests). Open follow-ups: run the staging smoke test, which is NOT RUN; verify the Yoast and Rank
Math meta keys against the plugins' own documentation; add other CMSs.

AGENTS.md, in the safety rules:

> `omnirank cms wordpress apply/undo` writes to a live site. Never pass `--send --yes` on the
> user's behalf without being asked. Always show the dry-run output first. Never write
> robots/noindex, content, status or settings; the connector refuses these anyway.

## (c) CLI registration summary

- `scripts/py/omnirank/cli.py`: two additive blocks. `add_cms_parsers(sub)` is called after
  `add_mcp_parser(sub)`, and `if args.command == "cms": return run_cms(args)` dispatches to
  `omnirank.cms.runner`.
- New modules: `omnirank/cms/__init__.py`, `cms/wordpress.py` (site, credentials, client,
  plugins, read), `cms/wordpress_plan.py`, `cms/wordpress_apply.py` (apply, journal, undo),
  `cms/runner.py` (argparse and handlers).
- MCP: none of the commands are added to the MCP allow-list. `--site` accepts IP literals and
  any host name, so an SSRF/network guard is REQUIRED before any MCP exposure. `read` is read-only and could be
  added by the controller, but it needs credentials from the environment.
