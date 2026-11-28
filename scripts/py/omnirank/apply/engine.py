"""`omnirank apply` and `omnirank undo`: the only code that writes user files.

Built to refuse rather than to guess. The fix generators in `omnirank.fixes`
never write; they return unified diffs. This module decides which of those
diffs may be written, writes them, and can put them back. The contracts are
the write guarantees in docs/research/2026-08-04-automation-architecture.md
SS2.5-2.6 and spec SS18:

- Dry run is the default; `write()` is only reached behind `--write`.
- Only `exact` locator confidence is written (`inferred` with
  --allow-inferred, which lifts nothing else: tier, blast radius and protected
  surfaces still cap applicability).
- Never outside --root, never through a symlink, never `.env*`, key files,
  lockfiles, VCS/dependency directories, and only the file types the
  generators edit (.html/.htm).
- Never over uncommitted work: a dirty, untracked or git-ignored target is
  skipped unless --force. A merge/rebase/cherry-pick in progress refuses
  everything, --force or not. A non-git project refuses unless --force.
- Hash-checked: a patch applies only when every context line matches the file
  byte for byte at its exact line, the file's bytes are unchanged since the
  generator read them, and the whole patch round-trips to the very diff that
  was shown. Bytes outside the hunks are never touched (G2).
- All or nothing across files: every file is re-hashed and staged to a temp
  file next to it before ANY file is replaced; a failure while replacing rolls
  back the files already replaced.
- Atomic per file: temp file in the same directory, fsync, original mode,
  `os.replace`. Line endings and encoding are preserved because the bytes are
  decoded as strict UTF-8 and re-encoded unchanged; nothing is normalised.
- Journaled and reversible: `.omnirank/journal/<id>.json` records each file's
  before/after SHA-256, mode, the fixes applied, a reverse patch and the
  pre-image; `undo()` refuses when the user edited a file since (G5).
- Idempotent: generators detect existing shape, so a second run produces no
  diff and writes nothing -- not even a journal (G3).
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import tempfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path, PurePosixPath

from bs4 import BeautifulSoup

from .. import __version__
from ..fixes import FixOutcome, generate
from ..fixes.base import newline_style, unified_diff
from ..framework import Detection, detect
from ..html import find_ldjson_scripts
from ..locator import Location, blast_radius, locate
from ..report import Finding
from . import journal, patch

# The file types the generators actually edit. A wider allow-list would be
# write access nothing has earned yet.
WRITABLE_SUFFIXES = (".html", ".htm")

LOCKFILES = frozenset({
    "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml",
    "bun.lock", "bun.lockb", "deno.lock", "poetry.lock", "pipfile.lock", "pdm.lock",
    "uv.lock", "cargo.lock", "gemfile.lock", "composer.lock", "go.sum", "go.work.sum",
    "mix.lock", "pubspec.lock", "podfile.lock", "packages.lock.json", "flake.lock",
})
SECRET_NAMES = frozenset({
    ".npmrc", ".pypirc", ".netrc", ".htpasswd", ".git-credentials", ".dockercfg",
    "credentials", "credentials.json", "secrets.json", "secrets.yml", "secrets.yaml",
    "service-account.json", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519",
    "id_rsa.pub", "id_dsa.pub", "id_ecdsa.pub", "id_ed25519.pub",
})
SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".crt", ".cer",
                   ".der", ".csr", ".gpg", ".asc", ".kdbx", ".ppk", ".p8")
PROTECTED_DIRS = frozenset({".git", ".hg", ".svn", ".omnirank", "node_modules"})
IN_PROGRESS = (("MERGE_HEAD", "merge"), ("CHERRY_PICK_HEAD", "cherry-pick"),
               ("REVERT_HEAD", "revert"), ("REBASE_HEAD", "rebase"),
               ("rebase-merge", "rebase"), ("rebase-apply", "rebase or am"))

UP_TO_DATE = "already in the desired state; nothing to write"
TEMP_PREFIX = ".omnirank-"


class ApplyAborted(Exception):
    """The write was refused or failed; the message says what is on disk."""


class UndoRefused(Exception):
    """The undo was refused; nothing was restored."""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --- planning --------------------------------------------------------------------


@dataclass(frozen=True)
class Candidate:
    """One generator outcome plus the file bytes it was computed from.

    `stable` is False when the file's bytes differed before and after the
    generator read it -- the diff may describe neither version.
    """

    finding: Finding
    location: Location
    outcome: FixOutcome
    snapshot: bytes | None
    stable: bool


def _read(root: Path, rel: str | None) -> bytes | None:
    if rel is None:
        return None
    try:
        return (Path(root) / rel).read_bytes()
    except OSError:
        return None


def make_candidate(finding: Finding, location: Location, *, root: str | Path,
                   routes_served: int | None, findings: Sequence[Finding],
                   allow_inferred: bool) -> Candidate:
    before = _read(Path(root), location.path)
    outcome = generate(finding, location, root=root, routes_served=routes_served,
                       findings=findings, allow_inferred=allow_inferred)
    after = _read(Path(root), location.path)
    return Candidate(finding=finding, location=location, outcome=outcome,
                     snapshot=before, stable=before == after)


def plan(config, root: str | Path, *, audit: Callable, only: Iterable[str] | None = None,
         allow_inferred: bool = False) -> tuple[Detection, list[Candidate]]:
    """The same fix plan `prescribe` computes, keeping each file's snapshot."""
    selected = set(only) if only else None
    report = audit(config)
    detection = detect(root)
    candidates: list[Candidate] = []
    for finding in report.findings:
        if finding.fix_tier != "mechanical":
            continue
        if selected is not None and finding.id not in selected:
            continue
        location = locate(finding.url, detection=detection, root=root)
        candidates.append(make_candidate(
            finding, location, root=root,
            routes_served=blast_radius(location, detection=detection, root=root),
            findings=report.findings, allow_inferred=allow_inferred))
    return detection, candidates


# --- path safety -------------------------------------------------------------------


def _name_refusal(rel: str) -> str | None:
    pure = PurePosixPath(rel)
    if not rel or pure.is_absolute() or any(p in ("", ".", "..") for p in rel.split("/")):
        return f"refused: {rel!r} is outside the project root or not a plain relative path"
    for part in pure.parts[:-1]:
        if part.lower() in PROTECTED_DIRS:
            return f"refused: {rel} is inside {part}/, which OmniRank never edits"
    name = pure.name.lower()
    if name == ".env" or name.startswith(".env.") or name.endswith(".env"):
        return f"refused: {pure.name} is an environment file; OmniRank never edits .env files"
    if name in LOCKFILES or name.endswith(".lock"):
        return f"refused: {pure.name} is a lockfile; OmniRank never edits lockfiles"
    if name in SECRET_NAMES or name.endswith(SECRET_SUFFIXES):
        return (f"refused: {pure.name} looks like a key or credential file; "
                "OmniRank never edits those")
    if not name.endswith(WRITABLE_SUFFIXES):
        return (f"refused: {rel} is not an .html/.htm file; apply only writes the "
                "file types its generators edit (.html, .htm)")
    return None


def check_target(root: str | Path, rel: str) -> str | None:
    """None when `rel` may be written, else the refusal reason.

    Walks every component with lstat: a symlink anywhere below the root --
    file or directory, pointing inside or outside -- is refused, never
    followed. Then requires a single-link regular file whose resolved path is
    still inside the resolved root.
    """
    reason = _name_refusal(rel)
    if reason is not None:
        return reason
    try:
        real_root = Path(root).resolve(strict=True)
    except OSError:
        return f"refused: project root {root} does not exist"
    current = real_root
    for part in PurePosixPath(rel).parts:
        current = current / part
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            return f"refused: {rel} does not exist"
        except OSError as exc:
            return f"refused: {rel} cannot be inspected ({exc.strerror})"
        if stat.S_ISLNK(info.st_mode):
            return (f"refused: {rel} goes through a symlink "
                    f"({current.relative_to(real_root)}); apply never writes through "
                    "symlinks, so it cannot be steered outside the project root")
    if not stat.S_ISREG(info.st_mode):
        return f"refused: {rel} is not a regular file"
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        return (f"refused: {rel} is owned by another user; replacing it would "
                "silently change its owner")
    if info.st_nlink > 1:
        return (f"refused: {rel} is hard-linked ({info.st_nlink} links); replacing it "
                "would silently split it from its other names")
    if not current.resolve().is_relative_to(real_root):
        return f"refused: {rel} resolves outside the project root"
    return None


# --- git ------------------------------------------------------------------------


class _Git:
    """Read-only git queries. Never changes the repository."""

    def __init__(self, root: Path):
        self.root = root

    def run(self, *args: str, literal: bool = True) -> subprocess.CompletedProcess | None:
        # --literal-pathspecs: a file named ":(glob)*" is that file, never a
        # pattern. core.fsmonitor=false: never launch a repo-configured hook.
        env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}
        flags = ["--literal-pathspecs"] if literal else []
        try:
            return subprocess.run(
                ["git", "-c", "core.fsmonitor=false", *flags, "-C", str(self.root),
                 *args],
                check=False, capture_output=True, env=env, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return None

    @cached_property
    def toplevel(self) -> Path | None:
        result = self.run("rev-parse", "--show-toplevel")
        if result is None or result.returncode != 0:
            return None
        return Path(result.stdout.decode("utf-8", "replace").strip())

    def in_progress(self) -> str | None:
        result = self.run("rev-parse", "--absolute-git-dir")
        if result is None or result.returncode != 0:
            return None
        git_dir = Path(result.stdout.decode("utf-8", "replace").strip())
        for marker, name in IN_PROGRESS:
            if (git_dir / marker).exists():
                return name
        return None

    def dirty_reason(self, rel: str) -> str | None:
        if self.toplevel is None:
            return None        # preflight() already refused unless --force
        result = self.run("status", "--porcelain=v1", "-z", "--ignored=matching",
                          "--untracked-files=all", "--", rel)
        if result is None or result.returncode != 0:
            return (f"refused: `git status` failed for {rel}, so it cannot be proven "
                    "free of uncommitted work (pass --force to override)")
        code = result.stdout[:2]
        if not code:
            return None
        if code == b"!!":
            return (f"refused: {rel} is ignored by git, so git cannot restore it "
                    "(pass --force to override)")
        if code == b"??":
            return (f"refused: {rel} is untracked -- uncommitted work git cannot "
                    "restore (commit it first, or pass --force)")
        return (f"refused: {rel} has uncommitted changes (commit or stash them "
                "first, or pass --force)")

    def is_ignored(self, rel: str) -> bool | None:
        # check-ignore rejects --literal-pathspecs; only ever called with a
        # fixed, magic-free path.
        result = self.run("check-ignore", "-q", "--no-index", "--", rel, literal=False)
        if result is None or result.returncode not in (0, 1):
            return None
        return result.returncode == 0


def preflight(root: str | Path, *, force: bool) -> str | None:
    """A refusal that applies to the whole write, or None."""
    root = Path(root)
    if not root.is_dir():
        return f"refused: project root {root} is not a directory"
    git = _Git(root)
    if git.toplevel is None:
        if force:
            return None
        return (f"refused: {root} is not a git repository, so git cannot restore "
                "what apply writes. The journal (`omnirank undo`) would be the only "
                "recovery; pass --force to accept that.")
    operation = git.in_progress()
    if operation is not None:
        return (f"refused: a git {operation} is in progress in {root}; finish or "
                "abort it first. --force does not override this.")
    return None


# --- deciding -----------------------------------------------------------------------


@dataclass(frozen=True)
class Skip:
    finding_id: str
    url: str
    path: str | None
    reason: str


@dataclass(frozen=True)
class FileChange:
    path: str
    before: bytes
    after: bytes
    fixes: tuple[tuple[str, str], ...]

    @property
    def diff(self) -> str:
        return unified_diff(self.path, self.before.decode("utf-8"),
                            self.after.decode("utf-8"))


@dataclass(frozen=True)
class Decision:
    changes: list[FileChange]
    skipped: list[Skip]


def _jsonld_health(text: str) -> tuple[int, int]:
    """(JSON-LD blocks, blocks that parse) -- the G1 well-formedness probe."""
    blocks = find_ldjson_scripts(BeautifulSoup(text, "lxml"))
    ok = 0
    for block in blocks:
        try:
            json.loads(block.string or "")
            ok += 1
        except (json.JSONDecodeError, RecursionError):
            pass
    return len(blocks), ok


def _overlaps(a: patch.Hunk, b: patch.Hunk) -> bool:
    # Touching counts: two hunks sharing a boundary line are coupled edits.
    return a.old_index <= b.old_end and b.old_index <= a.old_end


def _merge(rel: str, accepted: list, skipped: list[Skip]) -> dict | None:
    """Combine the accepted fixes for one file, refusing anything ambiguous.

    - The same fix id with the SAME diff (two URLs served by one file, both
      needing the identical edit) is one edit, recorded under both URLs.
    - The same fix id with DIFFERENT diffs (e.g. `/` and `/index.html` both
      wanting their own canonical in one file) is a genuine ambiguity: every
      candidate for that id is refused rather than letting order pick.
    - Different ids whose hunks overlap or touch: the first wins, the rest
      are deferred to the next run (re-queue, never merge).
    """
    by_id: dict[str, list] = {}
    for item in accepted:
        by_id.setdefault(item[0].outcome.finding_id, []).append(item)
    snapshot = accepted[0][0].snapshot
    text = accepted[0][2]
    hunks: list[patch.Hunk] = []
    fixes: list[tuple[str, str]] = []
    for finding_id, items in by_id.items():
        if len({item[0].outcome.diff for item in items}) > 1:
            urls = ", ".join(item[0].outcome.url for item in items)
            for item in items:
                skipped.append(Skip(finding_id, item[0].outcome.url, rel, (
                    f"refused: {len(items)} URLs ({urls}) are served by {rel} and "
                    f"each needs a different {finding_id} edit; which one is right "
                    "cannot be decided here")))
            continue
        _, parsed, _ = items[0]
        if any(item[0].snapshot != snapshot for item in items):
            for item in items:
                skipped.append(Skip(finding_id, item[0].outcome.url, rel,
                                    "the file changed between two fixes' plans; "
                                    "re-run apply"))
            continue
        if any(_overlaps(new, old) for new in parsed.hunks for old in hunks):
            for item in items:
                skipped.append(Skip(finding_id, item[0].outcome.url, rel, (
                    f"overlaps another fix to {rel} in this run; re-run apply "
                    "afterwards to pick it up")))
            continue
        hunks.extend(parsed.hunks)
        fixes.extend((finding_id, item[0].outcome.url) for item in items)
    if not hunks:
        return None
    return {"before": snapshot, "text": text, "hunks": hunks, "fixes": fixes}


def decide(root: str | Path, candidates: Sequence[Candidate], *, force: bool = False,
           allow_inferred: bool = False) -> Decision:
    """Which candidates may be written. Reads only; writes nothing."""
    root = Path(root)
    git = _Git(root)
    dirty_cache: dict[str, str | None] = {}
    files: dict[str, list] = {}
    skipped: list[Skip] = []

    for cand in candidates:
        out = cand.outcome
        rel = cand.location.path

        def skip(reason: str, *, _out=out, _rel=rel) -> None:
            skipped.append(Skip(_out.finding_id, _out.url, _rel, reason))

        if not out.fixed:
            skip(out.reason or "no diff")
            continue
        if out.diff == "":
            skip(UP_TO_DATE)
            continue
        confidence = cand.location.confidence
        if not (confidence == "exact" or (confidence == "inferred" and allow_inferred)):
            skip(f"locator confidence is {confidence}; only exact locations are written "
                 "(inferred ones with --allow-inferred)")
            continue
        if rel is None or out.path != rel:
            skip("the fix does not name the located file; refusing")
            continue
        reason = check_target(root, rel)
        if reason is not None:
            skip(reason)
            continue
        if not cand.stable or cand.snapshot is None:
            skip("the file changed while the fix plan was being computed; re-run apply")
            continue
        if _read(root, rel) != cand.snapshot:
            skip("the file changed after the fix plan was computed; re-run apply")
            continue
        if not force:
            if rel not in dirty_cache:
                dirty_cache[rel] = git.dirty_reason(rel)
            if dirty_cache[rel] is not None:
                skip(dirty_cache[rel])
                continue
        try:
            text = cand.snapshot.decode("utf-8")
        except UnicodeDecodeError:
            skip(f"refused: {rel} is not valid UTF-8; it is never re-encoded")
            continue
        try:
            parsed = patch.parse(out.diff)
            if parsed.path != rel:
                raise patch.PatchError(f"patch names {parsed.path}, not {rel}")
            alone = patch.apply(text, parsed)
            if unified_diff(rel, text, alone) != out.diff:
                raise patch.PatchError("patch does not round-trip to the diff shown")
        except patch.PatchError as exc:
            skip(f"refused: the diff does not apply cleanly to {rel} ({exc})")
            continue

        files.setdefault(rel, []).append((cand, parsed, text))

    changes: list[FileChange] = []
    for rel, accepted in files.items():
        entry = _merge(rel, accepted, skipped)
        if entry is None:
            continue
        after = patch.apply_hunks(entry["text"], entry["hunks"])
        blocks_before, ok_before = _jsonld_health(entry["text"])
        blocks_after, ok_after = _jsonld_health(after)
        if blocks_after != blocks_before or ok_after < ok_before:
            for finding_id, url in entry["fixes"]:
                skipped.append(Skip(finding_id, url, rel, (
                    "refused: the combined edit would break a JSON-LD block in "
                    f"{rel}; reverting every change to that file (an OmniRank bug "
                    "-- please report it)")))
            continue
        changes.append(FileChange(path=rel, before=entry["before"],
                                  after=after.encode("utf-8"),
                                  fixes=tuple(entry["fixes"])))
    return Decision(changes=changes, skipped=skipped)


# --- writing ----------------------------------------------------------------------


@dataclass
class _Staged:
    rel: str
    target: Path
    expected: bytes
    new: bytes
    mode: int
    tmp: str | None = None


def _stage(item: _Staged) -> None:
    fd, tmp = tempfile.mkstemp(prefix=TEMP_PREFIX, suffix=".tmp", dir=item.target.parent)
    item.tmp = tmp
    with os.fdopen(fd, "wb") as handle:
        handle.write(item.new)
        handle.flush()
        os.fchmod(handle.fileno(), item.mode)
        os.fsync(handle.fileno())


def _discard(items: Iterable[_Staged]) -> None:
    for item in items:
        if item.tmp is not None:
            try:
                os.unlink(item.tmp)
            except FileNotFoundError:
                pass
            item.tmp = None


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _prepare(root: Path, entries: Iterable[tuple[str, bytes, bytes, int | None]],
             error: type[Exception]) -> list[_Staged]:
    """Re-check every target and stage every temp file. Replaces nothing.

    `entries` is (rel, expected current bytes, new bytes, mode or None to keep
    the file's current mode). Raises `error` -- with every temp file removed --
    if any target fails any check.
    """
    items: list[_Staged] = []
    try:
        for rel, expected, new, mode in entries:
            reason = check_target(root, rel)
            if reason is not None:
                raise error(f"{reason}; nothing was written")
            target = root / rel
            current = target.read_bytes()
            if current != expected:
                raise error(
                    f"{rel} changed since the plan was computed (expected sha256 "
                    f"{_sha(expected)[:12]}, found {_sha(current)[:12]}); nothing "
                    "was written -- re-run to see a fresh diff")
            item = _Staged(rel, target, expected, new,
                           stat.S_IMODE(target.stat().st_mode) if mode is None else mode)
            items.append(item)
            _stage(item)
    except OSError as exc:
        _discard(items)
        raise error(f"could not stage the write ({exc}); nothing was written") from exc
    except BaseException:
        _discard(items)
        raise
    return items


def _commit(items: list[_Staged]) -> Exception | None:
    """Replace every target; on failure roll back the ones already replaced.

    Returns None on success. Otherwise every replaced file has been restored
    and the error is returned -- with "ROLLBACK FAILED" in it if a restore
    itself failed.
    """
    replaced: list[_Staged] = []
    try:
        for item in items:
            if item.target.read_bytes() != item.expected:
                raise OSError(f"{item.rel} changed while the write was in progress")
            os.replace(item.tmp, item.target)
            item.tmp = None
            replaced.append(item)
    except OSError as exc:
        failures: list[str] = []
        for item in reversed(replaced):
            restore = _Staged(item.rel, item.target, item.new, item.expected, item.mode)
            try:
                _stage(restore)
                os.replace(restore.tmp, restore.target)
                restore.tmp = None
            except OSError as rollback_exc:
                _discard([restore])
                failures.append(f"{item.rel}: {rollback_exc}")
        _discard(items)
        if failures:
            return OSError(f"{exc}; ROLLBACK FAILED for {'; '.join(failures)}")
        return exc
    for parent in {item.target.parent for item in items}:
        _fsync_dir(parent)
    return None


@dataclass(frozen=True)
class WriteResult:
    journal_id: str
    journal_path: Path
    files: list[str]
    notes: list[str]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def ensure_gitignored(root: Path) -> str | None:
    """Make sure `.omnirank/` is git-ignored. Returns a note for the user.

    Only in a git repository, only by appending `.omnirank/` to the root's
    `.gitignore` (created if absent), and only when the entry is missing.
    Nothing else in the file changes.
    """
    git = _Git(root)
    if git.toplevel is None:
        return None
    probe = ".omnirank/journal/probe.json"
    ignored = git.is_ignored(probe)
    if ignored:
        return None
    if ignored is None:
        return ("warning: could not ask git whether `.omnirank/` is ignored; make "
                "sure it is before committing")
    path = root / ".gitignore"
    if path.is_symlink() or (path.exists() and not path.is_file()):
        return ("warning: .gitignore is not a regular file; add `.omnirank/` to it "
                "yourself so journals are never committed")
    try:
        before = path.read_bytes() if path.exists() else b""
        text = before.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return ("warning: .gitignore could not be read as UTF-8; add `.omnirank/` "
                "to it yourself")
    eol = newline_style(text)
    sep = "" if not text or text.endswith(("\n", "\r")) else eol
    after = (text + sep + ".omnirank/" + eol).encode("utf-8")
    if path.exists():
        mode = stat.S_IMODE(path.stat().st_mode)
    else:
        mask = os.umask(0)
        os.umask(mask)
        mode = 0o666 & ~mask
    item = _Staged(".gitignore", path, before, after, mode)
    try:
        _stage(item)
        os.replace(item.tmp, path)
    except OSError as exc:
        _discard([item])
        return f"warning: could not add `.omnirank/` to .gitignore ({exc})"
    if git.is_ignored(probe) is False:
        return ("warning: added `.omnirank/` to .gitignore but git still does not "
                "ignore it (a negation rule?); check before committing")
    return "added `.omnirank/` to .gitignore"


def write(root: str | Path, changes: Sequence[FileChange], *, site: str) -> WriteResult:
    """Write `changes` all-or-nothing, journaled. Raises ApplyAborted."""
    if not changes:
        raise ValueError("nothing to write")
    root = Path(root).resolve()
    try:
        journal.journal_dir(root, create=False)
    except journal.JournalError as exc:
        raise ApplyAborted(f"{exc}; nothing was written") from exc
    items = _prepare(root, ((c.path, c.before, c.after, None) for c in changes),
                     ApplyAborted)
    notes: list[str] = []
    try:
        gitignore_note = ensure_gitignored(root)
        if gitignore_note:
            notes.append(gitignore_note)
        record = {
            "version": journal.VERSION,
            "tool": {"name": "omnirank", "version": __version__},
            "createdAt": _now(),
            "status": "pending",
            "root": str(root),
            "site": site,
            "files": [{
                "path": c.path,
                "beforeSha256": _sha(c.before),
                "afterSha256": _sha(c.after),
                "mode": oct(item.mode),
                "fixes": [{"id": fid, "url": url} for fid, url in c.fixes],
                "reversePatch": unified_diff(c.path, c.after.decode("utf-8"),
                                             c.before.decode("utf-8")),
                "preimage": c.before.decode("utf-8"),
            } for c, item in zip(changes, items, strict=True)],
        }
        journal_id, journal_path = journal.create(root, record)
        record["id"] = journal_id
    except (OSError, journal.JournalError) as exc:
        _discard(items)
        raise ApplyAborted(f"could not write the journal ({exc}); nothing was "
                           "written") from exc
    except BaseException:
        _discard(items)
        raise

    error = _commit(items)
    if error is not None:
        record["status"] = "rolled-back" if "ROLLBACK FAILED" not in str(error) \
            else "pending"
        record["error"] = str(error)
        journal.save(journal_path, record)
        if record["status"] == "pending":
            raise ApplyAborted(
                f"the write failed part-way ({error}). Run `omnirank undo "
                f"{journal_id}` to restore what was written.")
        raise ApplyAborted(f"the write failed ({error}); every file already replaced "
                           "was rolled back, so nothing changed")

    record["status"] = "applied"
    record["appliedAt"] = _now()
    journal.save(journal_path, record)
    for item in items:
        if _read(root, item.rel) != item.new:
            notes.append(f"warning: {item.rel} changed again right after it was "
                         "written; check it")
    return WriteResult(journal_id=journal_id, journal_path=journal_path,
                       files=[item.rel for item in items], notes=notes)


# --- undo ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UndoResult:
    journal_id: str
    restored: list[str]
    already: list[str]


def _undoable(data: dict) -> bool:
    return data.get("status") in ("applied", "pending")


def undo(root: str | Path, journal_id: str | None = None, *, last: bool = False,
         force: bool = False) -> UndoResult:
    """Restore the files one journal wrote. Raises UndoRefused."""
    root = Path(root).resolve()
    try:
        if last:
            data = None
            for candidate in reversed(journal.list_ids(root)):
                loaded = journal.load(root, candidate)
                if _undoable(loaded):
                    data = loaded
                    break
            if data is None:
                raise UndoRefused(f"nothing to undo: no applied journal under "
                                  f"{root / journal.JOURNAL_DIR}")
        else:
            if journal_id is None or not journal.is_valid_id(journal_id):
                raise UndoRefused(f"{journal_id!r} is not a journal id (expected "
                                  "something like 20261129T153012123456Z)")
            data = journal.load(root, journal_id)
    except journal.JournalError as exc:
        raise UndoRefused(str(exc)) from exc

    journal_id = data["id"]
    status = data.get("status")
    if status == "undone":
        raise UndoRefused(f"journal {journal_id} was already undone")
    if not _undoable(data):
        raise UndoRefused(f"journal {journal_id} has status {status!r}; nothing it "
                          "describes is applied")
    git = _Git(root)
    operation = git.in_progress() if git.toplevel is not None else None
    if operation is not None:
        raise UndoRefused(f"a git {operation} is in progress; finish or abort it first")

    entries: list[tuple[str, bytes, bytes, int | None]] = []
    restored: list[str] = []
    already: list[str] = []
    conflicts: list[str] = []
    for entry in data["files"]:
        try:
            rel = entry["path"]
            before_sha, after_sha = entry["beforeSha256"], entry["afterSha256"]
            reverse, preimage = entry["reversePatch"], entry["preimage"]
            if not all(isinstance(v, str) for v in (rel, before_sha, after_sha,
                                                     reverse, preimage)):
                raise TypeError
        except (KeyError, TypeError) as exc:
            raise UndoRefused(f"journal {journal_id} has a malformed file entry") from exc
        reason = check_target(root, rel)
        if reason is not None:
            raise UndoRefused(f"{reason}; nothing was restored")
        original = preimage.encode("utf-8")
        if _sha(original) != before_sha:
            raise UndoRefused(f"journal {journal_id} is inconsistent for {rel} (its "
                              "pre-image does not match its before-hash); nothing "
                              "was restored")
        current = (root / rel).read_bytes()
        if _sha(current) == before_sha:
            already.append(rel)
            continue
        if _sha(current) == after_sha:
            try:
                reverted = patch.apply(current.decode("utf-8"),
                                       patch.parse(reverse)).encode("utf-8")
            except (patch.PatchError, UnicodeDecodeError) as exc:
                raise UndoRefused(f"the reverse patch for {rel} does not apply "
                                  f"({exc}); nothing was restored") from exc
            if reverted != original:
                raise UndoRefused(f"the reverse patch for {rel} does not reproduce the "
                                  "recorded pre-image; nothing was restored")
        elif force:
            reverted = original
        else:
            conflicts.append(rel)
            continue
        entries.append((rel, current, reverted, None))
        restored.append(rel)

    if conflicts:
        raise UndoRefused(
            f"refused: {', '.join(conflicts)} changed since apply wrote it (its "
            "sha256 matches neither the journal's after-hash nor its before-hash); "
            "nothing was restored. Pass --force to overwrite those edits with the "
            "pre-apply content.")

    if entries:
        items = _prepare(root, entries, UndoRefused)
        error = _commit(items)
        if error is not None:
            raise UndoRefused(f"the restore failed ({error}); files already restored "
                              "were rolled back")

    data["status"] = "undone"
    data["undoneAt"] = _now()
    journal.save(journal.path_for(root, journal_id), data)
    return UndoResult(journal_id=journal_id, restored=restored, already=already)
