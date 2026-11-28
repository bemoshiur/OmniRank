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
`.html`/`.htm` files, and only when every check below passes:

- the locator found the file with confidence `exact`. A file found with `inferred`
  confidence is written only with `--allow-inferred`, and that flag lifts nothing else:
  the tier, blast-radius and protected-surface ceilings still apply, and the fix is still
  labelled `unsafe` in the output;
- applicability allows it (a file serving more than one route is never written);
- the file is safe to touch (next section);
- the diff applies to the file's current bytes exactly.

Everything else is listed under `SKIPPED` with the reason. `--only ID [ID ...]` limits the
run to those finding ids, for example `--only seo.canonical.missing`; an id apply cannot
write is a usage error (exit 2). Put the URL before `--only`.

Today that means static HTML sites and Jekyll source pages that are `.html` files. A
Next.js metadata export or a Markdown page (Jekyll, Hugo) is located and named but never
edited (the reason is printed), and there is no framework adapter that writes Next.js or
Astro files yet.

## What it refuses

These are refusals, not warnings. Nothing is guessed.

| Refused | Why |
|---|---|
| A path outside `--root`, a `..` path, or any symlink on the way to the file (file or directory, pointing anywhere) | A symlink could steer the write outside the project |
| `.env`, `.env.*`, `*.env` | Secrets |
| Key and credential files (`*.pem`, `*.key`, `id_rsa`, `.npmrc`, `credentials.json` and similar) | Secrets |
| Lockfiles (`package-lock.json`, `yarn.lock`, `pnpm-lock.yaml`, `poetry.lock`, `Cargo.lock`, `go.sum`, any `*.lock`, and similar) | Never edited |
| Anything inside `.git/`, `.omnirank/`, `node_modules/` | Never edited |
| Any file type other than `.html`/`.htm` | Only what the generators edit |
| A file with uncommitted changes, an untracked file, or a git-ignored file | Git could not restore your work. `--force` overrides |
| A hard-linked file, a file owned by another user, a non-UTF-8 file | Replacing it would change more than its text |
| A project that is not a git repository | Git is the real rollback; without it only the journal can undo. `--force` overrides |
| A git merge, rebase, cherry-pick or revert in progress | Writing into a conflicted tree loses work. `--force` does **not** override this |
| Two URLs served by one file that each need a different edit | Which one is right cannot be decided |
| A combined edit that would break a JSON-LD block | Every change to that file is reverted and reported as an OmniRank bug |

When two different fixes touch overlapping lines of one file, the first is written and the
second is skipped with "re-run apply afterwards to pick it up".

## How a write happens

1. Every file is re-read and its SHA-256 compared with the bytes the fix was computed
   from. Every patch must match the file byte for byte at the exact line it names (no
   offset search, no fuzz) and must reproduce the very diff that was printed.
2. Each new file body is written to a temporary file next to the target, flushed to disk,
   and given the original file's permission bits.
3. `.omnirank/` is added to `.gitignore` if the project is a git repository and git does
   not already ignore it. That one line is appended; nothing else in `.gitignore` changes.
   `undo` does not remove it.
4. The journal is written (status `pending`).
5. The targets are replaced with `os.replace`. If any replace fails, the files already
   replaced are put back and the journal is marked `rolled-back`.
6. The journal is marked `applied`.

If anything in steps 1 to 4 fails, no file is changed. A hash mismatch on one file stops
the whole run: all files or none. Line endings (LF, CRLF, lone CR), a missing final
newline and any UTF-8 text (Bengali included) come out exactly as they went in, apart from
the lines the diff changes.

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
| `apply` | nothing to write, or everything writable was written | a dry run has a diff, or the write was refused or aborted (nothing written) | usage or config error, including an unknown `--only` id |
| `undo` | restored | refused (edited since, already undone, nothing to undo) | usage error |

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
