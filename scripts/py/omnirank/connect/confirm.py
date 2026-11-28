"""Write confirmation and the local action log for every connector WRITE.

The contract (spec 10, plan Global Constraints):

1. The request is printed first, exactly: method, URL, body, OAuth scopes, a one-line
   summary. This happens in every mode, including ``--yes``.
2. Without ``--send`` it is a dry run: nothing is sent, exit 0.
3. With ``--send``: ``--yes`` skips the prompt; otherwise an interactive ``[y/N]`` prompt
   where only ``y``/``yes`` proceeds. On a non-terminal stdin without ``--yes`` the write
   is REFUSED (exit 2) -- never defaulted to yes.
4. Every decision except a dry run is appended to ``<root>/.omnirank/connect-log.jsonl``
   (redacted, no secrets): ``approved`` is written BEFORE the request leaves, so an
   unwritable log stops the write; then ``sent`` or ``failed``; ``declined``/``refused``
   when nothing was sent. If the write succeeded but the ``sent`` line cannot be appended,
   the command says "THE WRITE WAS SENT" on stderr and exits 1 (not 2: it did happen).
"""
from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

from .secrets import redact, redact_obj

LOG_DIR = ".omnirank"
LOG_NAME = "connect-log.jsonl"

EXIT_OK, EXIT_DECLINED, EXIT_REFUSED = 0, 1, 2
EXIT_SENT_UNLOGGED = 1             # the write happened; only the log line is missing


class ConfirmError(Exception):
    """The action log cannot be written safely, so the write must not happen."""


@dataclass(frozen=True)
class WriteAction:
    connector: str
    action: str
    method: str
    url: str
    summary: str
    body: object = None
    scopes: tuple[str, ...] = field(default_factory=tuple)

    def render(self) -> str:
        lines = ["About to send this WRITE request:",
                 f"  {self.summary}",
                 f"  {self.method} {self.url}"]
        if self.body is None:
            lines.append("  (no request body)")
        else:
            body = json.dumps(redact_obj(self.body), indent=2, ensure_ascii=False)
            lines.append("  body:")
            lines.extend("    " + line for line in body.splitlines())
        if self.scopes:
            lines.append(f"  OAuth scope needed: {', '.join(self.scopes)}")
        return redact("\n".join(lines))


def state_dir(root: str | Path, *, create: bool = True) -> Path:
    """`<root>/.omnirank`, refusing a symlink or anything resolving outside the root."""
    root = Path(root)
    d = root / LOG_DIR
    if d.is_symlink():
        raise ConfirmError(f"{d} is a symlink; refusing to write through it")
    if d.exists() and not d.is_dir():
        raise ConfirmError(f"{d} exists and is not a directory")
    if not d.exists():
        if not create:
            return d
        try:
            d.mkdir(mode=0o700)
        except FileExistsError:            # a concurrent run created it first
            pass
        if d.is_symlink() or not d.is_dir():
            raise ConfirmError(f"{d} is a symlink or not a directory; refusing to write "
                               "through it")
    if not d.resolve().is_relative_to(root.resolve()):
        raise ConfirmError(f"{d} resolves outside the project root")
    return d


class ActionLog:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.path = self.root / LOG_DIR / LOG_NAME

    def _dir(self) -> Path:
        return state_dir(self.root)

    def append(self, entry: dict) -> None:
        d = self._dir()
        path = d / LOG_NAME
        if path.is_symlink():
            raise ConfirmError(f"{path} is a symlink; refusing to write the action log through it")
        line = json.dumps(redact_obj(entry), ensure_ascii=False, sort_keys=True) + "\n"
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(path, flags, 0o600)
        except OSError as exc:
            raise ConfirmError(f"cannot write the action log {path}: "
                               f"{exc.strerror or exc}") from None
        try:
            os.write(fd, redact(line).encode("utf-8"))
        finally:
            os.close(fd)


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def confirm_and_run(action: WriteAction, *, send: bool, yes: bool, log: ActionLog,
                    execute: Callable[[], dict], out: TextIO | None = None,
                    err: TextIO | None = None, stdin: TextIO | None = None,
                    isatty: Callable[[], bool] | None = None,
                    now: Callable[[], str] = _utc_now) -> int:
    out = out or sys.stdout
    err = err or sys.stderr
    stdin = stdin or sys.stdin
    isatty = isatty or (lambda: stdin.isatty())

    def entry(outcome: str, **extra) -> dict:
        return {"ts": now(), "connector": action.connector, "action": action.action,
                "method": action.method, "url": action.url, "summary": action.summary,
                "body": action.body, "outcome": outcome, **extra}

    print(action.render(), file=out)
    if not send:
        print("Dry run: nothing was sent. Re-run with --send to send it "
              "(you will be asked to confirm; --yes skips the question).", file=out)
        return EXIT_OK
    if not yes:
        if not isatty():
            log.append(entry("refused", reason="stdin is not a terminal and --yes was not given"))
            print("omnirank: refusing to send: stdin is not a terminal, so there is no one to "
                  "confirm. Re-run interactively, or pass --yes to confirm in advance.",
                  file=err)
            return EXIT_REFUSED
        print("Send this? [y/N] ", end="", file=out, flush=True)
        answer = stdin.readline().strip().lower()
        if answer not in ("y", "yes"):
            log.append(entry("declined"))
            print("Not sent.", file=out)
            return EXIT_DECLINED
    log.append(entry("approved"))
    try:
        result = execute()
    except Exception as exc:          # noqa: BLE001 - every failure is reported, redacted
        status = getattr(exc, "status", None)
        log.append(entry("failed", status=status, error=redact(exc)[:500]))
        print(f"omnirank: the request failed: {redact(exc)}", file=err)
        return EXIT_REFUSED
    try:
        log.append(entry("sent", status="ok"))
    except ConfirmError as exc:
        print("Sent.", file=out)
        print(f"omnirank: THE WRITE WAS SENT, but appending 'sent' to the action log failed "
              f"({redact(exc)}). The log ends at 'approved' for this request; it did go out. "
              "Fix the log location before the next write.", file=err)
        return EXIT_SENT_UNLOGGED
    print("Sent.", file=out)
    if result:
        print(json.dumps(redact_obj(result), indent=2, ensure_ascii=False), file=out)
    return EXIT_OK
