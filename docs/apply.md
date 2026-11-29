# Apply fixes (`omnirank apply`) and undo them (`omnirank undo`)

`omnirank apply` writes the fixes that [`omnirank prescribe`](fix-preview.md) previews.
It runs the same fix plan, and it is a **dry run by default**: without `--write` it prints
the diff it would write and changes nothing.

```bash
omnirank apply https://example.com --root .            # dry run: prints the diff, writes nothing
omnirank apply https://example.com --root . --write    # writes, journaled
omnirank undo --last --root .                          # puts the files back
```

Unreleased: `apply` and `undo` are newer than release 0.4.0.

## What it writes

Only the four `mechanical` fixes (see [fix-preview.md](fix-preview.md)), only into
`.html`/`.htm` files (and, through a [framework adapter](#framework-adapters), Next.js
App Router and Astro page files), and only when every check below passes:

- the locator found the file with confidence `exact`. A file found with `inferred`
  confidence is written only with `--allow-inferred`, and that flag lifts nothing else:
  the tier, blast-radius and protected-surface ceilings still apply, and the fix is still
  labelled `unsafe` in the output. `--allow-inferred` cannot be combined with `--force`
  (exit 2): two risk dials must not multiply;
- applicability allows it (a file serving more than one route is never written);
- the file is safe to touch (next section);
- the diff applies to the file's current bytes exactly.

Everything else is listed under `SKIPPED` with the reason. `--only ID [ID ...]` limits the
run to those finding ids, for example `--only seo.canonical.missing`; an id apply cannot
write is a usage error (exit 2). Put the URL before `--only`.

Today that means static HTML sites and Jekyll source pages that are `.html` files, plus
two canonical fixes on Next.js App Router and Astro pages (next section). A Markdown page
(Jekyll, Hugo, Astro `.md`) is located and named but never edited (the reason is printed).

`apply` and `prescribe` differ in one place: for a Next.js or Astro page, `prescribe`
still prints the generic deferral for the canonical fixes (its output is unchanged), while
`apply` expresses them through the adapter and prints that diff.

## What it refuses

These are refusals, not warnings. Nothing is guessed.

| Refused | Why |
|---|---|
| A path outside `--root`, a `..` path, or any symlink on the way to the file (file or directory, pointing anywhere) | A symlink could steer the write outside the project |
| `.env`, `.env.*`, `*.env` | Secrets |
| Key and credential files (`*.pem`, `*.key`, `id_rsa`, `.npmrc`, `credentials.json` and similar) | Secrets |
| Lockfiles (`package-lock.json`, `yarn.lock`, `pnpm-lock.yaml`, `poetry.lock`, `Cargo.lock`, `go.sum`, any `*.lock`, and similar) | Never edited |
| Anything inside `.git/`, `.omnirank/`, `node_modules/` | Never edited |
| Any file type other than `.html`/`.htm` | Only what the generators edit. The one widening: a framework adapter's own file types (`.tsx`, `.jsx`, `.ts`, `.js` for Next.js; `.astro` for Astro), only for a file the adapter edited **and** the locator found with confidence `exact`. `--allow-inferred` never widens the file types. Every other refusal in this table still applies to those files |
| A file with uncommitted changes, an untracked file, or a git-ignored file | Git could not restore your work. `--force` overrides. The check asks the repository that owns the file, so files inside a submodule or a nested repository are checked against that repository. The check never runs `git status` or any filter, diff or merge driver the repository configures: it compares the raw bytes with the committed blob, so a file that matches its blob only through a clean filter (for example Git LFS) reads as changed and is refused (a CRLF checkout of an LF blob is not a change) |
| A read-only file (no owner write bit) | `--force` overrides; the read-only mode is kept |
| A path whose case differs from the name on disk (`index.html` when the file is `Index.html`, on a case-insensitive filesystem) | The file the locator named is not the file on disk |
| A hard-linked file, a file owned by another user, a non-UTF-8 file | Replacing it would change more than its text |
| A project that is not a git repository | Git is the real rollback; without it only the journal can undo. `--force` overrides |
| A git merge, rebase, cherry-pick or revert in progress | Writing into a conflicted tree loses work. `--force` does **not** override this |
| Two URLs served by one file that each need a different edit | Which one is right cannot be decided |
| A combined edit that would break a JSON-LD block | Every change to that file is reverted and reported as an OmniRank bug |

When two different fixes touch overlapping lines of one file, the first is written and the
second is skipped with "re-run apply afterwards to pick it up".

Uncommitted changes in other files are left alone; apply prints one line saying the
working tree has uncommitted changes elsewhere.

## Framework adapters

An adapter turns an abstract page edit into a concrete edit of one framework's source
file. The adapter is chosen from the detected framework (`omnirank sweep` prints it as
`framework:`), never guessed:

| Framework detected | Adapter | Writes |
|---|---|---|
| static, Jekyll, Hugo | `html` | the `<head>` of `.html`/`.htm` files (Hugo's `.md` content is refused) |
| Next.js App Router | `nextjs` | the page's `export const metadata` object, and a JSON-LD `<script>` in the page component |
| Astro | `astro` | the page's own `<head>`, or the props it passes to its layout component |

Any other framework (Next.js pages router, Nuxt, SvelteKit, Eleventy, WordPress, unknown)
is skipped with the reason `no adapter for framework ...`.

The edits an adapter understands: set the title, the meta description, the canonical
URL, an Open Graph property (`og:title`, `og:description`, `og:url`, `og:type`,
`og:site_name`, `og:locale`, `og:image`), the robots meta, the `<html lang>`, and inject a
JSON-LD block (a single node, or the `@graph` that `omnirank schema generate` builds; an
empty `@graph` is never written).

Rules every adapter follows:

- **Replace, never duplicate.** An existing tag or field is edited in place. A JSON-LD
  block is matched by its nodes (`@type`, and `@id` when both sides have one) and
  replaced; a block that also holds other nodes is refused rather than overwritten. A value
  already equal to the requested one is left alone, so a second run finds nothing to write.
- **Refuse, never guess.** Two candidate tags, a tag outside `<head>`, a value computed by
  code, an existing JSON-LD block that does not parse or is computed: the edit is skipped
  with the reason and the other edits still go ahead.
- **Splice, never reformat.** Only the edited value or the inserted lines change; quotes,
  indentation and line endings follow the file.

What each adapter refuses:

- **HTML:** a page without exactly one `</head>`; a tag the HTML parser and the source
  scan count differently (for example inside an inline `<svg>`); a matching tag inside
  `<noscript>` (it is neither edited nor duplicated).
- **Next.js:** a file its lexer cannot follow (an unterminated string, comment or
  template literal, unbalanced brackets, a `<` it cannot read as JSX, such as a
  TypeScript generic arrow `<T,>()`). Exports and `return` statements are found with
  that lexer, so text inside strings, template literals, comments and JSX text is never
  mistaken for code. Also refused: a page that exports `generateMetadata` (it computes metadata at request
  time; OmniRank never rewrites a function body); a `metadata` object that is not a plain
  literal (a spread, a variable, a function call, a template literal with `${}`, a
  shorthand or computed key); a re-export (`export { metadata } from`, `export * from`);
  a Client Component (`'use client'`, also after a byte-order mark); `<html lang>`, which
  lives in the root layout and applies to every route. Next.js merges metadata shallowly,
  so adding `alternates`, `openGraph`, `robots` or `twitter` to a page is refused when a
  layout above it sets that object (or computes its metadata). When a layout sets
  `title.template` (or computes its metadata) the title is written as
  `title: { absolute: "..." }`, which renders exactly the requested text. A page with no
  metadata export gets one, inserted before `export default`. JSON-LD goes in as
  `<script type="application/ld+json" dangerouslySetInnerHTML={{ __html: "..." }} />`, the
  first child of the element returned by the only `return (` at the default-exported
  function's own body level (a `return (` inside a nested helper or callback does not
  count); any other component shape is refused. Existing `<script>` and `next/script`
  `<Script>` JSON-LD elements are recognised; if the file mentions `application/ld+json`
  anywhere the adapter could not account for, injection is refused.
- **Astro:** a value written as `{expression}` is edited only when it is a single
  `const name = "..."` in the frontmatter used exactly once; anything else is refused. A
  tag inside a template expression (`{noindex && <meta name="robots" ... />}`) is
  refused, because whether it renders is decided at build time. A page without its own
  `<head>` must be one imported layout component wrapping the whole
  template; the layout is read, never written, and an edit is made only when the layout
  renders that tag from a prop (`<title>{title}</title>`), by setting the prop on the page.
  A component or tag with a spread attribute (`<Base {...props}>`) is refused: a value set
  beside a spread may be overridden by it or override it. JSON-LD goes in as `<script type="application/ld+json" set:html={"..."} />`.

Only static routes are located for Astro: `src/pages/about.astro` or
`src/pages/about/index.astro`, or the `.md`, `.mdx` or `.html` page at those paths,
exactly one of them. The Astro adapter writes only `.astro` files, so a Markdown or
`.html` page in an Astro project is located and named but never written. Dynamic routes,
`_`-prefixed files and projects whose `astro.config` sets `base`, `i18n`, `redirects` or
`srcDir` (pages outside `src/pages/`) are not located. A
Next.js dynamic route is located with `inferred` confidence and never written by an adapter.

**Known limits of the adapters.** The Next.js lexer is not a full JavaScript parser, so
it refuses some valid files rather than risk misreading them:

- A `/` whose meaning depends on grammar the lexer does not track (after `)`, `}`, `!`,
  `++` or `--`) is refused when another `/` follows on the same line, because it could be
  a regular expression or a division. So `x! / y / 2`, `i++ / y / 2` and
  `if (s) /re/.test(s)` are refused. `obj.default / y` is read as a division.
- A page with no recognised `export const metadata` that mentions the word `metadata`
  anywhere else (a comment, a string, another declaration such as
  `export const a = 1, metadata = {...}`) is refused rather than given a second export.
  When the raw text and the code scan disagree about which `export const metadata` is
  real (for example one inside a template literal), the edit is refused.
- A string line continuation written as `\` followed by CRLF is not modelled and makes
  the file unreadable, so it is refused (`\` followed by LF is handled).
- A JSON-LD script whose `type` comes from elsewhere (`<script {...ldProps} />` with the
  type set in another module) is not recognised as JSON-LD. It is caught only when the
  text `application/ld+json` appears in the file; otherwise a duplicate block could be
  added.
- The directive prologue is read textually: `'use client'` is found after other
  directives such as `'use strict'`, and comments are skipped.

**What `omnirank apply` routes through an adapter today:** `seo.canonical.missing` (add a
canonical where none is declared: `alternates.canonical` on Next.js, a `<link
rel=canonical>` in an Astro page's head or a canonical prop its layout renders) and
`seo.canonical.chained` (repoint an existing canonical at a proven-terminal target), on
Next.js and Astro pages. The other edits (title, description, Open Graph, robots, lang,
JSON-LD) have no CLI flag yet; they are available from Python and use the same engine,
checks, journal and undo:

```python
from omnirank import adapters
from omnirank.apply import engine

edits = [adapters.set_title("Acme widgets"),
         adapters.set_description("We make widgets."),
         adapters.inject_jsonld(schema_result.jsonld)]   # from omnirank.schema.generate
detection, candidates = engine.plan_edits(".", "https://example.com/about", edits)
decision = engine.decide(".", candidates)           # refusals are in decision.skipped
engine.write(".", decision.changes, site="https://example.com")
```

The journal records the adapter for each file (`"adapter": "nextjs"`), and `undo` uses it
to apply the same file-type rule when restoring.

## How a write happens

1. Every file is re-read and its SHA-256 compared with the bytes the fix was computed
   from. Every patch must match the file byte for byte at the exact line it names (no
   offset search, no fuzz) and must reproduce the very diff that was printed.
2. Each new file body is written to a temporary file (`.omnirank-*.tmp`) next to the
   target, flushed to disk, and given the original file's permission bits.
3. The journal is written (status `pending`).
4. The targets are replaced with `os.replace`, each re-hashed just before. If any
   replace fails, or the run is interrupted (Ctrl-C), every target whose replace was
   started is re-hashed: one that holds apply's new bytes is restored, one that still
   holds its old bytes is left alone, and every temporary file is removed. The journal is
   marked `rolled-back` only when every target was verified back at its old bytes;
   otherwise it stays `pending`. An interrupted run exits 130.
5. The journal is marked `applied`.
6. Only now, `.omnirank/` is added to `.gitignore` if the project is a git repository and
   git does not already ignore it. That one line is appended (re-checked just before, so a
   concurrent edit is never overwritten); nothing else in `.gitignore` changes. `undo` does
   not remove it.

If anything in steps 1 to 3 fails, no file is changed and no temporary file is left. A
hash mismatch on one file stops the whole run: all files or none.

Two failure cases do leave files written, and both say so and name the command to run:

- the rollback in step 4 itself fails: the journal stays `pending`, the message names
  `omnirank undo <id>`, and exit is 1;
- the journal cannot be saved in step 5 (for example, disk full): the files are written,
  the journal stays `pending`, the message names `omnirank undo --last`, and exit is 2.

If the journal cannot be saved after a successful rollback, the message reports the
original error and that the journal still says `pending`; no file is changed, and a later
`undo --last` finds every file already at its old bytes.

`undo` handles a `pending` journal file by file.

LF and CRLF line endings, a missing final newline, a UTF-8 byte-order mark and any UTF-8
text (Bengali included) come out exactly as they went in, apart from the lines the diff
changes. A file that uses lone-CR line endings is one line to the diff machinery, so the
edit is spliced inline into that line and its bytes elsewhere are unchanged.

A second `apply --write` on an already-fixed tree finds no diff and writes nothing, not
even a journal. Idempotency comes from each fix detecting the existing shape (for example
an existing `rel=canonical`), never from marker comments.

Applied is not verified. `apply` edits source files; re-run `omnirank sweep` after you
build and deploy to confirm the rendered page.

## The journal

`.omnirank/journal/<id>.json`, where the id is a UTC timestamp such as
`20261129T153012123456Z`. For each file it records the path, `beforeSha256`,
`afterSha256`, `mode`, the fixes applied (`id`, `url`), a `reversePatch` and the
`preimage` (the original text). The journal stays on your machine and is git-ignored.

## Undo

```bash
omnirank undo --last --root .
omnirank undo 20261129T153012123456Z --root .
```

`undo` needs exactly one of `--last` or a journal id (exit 2 otherwise). `--last` picks the
newest journal that is still applied. For each file:

- if it still matches the journal's after-hash, the reverse patch is applied and the
  result must match the before-hash, or nothing is restored;
- if it already matches the before-hash, it is left alone;
- otherwise you edited it since, and undo refuses without changing anything. `--force`
  overwrites your edits with the recorded pre-image.

Undo writes the same way apply does: all files or none, atomic, permission bits kept. A
journal that was undone or rolled back cannot be undone again. Undo of an older journal
refuses if a later apply changed the same file; undo the later one first.

## Exit codes

| Command | 0 | 1 | 2 |
|---|---|---|---|
| `apply` | everything writable was written, or there was nothing to write, and no fix was refused | work left undone: a dry run has a diff, a fix was refused or deferred (dirty or read-only file, unsafe path, ambiguity, overlap), or the write was aborted. Nothing was written by an aborted write unless its rollback failed, which the message says | usage or config error (an unknown `--only` id, `--force` with `--allow-inferred`), the journal could not be saved after the files were written, or a page could not be fetched so the audit is incomplete and there is nothing else to write (not a clean result: the note names the pages) |
| `undo` | restored | refused (edited since, already undone, nothing to undo) | usage error, or a file could not be read or written |

Exit 130 means the run was interrupted. The message says what is on disk: nothing was
written yet; every replaced file was rolled back and verified; the rollback did not
complete (with the `omnirank undo <id>` command to run); or every file was written and
only the bookkeeping after it was cut short (with the undo command). It never claims a
rollback that did not happen. The same applies to an interrupted `undo`. If `undo`
restores the files but cannot mark the journal undone, it says the files were restored and
exits 2; running it again updates the journal.

Fixes the generators decline (display-only, already fixed) do not turn exit 0 into 1;
fixes apply itself refused do.

## `prescribe --write`

`omnirank prescribe --write` (and the deprecated `fix --write`) still exits 2 and writes
nothing. Its message now ends by pointing at `omnirank apply --write`. `prescribe` stays
preview-only.

## Not guaranteed

- That your project still builds after a write.
- That rankings or AI citations change.
- File owner, group, extended attributes and ACLs are not carried over by the atomic
  replace; only the permission bits are. Files owned by another user are refused for this
  reason.
- Someone with write access to the project tree who swaps a directory for a symlink in the
  instant between the check and the write is not defended against.
