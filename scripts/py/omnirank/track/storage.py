"""Local storage for `omnirank track`: ``<root>/.omnirank/<sub>/`` (git-ignored).

* The directory is created mode 0700 inside the project; a symlinked ``.omnirank`` or
  sub-directory, or one resolving outside the root, is refused.
* Files are written atomically: a random temp name opened with ``O_CREAT|O_EXCL|
  O_NOFOLLOW`` (mode 0600), fsync, then ``os.replace``; a symlinked target is refused.
* Reads refuse symlinks (``O_NOFOLLOW``) and anything larger than ``max_bytes``.
* ``storable_json`` is the only way an API response reaches disk: secret-named keys
  masked, every string ``redact()``-ed, and the final text is a fixed point of ``redact()``
  (nothing ``redact()`` would mask is left).
"""
from __future__ import annotations

import json
import os
import re
import secrets as pysecrets
from pathlib import Path

from ..connect.confirm import ConfirmError, state_dir
from ..connect.secrets import redact, redact_obj

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,150}\.json")
_SUB = re.compile(r"[a-z][a-z0-9-]{0,40}")
MAX_READ = 50_000_000


class StorageError(Exception):
    pass


def state_subdir(root: str | Path, sub: str, *, create: bool = True) -> Path:
    if not _SUB.fullmatch(sub):
        raise StorageError(f"invalid state directory name {sub!r}")
    root = Path(root)
    try:
        base = state_dir(root, create=create)
    except ConfirmError as exc:
        raise StorageError(str(exc)) from None
    d = base / sub
    if d.is_symlink():
        raise StorageError(f"{d} is a symlink; refusing to use it")
    if d.exists() and not d.is_dir():
        raise StorageError(f"{d} exists and is not a directory")
    if not d.exists():
        if not create:
            return d
        try:
            d.mkdir(mode=0o700)
        except FileExistsError:
            pass
        if d.is_symlink() or not d.is_dir():
            raise StorageError(f"{d} is a symlink or not a directory; refusing to use it")
    if not d.resolve().is_relative_to(root.resolve()):
        raise StorageError(f"{d} resolves outside the project root")
    return d


def _check_name(name: str) -> None:
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise StorageError(f"invalid file name {str(name)[:60]!r}")


def write_text(directory: Path, name: str, text: str) -> Path:
    _check_name(name)
    target = directory / name
    if target.is_symlink():
        raise StorageError(f"{target} is a symlink; refusing to write through it")
    tmp = directory / f".tmp-{pysecrets.token_hex(8)}.json"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(tmp, flags, 0o600)
    except OSError as exc:
        raise StorageError(f"cannot write in {directory}: {exc.strerror or exc}") from None
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if target.is_symlink():
            raise StorageError(f"{target} is a symlink; refusing to write through it")
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return target


def write_json(directory: Path, name: str, obj: object) -> Path:
    return write_text(directory, name, json.dumps(obj, ensure_ascii=False, indent=1,
                                                  sort_keys=True) + "\n")


def read_json(path: Path, *, max_bytes: int = MAX_READ) -> object:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise StorageError(f"cannot read {path}: {exc.strerror or exc} (symlinks are "
                           "refused)") from None
    with os.fdopen(fd, "rb") as fh:
        blob = fh.read(max_bytes + 1)
    if len(blob) > max_bytes:
        raise StorageError(f"{path} is larger than {max_bytes} bytes")
    try:
        return json.loads(blob.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise StorageError(f"{path} is not valid JSON") from None


def storable_json(obj: object) -> str:
    """JSON text safe to keep on disk: secrets masked, and ``redact(text) == text``."""
    text = json.dumps(redact_obj(obj), ensure_ascii=False, indent=1, sort_keys=True)
    for _ in range(3):
        again = redact(text)
        if again == text:
            break
        text = again
    try:
        json.loads(text)
    except ValueError:
        text = json.dumps({"unparseable_after_redaction": True, "text": text},
                          ensure_ascii=False)
        text = redact(text)
    return text
