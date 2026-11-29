"""APPLY and UNDO for a WordPress plan. The only code in OmniRank that writes to a CMS.

* Dry run unless ``--send``. Every write goes through ``connect.confirm.confirm_and_run``:
  the exact POST (URL and body) is printed in every mode including ``--yes``; ``[y/N]``
  unless ``--yes``; a non-terminal stdin without ``--yes`` is refused; ``approved`` is logged
  to ``.omnirank/connect-log.jsonl`` BEFORE the request leaves.
* The plan file is untrusted: its site must equal ``--site``, and each change's transport and
  key must be the detected plugin's own key for that field (from ``wordpress.PLUGINS``), so a
  edited plan cannot name any other meta key or field. The request body is built here and
  only ever contains ``meta`` or ``aioseo_meta_data`` with that single key: never post content,
  title, status, author, password, dates, users or settings; no publish/unpublish/delete.
* Precondition: right before each write the item is re-read (``context=edit``); the key must
  still be exposed for REST writes and the current value's SHA-256 must equal the plan's.
  WordPress has no conditional update (no If-Match), so a change between that read and the
  write cannot be excluded; the window is one request.
* No retries on POST. After each write the item is read back: a 2xx that did not change the
  value (core silently ignores unregistered meta) is reported as "not applied".
* Journal: ``.omnirank/journal/cms-wordpress/<id>.json`` (a sub-directory, so ``omnirank
  undo`` for file edits never reads it) records before/after values, written before the first
  request and updated after each one. ``undo`` restores the before-values only when every
  value is still exactly what OmniRank wrote.
"""
from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from ..apply import journal as jmod
from ..connect.confirm import ActionLog, ConfirmError, WriteAction, confirm_and_run
from ..connect.secrets import redact
from .wordpress import (
    FIELDS,
    PLUGINS,
    POST_TYPES,
    STAGING_NOTE,
    WpClient,
    WpError,
    _is_id,
    current_value,
    parse_site,
    safe,
    value_hash,
    writable,
)
from .wordpress_plan import PLAN_KIND, PLAN_VERSION, format_change, validate_value

JOURNAL_SUB = "cms-wordpress"
JOURNAL_KIND = "omnirank-cms-wordpress-journal"
JOURNAL_VERSION = 1
DEFAULT_MAX = 50
UNDOABLE = ("applied", "unknown")
_SHA = frozenset("0123456789abcdef")


# --- plan validation --------------------------------------------------------------------------

def _validate_change(c: object, plugin_name: str, site) -> dict:
    if not isinstance(c, dict):
        raise WpError("a plan change is not an object")
    plugin = PLUGINS[plugin_name]
    ptype, pid, field = c.get("type"), c.get("id"), c.get("field")
    if ptype not in POST_TYPES or not _is_id(pid):
        raise WpError(f"a plan change names {safe(str(ptype)[:40])}/{safe(str(pid)[:40])}; "
                      "only posts/<id> and pages/<id> are written")
    if field not in FIELDS or plugin.keys.get(field) is None:
        raise WpError(f"a plan change names the field {safe(str(field)[:40])!r}, which is not "
                      f"written for {plugin.label}")
    if c.get("transport") != plugin.transport or c.get("key") != plugin.keys[field]:
        raise WpError(f"a plan change names {safe(str(c.get('transport'))[:40])}/"
                      f"{safe(str(c.get('key'))[:80])}; for {plugin.label} {field} only "
                      f"{plugin.transport}/{plugin.keys[field]} is written. Was the plan "
                      "edited?")
    for name in ("before", "after"):
        why = validate_value(field, c.get(name), site) if name == "after" else (
            None if isinstance(c.get(name), str) else "not a string")
        if why:
            raise WpError(f"plan change {ptype}/{pid} {field}: {name} value refused: {why}")
    sha = c.get("beforeSha256")
    if not (isinstance(sha, str) and len(sha) == 64 and set(sha) <= _SHA
            and sha == value_hash(c["before"])):
        raise WpError(f"plan change {ptype}/{pid} {field}: beforeSha256 does not match its "
                      "before value")
    link = c.get("link")
    return {"type": ptype, "id": pid, "field": field, "transport": plugin.transport,
            "key": plugin.keys[field], "before": c["before"], "beforeSha256": sha,
            "after": c["after"], "source": str(c.get("source", ""))[:200],
            "link": link if isinstance(link, str) else ""}


def validate_plan(plan: object, site) -> tuple[str, list[dict]]:
    if not isinstance(plan, dict) or plan.get("kind") != PLAN_KIND \
            or plan.get("version") != PLAN_VERSION:
        raise WpError(f"not a version-{PLAN_VERSION} OmniRank WordPress plan")
    if plan.get("site") != site.base:
        raise WpError(f"the plan is for {safe(str(plan.get('site'))[:120])}, not --site "
                      f"{site.base}; refusing")
    plugin = plan.get("plugin")
    changes = plan.get("changes")
    if not isinstance(changes, list) or len(changes) > 10_000:
        raise WpError("the plan has no usable `changes` list")
    if changes and plugin not in PLUGINS:
        raise WpError(f"the plan names an unknown SEO plugin {safe(str(plugin)[:40])!r}")
    return plugin, [_validate_change(c, plugin, site) for c in changes]


def body_for(change: dict, value: str) -> dict:
    """The complete request body: one key under the plugin's transport. Nothing else."""
    transport, key = change.get("transport"), change.get("key")
    if transport not in ("meta", "aioseo_meta_data") or not isinstance(key, str) \
            or not isinstance(value, str):
        raise WpError(f"refusing to build a write for {safe(str(transport)[:40])!r}")
    return {transport: {key: value}}


# --- journal ----------------------------------------------------------------------------------

def journal_dir(root: Path, *, create: bool) -> Path:
    parent = jmod.journal_dir(root, create=create)
    d = parent / JOURNAL_SUB
    if d.is_symlink():
        raise jmod.JournalError(f"{d} is a symlink; refusing to write a journal through it")
    if d.exists() and not d.is_dir():
        raise jmod.JournalError(f"{d} exists and is not a directory")
    if not d.exists() and create:
        d.mkdir(mode=0o700)
    return d


def _new_journal(root: Path, data: dict) -> tuple[str, Path]:
    d = journal_dir(root, create=True)
    for _ in range(100):
        jid = jmod.new_id()
        path = d / f"{jid}.json"
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY
                             | getattr(os, "O_NOFOLLOW", 0), 0o600))
        except FileExistsError:
            continue
        data["id"] = jid
        jmod.save(path, data)
        return jid, path
    raise jmod.JournalError("could not allocate a unique journal id")


def _load_journal(root: Path, jid: str) -> tuple[dict, Path]:
    if not jmod.is_valid_id(jid):
        raise WpError(f"{safe(jid[:60])!r} is not a journal id (expected something like "
                      "20261129T153012123456Z)")
    path = journal_dir(root, create=False) / f"{jid}.json"
    if path.is_symlink() or not path.is_file():
        raise WpError(f"no WordPress journal {jid} in {path.parent}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise WpError(f"journal {jid} is unreadable: {exc}") from None
    if not isinstance(data, dict) or data.get("kind") != JOURNAL_KIND \
            or data.get("version") != JOURNAL_VERSION or data.get("id") != jid \
            or not isinstance(data.get("changes"), list):
        raise WpError(f"journal {jid} is not a version-{JOURNAL_VERSION} OmniRank WordPress "
                      "journal")
    return data, path


# --- apply ------------------------------------------------------------------------------------

def _print(stream: TextIO, text: str) -> None:
    print(text, file=stream)


def apply_plan(client: WpClient, plan: dict, *, root: str | Path, send: bool, yes: bool,
               out: TextIO | None = None, err: TextIO | None = None,
               stdin: TextIO | None = None, isatty: Callable[[], bool] | None = None,
               max_changes: int = DEFAULT_MAX) -> int:
    out, err, stdin = out or sys.stdout, err or sys.stderr, stdin or sys.stdin
    root = Path(root)
    try:
        plugin_name, changes = validate_plan(plan, client.site)
    except WpError as exc:
        _print(err, f"omnirank: {exc}")
        return 2
    if not changes:
        _print(out, "The plan has no changes; nothing to apply.")
        return 0
    if len(changes) > max_changes:
        _print(err, f"omnirank: the plan has {len(changes)} changes, more than --max "
                    f"{max_changes}; split the plan or raise --max. Nothing was sent.")
        return 2
    plugin = PLUGINS[plugin_name]
    _print(out, STAGING_NOTE)
    log = ActionLog(root)
    record = None
    jpath: Path | None = None
    worst = 0
    try:
        if send:
            record = {"kind": JOURNAL_KIND, "version": JOURNAL_VERSION, "site": client.site.base,
                      "plugin": plugin_name, "status": "pending",
                      "changes": [{**c, "status": "planned"} for c in changes]}
            _, jpath = _new_journal(root, record)
        for i, change in enumerate(changes):
            entry = record["changes"][i] if record else None

            def mark(status: str, entry=entry) -> None:
                if entry is not None:
                    entry["status"] = status
                    jmod.save(jpath, record)

            live = client.get_item(change["type"], change["id"])
            label = f"{change['type']}/{change['id']} {change['field']}"
            if change["field"] not in writable(live, plugin):
                mark("refused")
                _print(err, f"omnirank: {label}: {change['key']} is not writable via REST on "
                            "this site any more; skipped")
                worst = max(worst, 1)
                continue
            now = current_value(live, plugin, change["field"])
            if now is None or value_hash(now) != change["beforeSha256"]:
                mark("refused")
                _print(err, f"omnirank: {label}: the value changed since the plan was made "
                            "(someone edited it); refusing to overwrite. Re-run `plan`.")
                worst = max(worst, 1)
                continue
            body = body_for(change, change["after"])
            action = WriteAction(
                connector="wordpress", action="seo-field.update", method="POST",
                url=client.item_url(change["type"], change["id"]),
                summary=(f"Set the {plugin.label} {change['field']} of {change['type']}/"
                         f"{change['id']} ({change['link']})"), body=body)
            for line in format_change(change):
                _print(out, line)

            def execute(change=change, mark=mark) -> dict:
                mark("sending")
                try:
                    client.update(change["type"], change["id"],
                                  body_for(change, change["after"]))
                except WpError as exc:
                    mark("unknown" if exc.status is None else "failed")
                    raise
                after = client.get_item(change["type"], change["id"])
                if current_value(after, plugin, change["field"]) != change["after"]:
                    mark("not-applied")
                    raise WpError("WordPress answered 2xx but the value did not change (the "
                                  "site may ignore this key for REST writes); nothing to undo "
                                  "for this change")
                mark("applied")
                return {"verified": True, "item": f"{change['type']}/{change['id']}",
                        "field": change["field"]}

            code = confirm_and_run(action, send=send, yes=yes, log=log, execute=execute,
                                   out=out, err=err, stdin=stdin, isatty=isatty)
            if code == 1 and entry is not None and entry["status"] == "planned":
                mark("declined")
            worst = max(worst, code)
            if code == 2:
                break
    except (WpError, ConfirmError, jmod.JournalError, OSError) as exc:
        _print(err, f"omnirank: {redact(exc)}")
        worst = 2
    finally:
        if record is not None and jpath is not None:
            sent = any(c["status"] in UNDOABLE for c in record["changes"])
            record["status"] = "applied" if sent else "nothing-applied"
            try:
                jmod.save(jpath, record)
            except OSError as exc:
                _print(err, f"omnirank: could not finalise the journal {jpath}: {exc}")
                worst = 2
            if sent:
                _print(out, f"Journal: {jpath} (undo: omnirank cms wordpress undo "
                            f"{record['id']} --site {client.site.base} --send)")
    return worst


# --- undo -------------------------------------------------------------------------------------

def _latest_undoable(root: Path) -> str | None:
    d = journal_dir(root, create=False)
    if not d.is_dir():
        return None
    ids = sorted(p.stem for p in d.glob("*.json")
                 if jmod.is_valid_id(p.stem) and p.is_file() and not p.is_symlink())
    for jid in reversed(ids):
        try:
            data, _ = _load_journal(root, jid)
        except WpError:
            continue
        if data.get("status") == "applied":
            return jid
    return None


def undo(client: WpClient, *, root: str | Path, journal_id: str | None, last: bool,
         send: bool, yes: bool, out: TextIO | None = None, err: TextIO | None = None,
         stdin: TextIO | None = None, isatty: Callable[[], bool] | None = None) -> int:
    out, err, stdin = out or sys.stdout, err or sys.stderr, stdin or sys.stdin
    root = Path(root)
    try:
        if last:
            journal_id = _latest_undoable(root)
            if journal_id is None:
                raise WpError("nothing to undo: no applied WordPress journal under "
                              f"{root / jmod.JOURNAL_DIR / JOURNAL_SUB}")
        if not journal_id:
            raise WpError("give a journal id or --last")
        data, jpath = _load_journal(root, journal_id)
        if data.get("status") == "undone":
            raise WpError(f"journal {journal_id} was already undone")
        if data.get("status") != "applied":
            raise WpError(f"journal {journal_id} has status {data.get('status')!r}; nothing "
                          "it describes is applied")
        if data.get("site") != client.site.base:
            raise WpError(f"journal {journal_id} is for another site "
                          f"({safe(str(data.get('site'))[:120])}), not {client.site.base}")
        site = parse_site(client.site.base)
        plugin_name = data.get("plugin")
        if plugin_name not in PLUGINS:
            raise WpError(f"journal {journal_id} names an unknown plugin")
        plugin = PLUGINS[plugin_name]
        entries = [e for e in data["changes"] if isinstance(e, dict)
                   and e.get("status") in UNDOABLE]
        checked = [(e, _validate_change(e, plugin_name, site)) for e in entries]
        todo, conflicts = [], []
        for entry, c in reversed(checked):
            live = client.get_item(c["type"], c["id"])
            now = current_value(live, plugin, c["field"])
            if now == c["after"] and c["field"] in writable(live, plugin):
                todo.append((entry, c))
            elif now == c["before"]:
                continue                       # never applied, or already restored
            else:
                conflicts.append(f"{c['type']}/{c['id']} {c['field']}")
        if conflicts:
            _print(err, f"omnirank: refusing the undo: {', '.join(conflicts)} was edited since "
                        "OmniRank wrote it (the current value is neither what OmniRank wrote "
                        "nor the original). Nothing was restored.")
            return 1
    except (WpError, jmod.JournalError, OSError) as exc:
        _print(err, f"omnirank: {redact(exc)}")
        return 2

    log = ActionLog(root)
    worst = 0
    try:
        for entry, c in todo:
            action = WriteAction(
                connector="wordpress", action="seo-field.restore", method="POST",
                url=client.item_url(c["type"], c["id"]),
                summary=(f"Restore the {plugin.label} {c['field']} of {c['type']}/{c['id']} "
                         f"(undo journal {journal_id})"), body=body_for(c, c["before"]))
            _print(out, f"  {c['type']}/{c['id']} {c['field']}")
            _print(out, f"    - {safe(json.dumps(c['after'], ensure_ascii=False))}")
            _print(out, f"    + {safe(json.dumps(c['before'], ensure_ascii=False))}")

            def execute(entry=entry, c=c) -> dict:
                client.update(c["type"], c["id"], body_for(c, c["before"]))
                back = client.get_item(c["type"], c["id"])
                if current_value(back, plugin, c["field"]) != c["before"]:
                    raise WpError("WordPress answered 2xx but the value was not restored")
                entry["status"] = "undone"
                jmod.save(jpath, data)
                return {"restored": f"{c['type']}/{c['id']}", "field": c["field"]}

            code = confirm_and_run(action, send=send, yes=yes, log=log, execute=execute,
                                   out=out, err=err, stdin=stdin, isatty=isatty)
            worst = max(worst, code)
            if code == 2:
                break
        if send and all(e.get("status") not in UNDOABLE for e in data["changes"]
                        if isinstance(e, dict)):
            data["status"] = "undone"
            jmod.save(jpath, data)
            _print(out, f"Journal {journal_id} undone.")
    except (WpError, ConfirmError, jmod.JournalError, OSError) as exc:
        _print(err, f"omnirank: {redact(exc)}")
        worst = 2
    return worst
