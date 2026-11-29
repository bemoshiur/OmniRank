"""Confined, symlink-safe file writes for report output.

The output path is resolved against a root directory; ``..`` escapes, absolute paths outside
the root, symlinked path components and a final symlink are refused, and names that look like
secrets, keys or lockfiles are never written (a report must not overwrite them).
"""
from __future__ import annotations

import os
from pathlib import Path

DENY_NAMES = frozenset({"credentials.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
                        "poetry.lock", "cargo.lock", "gemfile.lock", "composer.lock",
                        "uv.lock", "pipfile.lock", "go.sum", "known_hosts",
                        "authorized_keys"})
DENY_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".lock", ".keystore", ".jks")
DENY_PREFIXES = (".env", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", ".npmrc", ".netrc")


class WriteRefused(Exception):
    """The output path is not a safe place to write."""


def _denied(name: str) -> bool:
    low = name.lower()
    return (low in DENY_NAMES or low.endswith(DENY_SUFFIXES) or low.startswith(DENY_PREFIXES))


def checked_path(root: str | Path, rel: str | Path) -> Path:
    """The absolute target for ``rel`` under ``root`` after every safety check (nothing is
    created)."""
    raw = str(rel)
    if not raw or "\x00" in raw:
        raise WriteRefused("empty or invalid output path")
    base = Path(os.path.normpath(Path(root).absolute()))
    target = Path(os.path.normpath((base / raw) if not os.path.isabs(raw) else raw))
    if target != base and base not in target.parents:
        raise WriteRefused(f"{raw!r} is outside the project root {base}; refusing to write it")
    if target == base:
        raise WriteRefused("the output path is the root directory")
    if _denied(target.name):
        raise WriteRefused(f"{target.name!r} looks like a secret, key or lockfile; "
                           "refusing to write it")
    cur = base
    for part in target.relative_to(base).parts:
        cur = cur / part
        if cur.is_symlink():
            raise WriteRefused(f"{cur} is a symlink; refusing to write through it")
    return target


def write_text(root: str | Path, rel: str | Path, text: str) -> Path:
    target = checked_path(root, rel)
    target.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(target, flags, 0o644)
    except OSError as exc:
        raise WriteRefused(f"cannot write {target}: {exc.strerror or exc}") from None
    try:
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)
    return target
