# IndexNow (`omnirank connect indexnow`)

New in v0.5.0. Read [README.md](README.md) first for the safety rules.

IndexNow tells participating search engines that a URL changed. Submissions to
`https://api.indexnow.org/indexnow` are shared with every participating engine
([FAQ](https://www.indexnow.org/faq)). The [home page](https://www.indexnow.org/) names
Microsoft Bing, Naver, Seznam.cz, Yandex and Yep; its
[searchengines.json](https://www.indexnow.org/searchengines.json) also lists Internet
Archive and Amazonbot endpoints (both checked 2026-11-29). Google is not listed anywhere
there. **Google does not use IndexNow**:
keep your sitemap submitted in Search Console (`omnirank connect gsc sitemaps submit`). A
notification is not a guarantee of crawling or indexing; it only lets participating engines
learn about changes sooner `[standard]`.

## Commands

| Command | What it does | Writes? |
|---|---|---|
| `connect indexnow key` | Prints a new random key and the next steps | no |
| `connect indexnow key-file --key KEY [--dir public] [--send] [--yes]` | Creates `<dir>/<KEY>.txt` inside the project, containing exactly the key | **yes** (a local file), dry run unless `--send` |
| `connect indexnow submit --host HOST [--key KEY] [--key-location URL] (--url U ... \| --urls-file F \| --changed-since REF --sitemap PATH) [--max 100] [--all-confirmed] [--send] [--yes]` | POSTs the URLs | **yes**, dry run unless `--send` |

The key comes from `--key` or `OMNIRANK_INDEXNOW_KEY`. It is **public by design** (engines
fetch it from your site) and is not registered as a secret, so the printed request shows it
exactly as sent. The action log, which goes through the generic redaction, stores it as
`"key": "[REDACTED]"`. If a URL in `urlList` contains something that looks like a secret
(for example `?token=...`), the display masks it and adds a note line "N value(s) are masked
in this display ...; they are sent unmasked, exactly as given" (the same rule applies to
Bing's `urlList`).

## The key and the key file

`key` uses Python's `secrets.token_hex(16)`: 32 random hex characters. The protocol allows
8-128 characters of `a-z`, `A-Z`, `0-9` and `-`
([documentation](https://www.indexnow.org/documentation), checked 2026-11-29); `--key`
values outside that are refused.

`key-file` follows the same rules as `omnirank apply`, and reuses its file-name refusals:

- the file is created only inside `--root`, in a directory that already exists (`--dir`,
  e.g. `public` for frameworks that copy it to the site root; OmniRank does not create
  directories);
- absolute paths, `..`, `.git/`, `node_modules/`, `.omnirank/` and a symlink anywhere on
  the path are refused;
- an existing file with the same key is left alone ("nothing to write"); an existing file
  with other content, or a symlinked file, is refused, never overwritten;
- the write opens each directory relative to its parent with `O_DIRECTORY | O_NOFOLLOW`
  and the file with `O_CREAT | O_EXCL | O_NOFOLLOW` (mode 0644), so a directory swapped for
  a symlink, or a file that appears, between the check and the write is not followed or
  touched (POSIX `dir_fd`; Windows was not considered);
- dry run unless `--send`; `y/N` or `--yes`; refused on a non-interactive stdin without
  `--yes`; logged in `.omnirank/connect-log.jsonl`.

The apply journal is not used (the change is one new file; delete it to undo). After
deploying, check that `https://<host>/<key>.txt` shows exactly the key: engines answer
`403` otherwise. With `--key-location`, the key file may live elsewhere on the same host
(then it only covers URLs under its directory, per the protocol).

## What is submitted

The payload is exactly `{"host", "key", "keyLocation", "urlList"}`; `keyLocation` defaults
to `https://<host>/<key>.txt`. Requests are chunked at 10,000 URLs (the protocol limit);
each chunk is printed and confirmed (or `--yes`) separately, logged, and a failed chunk
stops the run. Every URL must be on `--host` (http or https, default port, no user info;
`www.` or another subdomain is a different host); otherwise nothing is sent. Answers are
explained: `200` received, `202` received with the key still being validated, `400` bad
format, `403` key not valid, `422` URL not on the host, `429` rate limited. A submission is
never retried: a `429` or `5xx` is reported and the run stops. URLs containing whitespace or
control characters, or any user-info part (`https://@host/`), are rejected.

**No mass resubmission.** More URLs than `--max` (default 100) are refused unless you pass
`--all-confirmed`, stating that every one of them really changed. IndexNow's FAQ: "Do not
resubmit unchanged URLs".

## Changed URLs from git (`--changed-since REF --sitemap PATH`)

1. `git diff --name-status --no-renames --relative REF..HEAD`, run from `--root`, lists the
   files that changed under `--root`, relative to it (so a site in a subdirectory of the
   repository works, and files elsewhere in the repository are ignored, not listed). A
   rename is a deletion plus an addition. The call is hardened like `apply`'s: a
   commit-to-commit diff compares object ids, so no clean/smudge filter runs, and there is
   no fsmonitor, hook, external diff or textconv driver, pager or partial-clone lazy fetch. `REF` must be a plain ref
   (branch, tag, commit, `HEAD~N`); anything starting with `-`, containing `..`, spaces,
   newlines or shell characters is refused before git runs.
2. Each URL in your local `<urlset>` sitemap (`--sitemap`; a sitemap index is refused —
   pass a child sitemap) that is on `--host` is located to its source file with OmniRank's
   locator (the same one `prescribe`/`apply` use; framework detected from `--root`).
   Only `exact` locations count.
3. A changed file is submitted only if exactly one sitemap URL was located to it.
   Everything else is listed as skipped, with the reason, and never guessed:
   - files no sitemap URL is located to (CSS, images, drafts, layouts, or URLs the locator
     cannot place — today that includes sitemap URLs whose path already ends in `.html`);
   - a file that several sitemap URLs locate to (a shared layout or template), so one
     template edit cannot turn into a mass resubmission;
   - deleted files (a removed URL is not submitted automatically).

In CI, check out enough history for `REF` (e.g. `fetch-depth: 0`).

## Manual smoke test (NOT RUN)

Not run from this repository: no request was sent to api.indexnow.org.

1. `omnirank connect indexnow key`; note the key.
2. `omnirank connect indexnow key-file --key <KEY> --dir public` (dry run), then add
   `--send` and answer `y`; deploy.
3. Open `https://<host>/<KEY>.txt`: it shows only the key.
4. Change one page, commit, then `omnirank connect indexnow submit --host <host> --key <KEY>
   --changed-since HEAD~1 --sitemap <path to sitemap.xml>` — check only that page is listed
   and the skipped files make sense.
5. Repeat with `--send` and answer `y`; expect `200` or `202`. Check Bing Webmaster Tools >
   IndexNow for the URL after a while.
