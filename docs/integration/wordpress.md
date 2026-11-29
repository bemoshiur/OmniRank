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
- MCP: none of the commands are added to the MCP allow-list. `read` is read-only and could be
  added by the controller, but it needs credentials from the environment.
