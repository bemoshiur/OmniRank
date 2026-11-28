"""The apply journal: `.omnirank/journal/<id>.json`, one per `apply --write`.

A journal is written BEFORE the first user file is replaced (status
`pending`), and rewritten as `applied`, `rolled-back` or `undone` afterwards.
A crash part-way through therefore always leaves a record that `omnirank undo`
can act on, file by file, by comparing each file's current hash with the
recorded before/after hashes.

Every journal write is itself atomic (temp file + `os.replace`), and the
journal directory must be a real directory inside the project root -- a
`.omnirank` symlink pointing elsewhere is refused, not followed.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path

JOURNAL_DIR = Path(".omnirank") / "journal"
VERSION = 1

# 20261129T153012123456Z: sortable, filename-safe, and the only shape accepted
# as a JOURNAL_ID, so `omnirank undo ../../x` can never name a path.
_ID = re.compile(r"^\d{8}T\d{12}Z$")
_last_id = ""


class JournalError(Exception):
    """The journal directory or a journal file is unusable."""


def is_valid_id(value: str) -> bool:
    return bool(_ID.match(value))


def new_id() -> str:
    """A UTC timestamp id, strictly increasing within this process."""
    global _last_id
    candidate = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    if candidate <= _last_id:
        stamp = datetime.strptime(_last_id, "%Y%m%dT%H%M%S%fZ").replace(tzinfo=UTC)
        candidate = datetime.fromtimestamp(stamp.timestamp() + 1e-6, UTC).strftime(
            "%Y%m%dT%H%M%S%fZ")
        if candidate <= _last_id:     # float rounding: step by a whole millisecond
            candidate = datetime.fromtimestamp(stamp.timestamp() + 1e-3, UTC).strftime(
                "%Y%m%dT%H%M%S%fZ")
    _last_id = candidate
    return candidate


def journal_dir(root: Path, *, create: bool) -> Path:
    """`<root>/.omnirank/journal`, refusing symlinks and anything outside root."""
    root = root.resolve()
    current = root
    for part in JOURNAL_DIR.parts:
        current = current / part
        if current.is_symlink():
            raise JournalError(f"{current} is a symlink; refusing to write a journal "
                               "through it")
        if current.exists():
            if not current.is_dir():
                raise JournalError(f"{current} exists and is not a directory")
        elif create:
            current.mkdir(mode=0o700)
        else:
            return current
    if not current.resolve().is_relative_to(root):
        raise JournalError(f"{current} resolves outside the project root")
    return current


def path_for(root: Path, journal_id: str) -> Path:
    if not is_valid_id(journal_id):
        raise JournalError(f"{journal_id!r} is not a journal id")
    return journal_dir(root, create=False) / f"{journal_id}.json"


def _atomic_dump(path: Path, data: dict) -> None:
    payload = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def create(root: Path, data: dict) -> tuple[str, Path]:
    """Write a NEW journal; never overwrites an existing one."""
    directory = journal_dir(root, create=True)
    for _ in range(100):
        journal_id = new_id()
        path = directory / f"{journal_id}.json"
        try:
            # Reserve the name exclusively, then fill it atomically.
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            continue
        data = {**data, "id": journal_id}
        _atomic_dump(path, data)
        return journal_id, path
    raise JournalError("could not allocate a unique journal id")


def save(path: Path, data: dict) -> None:
    _atomic_dump(path, data)


def load(root: Path, journal_id: str) -> dict:
    path = path_for(root, journal_id)
    if path.is_symlink() or not path.is_file():
        raise JournalError(f"no journal {journal_id} in {path.parent}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise JournalError(f"journal {journal_id} is unreadable: {exc}") from exc
    if not isinstance(data, dict) or data.get("version") != VERSION \
            or data.get("id") != journal_id or not isinstance(data.get("files"), list):
        raise JournalError(f"journal {journal_id} is not a version-{VERSION} "
                           "OmniRank journal")
    return data


def list_ids(root: Path) -> list[str]:
    directory = journal_dir(root, create=False)
    if not directory.is_dir():
        return []
    return sorted(p.stem for p in directory.glob("*.json")
                  if is_valid_id(p.stem) and p.is_file() and not p.is_symlink())
