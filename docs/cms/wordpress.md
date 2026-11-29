# WordPress connector (`omnirank cms wordpress`)

OmniRank can read the SEO fields of a WordPress site over the REST API, plan changes from
`omnirank sweep` findings (or from values a human writes), apply them after confirmation,
and undo them. It writes to a live site, so every step is built to refuse rather than guess.

> **Use a staging copy first.** Run `plan` and `apply` against a staging copy of the site,
> and make a backup (from your host or a backup plugin) before you write to production.

## What it can and cannot change

| | |
|---|---|
| Reads | posts and pages (published), each one's SEO title, meta description, canonical, robots and schema (as the SEO plugin reports them), and the detected SEO plugin |
| Writes | only the detected SEO plugin's **title**, **meta description** and **canonical** for one post or page, and only when the site exposes that field for REST writes |
| Never | post content, the post title, status (no publish/unpublish), deletion, slugs, authors, dates, users, roles, settings, robots/noindex, schema |

A `sweep` finding becomes a planned change only when it is a `mechanical` fix that the
`apply` applicability gate rates `safe` for an exact one-page match. At present that means
`seo.canonical.missing` (an empty canonical field becomes the page's own permalink) and
`seo.canonical.relative` (a relative self-reference becomes absolute). Titles and
descriptions are `drafted` findings: OmniRank never invents them. A person can write them in
an edits file (see below).

## Credentials

Use a WordPress **Application Password** (WordPress 5.6 and later; Users → Profile →
Application Passwords). WordPress accepts these only over HTTPS. Use a separate user with the
Editor role, not an administrator.

```sh
export OMNIRANK_WP_USER='seo-bot'
export OMNIRANK_WP_APP_PASSWORD='abcd efgh ijkl mnop qrst uvwx'
```

OmniRank reads the credentials only from these environment variables. It sends them only in the
`Authorization: Basic` header, only to the host given with `--site`, and only over HTTPS on
port 443. It never follows redirects. The password and the encoded header value are redacted
from every message, log and file. Control characters, LRM/RLM/ALM, ZWSP, line and paragraph
separators, bidi overrides and isolates, word joiners and invisible operators, the BOM,
interlinear annotation controls and tag characters are never printed raw, including the result
JSON printed after a write: they appear as `?` in summaries and URLs, as
`\uXXXX` escapes in request bodies and the action log. ZWJ and ZWNJ are kept, because Bengali
needs them. Revoke the Application Password in WordPress when you no
longer need it.

## SEO plugins and REST writes

WordPress core writes a post meta key through the REST API only when the key is registered
with `show_in_rest`. Keys starting with `_` are "protected" and need an `auth_callback`. A
key that is not registered is **silently ignored**: the request returns 2xx and nothing
changes. OmniRank therefore writes a key only when the site shows it in the item's REST
`meta` object (read with `context=edit`). After every write it reads the value back.

| Plugin | Read | Write (field → key) | Status |
|---|---|---|---|
| Yoast SEO | `yoast_head_json` (title, description, canonical, robots, schema) | `meta`: `_yoast_wpseo_title`, `_yoast_wpseo_metadesc`, `_yoast_wpseo_canonical` | Read fields verified ([Yoast REST API docs](https://developer.yoast.com/customization/apis/rest-api/), checked 2026-11-29: "The Yoast REST API is currently read-only"). Key names **UNVERIFIED** (third-party sources). Protected meta, not REST-writable unless registered. |
| Rank Math | REST `meta`, only if registered | `meta`: `rank_math_title`, `rank_math_description`, `rank_math_canonical_url` | **UNVERIFIED.** Rank Math support staff name the first two keys and say there is no REST route to update them; the canonical key comes from third-party sources. Not REST-writable unless registered. |
| All in One SEO | `aioseo_head_json` (key names **UNVERIFIED**) | `aioseo_meta_data`: `title`, `description` | Write verified ([AIOSEO docs](https://aioseo.com/docs/fetching-updating-aioseo-data-via-the-wordpress-rest-api/), checked 2026-11-29). AIOSEO does not document a canonical key, so OmniRank never writes the canonical for AIOSEO. |

Detection by REST namespace (`yoast/v1`, `rankmath/v1`, `aioseo/v1`) and by the head fields
is also **UNVERIFIED**. `plan` and `apply` print whether the plugin's key names are verified. If no plugin or more than one plugin is detected, nothing is
written.

To let OmniRank write a Yoast or Rank Math field, register it on the site yourself, for
example in a small must-use plugin. Review this with whoever maintains the site:

```php
<?php
// wp-content/mu-plugins/omnirank-seo-rest.php
add_action('init', function () {
    foreach (['post', 'page'] as $type) {
        foreach (['_yoast_wpseo_title', '_yoast_wpseo_metadesc', '_yoast_wpseo_canonical'] as $key) {
            register_post_meta($type, $key, [
                'show_in_rest'  => true,
                'single'        => true,
                'type'          => 'string',
                'auth_callback' => function ($allowed, $key, $post_id) {
                    return current_user_can('edit_post', $post_id);
                },
            ]);
        }
    }
});
```

This snippet has not been tested on a real site (**NOT RUN**). `omnirank cms wordpress read`
shows `writable via REST:` for each item, so you can check the result.

## Commands

```sh
# 1. Read (no writes)
omnirank cms wordpress read --site https://staging.example.com [--type posts] [--json]

# 2. Plan from a sweep report and/or a human-written edits file (writes only the plan file)
omnirank sweep https://staging.example.com --out sweep.json
omnirank cms wordpress plan --site https://staging.example.com --report sweep.json \
    [--edits edits.json] --out plan.json

# 3. Apply: a dry run that prints every request
omnirank cms wordpress apply --site https://staging.example.com --plan plan.json
#    then send it (asks y/N for each write; --yes confirms in advance and still prints)
omnirank cms wordpress apply --site https://staging.example.com --plan plan.json --send

# 4. Undo
omnirank cms wordpress undo --last --site https://staging.example.com --send
```

An edits file contains values that a person wrote:

```json
{"edits": [
  {"url": "https://staging.example.com/pricing/", "field": "title", "value": "Pricing | Example"},
  {"type": "posts", "id": 42, "field": "description", "value": "A human-written description."}
]}
```

Values are checked before they go into a plan. A title can have at most 300 characters and a
description at most 1,000. No control characters or bidi overrides are allowed. A canonical
must be an https URL on the same site.

## Safety guarantees (tested against a mock REST server)

- **Dry run by default.** Without `--send`, nothing is sent. With `--send`, every request is
  printed (method, URL, body) before you are asked `[y/N]`. With `--yes`, the request is
  still printed. If stdin is not a terminal and `--yes` is not given, the write is refused.
- **Action log first.** The decision is written to `.omnirank/connect-log.jsonl` (redacted)
  before the request is sent.
- **The plan is checked.** Its site must equal `--site`. Each change's `link` must be an
  https URL on the site's host, with no user info, no control or bidi characters and at most
  2,048 characters. Each change's key must be the detected
  plugin's own key for that field, so an edited plan cannot name another meta key. The
  request body is built by OmniRank and contains only `{"meta": {key: value}}` or
  `{"aioseo_meta_data": {key: value}}`.
- **Hash precondition, checked twice.** OmniRank reads the item before showing the request.
  It reads it again inside the send step, after you answer `y` (or immediately with `--yes`)
  and right before the POST. If the field is no longer exposed, or its SHA-256 differs from
  the plan, the write is refused (someone edited it). WordPress has no conditional update (no
  If-Match), so an edit made in the one-request gap between that last GET and the POST cannot
  be detected. Undo works the same way: right before each restore it checks that the value is
  still what OmniRank wrote.
- **No retries on writes.** A 429, a 5xx error or a timeout on a POST is reported and not
  sent again. Reads are retried with backoff within a fixed time budget, and a `Retry-After`
  over 120 s stops the run. There is a pause between requests: 0.2 s between reads, 1 s
  between writes. A plan with more than `--max` changes (default 50) is refused.
- **Verified, and journaled truthfully.** Each change is journaled as `unknown` before the
  POST is sent. The journal status becomes `in-progress` in the same atomic save, so even a
  hard crash leaves a journal that `undo` accepts. Afterwards the value is ALWAYS read back,
  with `Cache-Control: no-cache`, even after a 5xx error, a timeout or a 2xx answer that is not
  JSON (for example a PHP notice). The read-back decides the status:
  - the value OmniRank sent: `applied`. If the server answered with an error, the exit code is
    still 0 and a warning says the value WAS written.
  - POST failed, old value: `not-applied`.
  - POST failed, a THIRD value: `conflict`. This is probably a concurrent human edit. The exit
    code is 2, the log says `failed`, all three values are printed, and undo never overwrites
    it.
  - 2xx, old value: `unknown` (exit 2). It may be a cache, or the site ignoring the key; undo
    checks it later.
  - 2xx, a third value: `modified-unexpected`. A plugin sanitised the value (for example `&`
    became `&amp;`). The stored value is recorded and both values are printed. Undoing it asks
    for explicit confirmation (`y`, or `--yes`) and shows the stored value it will replace.
  - unreadable: `unknown` ("unverifiable").

  `applied`, `unknown` and `modified-unexpected` can be undone. If undo meets its own sanitised
  read-back, it records the new stored value and stays restorable.
- **Journal and undo.** `.omnirank/journal/cms-wordpress/<id>.json` records each value before
  and after the write. It is created before the first request. `undo` first checks that every
  value is still exactly what OmniRank wrote (or the recorded stored value). If any value was
  edited since, the whole undo is refused and nothing is restored. An `unknown` change whose
  live value is still the original is closed without a write, so the journal becomes `undone`.

## Canonical fixes: check before applying

`seo.canonical.missing` writes the item's **current permalink** as an explicit canonical. That
value does not follow later changes: if the slug or permalink structure changes, the stored
canonical becomes stale and must be updated by hand. Yoast SEO already outputs a self-referencing
canonical by default. A missing canonical on a Yoast site therefore usually means the head output
was changed (by a theme, a filter or caching), and pinning a value is often redundant. Check
the page source before applying such a change.

## Caches

Read-backs send `Cache-Control: no-cache`. A proxy or plugin that ignores that header and
serves a stale copy can still mislead the read-back. A stale "old value" is recorded as
`unknown`. If undo later meets the same stale copy, it would close the entry as "still at
the original" without writing. Disable page and object caching for `/wp-json/` on the staging
site you test with.

## Sites given as an IP address

`--site` accepts an IP literal or any host name. Credentials are still sent only to that exact
host, over HTTPS. OmniRank does **not** check whether the host is a private or internal address.
This is fine on the command line, where you choose the site. Before these commands are exposed
through MCP or any other interface where someone else supplies `--site`, a network guard (an
SSRF policy that blocks private, loopback and link-local addresses after DNS resolution) is
required. The commands are not in the MCP allow-list.

## Rollback note

`omnirank cms wordpress undo` restores only the fields OmniRank wrote, using the journal. If
the undo is refused because someone edited a value since, the journal still holds the
original value (`before`). You can restore it by hand in the SEO plugin's editor panel.
Restoring an empty value writes an empty string; for these plugins an empty field means
"use the default". WordPress revisions do not track post meta, so a site backup is the only
complete rollback. Make one before writing to production.

## Staging-site smoke test (NOT RUN)

This procedure needs a real WordPress staging site and has **not been run**. All automated
tests use a mock REST server.

1. Set up a staging WordPress (5.6 or later, HTTPS) with exactly one of Yoast SEO, Rank Math or
   AIOSEO. For Yoast or Rank Math, install the mu-plugin above.
2. Create an Editor user and an Application Password for it, then export the two environment
   variables.
3. Run `omnirank cms wordpress read --site https://staging… --type posts --max-items 5`.
   Check that the plugin is detected and that `writable via REST` lists the expected fields.
4. Write an edits file that sets the description of one test post. Run `plan`, then `apply`
   without `--send` and check the printed body. Then run `apply --send` and answer `y`.
5. Check the meta description in the page's HTML source and in the plugin's editor panel.
6. Edit the same field by hand in WordPress, then run `undo --last --send`. Confirm it is
   refused. Undo your manual edit, run `undo --last --send` again, and confirm the original
   value is back.
7. Delete the Application Password.

Record the WordPress version, plugin version, date and results in the PR before you claim this
works on a real site.
