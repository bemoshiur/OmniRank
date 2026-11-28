"""Implementation of ``omnirank aeo``. Reads a URL or a local HTML file; writes nothing.

Exit codes: 0 no findings; 1 findings reported; 2 usage error, unreadable input or a
page that could not be fetched.
"""
from __future__ import annotations

import json
import sys
from dataclasses import asdict
from pathlib import Path

from ..fetch import fetch, make_client
from ..framework import detect
from ..locator import locate
from .propose import AeoResult, analyse

HTML_SUFFIXES = {".html", ".htm"}


def _err(message: str) -> None:
    print(f"omnirank: {message}", file=sys.stderr)


def _why(got) -> str:
    """Why a fetch failed: the transport error when there was no response, else the status."""
    if got.status == 0:
        return got.text.strip() or "no response"
    return f"status {got.status}"


def _label(path: Path, root: Path | None) -> str:
    if root is not None:
        try:
            return path.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            pass
    return path.name if path.is_absolute() else path.as_posix()


def _resolve_source(args) -> tuple[str, str | None, str, list[str]] | None:
    """(html, source_path, display label, notes) or None after printing an error."""
    root = Path(args.root) if args.root else None
    if args.file:
        path = Path(args.file)
        if not path.is_file():
            _err(f"file not found: {path}")
            return None
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            _err(f"cannot read {path}: {exc}")
            return None
        label = _label(path, root)
        return text, label, label, []
    url = args.url
    if not url.startswith(("http://", "https://")):
        _err(f"expected an absolute http(s) URL or --file, got {url!r}")
        return None
    notes: list[str] = []
    if root is not None:
        found = locate(url, detection=detect(root), root=root)
        suffix = Path(found.path).suffix.lower() if found.path else ""
        if found.path and found.confidence in ("exact", "inferred") and suffix in HTML_SUFFIXES:
            try:
                text = (root / found.path).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                _err(f"cannot read located source {found.path}: {exc}")
                return None
            notes.append(f"source located with {found.confidence} confidence: {found.path}")
            return text, found.path, found.path, notes
        notes.append("source file not located as plain HTML under --root"
                     + (f" ({found.path} is not an .html file)" if found.path else "")
                     + "; findings refer to the fetched page and no diff is produced")
    with make_client() as client:
        got = fetch(client, url)
    if not got.ok:
        _err(f"could not fetch {url} ({_why(got)})")
        return None
    return got.text, None, url, notes


def _finding_json(f, label: str) -> dict:
    d = asdict(f)
    d.pop("edits", None)
    d.pop("note", None)
    d["has_diff"] = f.has_edit
    d["location"] = f"{label}:{f.line}" if f.line else label
    return d


def to_dict(result: AeoResult, label: str, notes: list[str]) -> dict:
    return {
        "target": label, "lang": result.lang, "intent": result.intent,
        "entity": result.entity, "questions": result.questions, "skipped": result.skipped,
        "findings": [_finding_json(f, label) for f in result.findings],
        "diff": result.diff, "notes": notes,
        "writes": False,
    }


def render(result: AeoResult, label: str, notes: list[str]) -> str:
    page = (f"  page: lang={result.lang or '-'}  intent={result.intent}  "
            f"entity={result.entity or '-'}  question headings={len(result.questions)}")
    lines = [f"omnirank aeo: {label}", page]
    lines += [f"  note: {n}" for n in notes]
    if result.skipped:
        lines.append(f"  skipped: {result.skipped} (no AEO findings are produced for this page)")
        return "\n".join(lines)
    if not result.findings:
        lines.append("  no findings")
    for f in result.findings:
        where = f"{label}:{f.line}" if f.line else label
        lines.append(f"  {f.evidence} {f.id}  {where}  (rule {f.rule}, {f.severity})")
        lines.append(f"      {f.message}")
        if f.before is not None:
            lines.append(f"      before: {f.before}")
        if f.after is not None:
            lines.append(f"      after:  {f.after}")
        if f.todo:
            lines.append(f"      todo:   {f.todo}")
        if not f.has_edit and not f.todo:
            lines.append("      (advice only: no diff)")
    if result.diff:
        lines += ["", "  proposed diff (preview only; nothing is written):", result.diff.rstrip("\n")]
    elif result.findings:
        lines.append("  no diff: no finding has a safe mechanical edit for this source")
    return "\n".join(lines)


def run_aeo(args) -> int:
    if bool(args.url) == bool(args.file):
        _err("give exactly one of a URL or --file PATH")
        return 2
    resolved = _resolve_source(args)
    if resolved is None:
        return 2
    text, source_path, label, notes = resolved
    try:
        result = analyse(text, source_path=source_path)
    except ValueError as exc:   # a malformed OMNIRANK_AS_OF
        _err(str(exc))
        return 2
    if args.json:
        print(json.dumps(to_dict(result, label, notes), indent=2, ensure_ascii=False))
    else:
        print(render(result, label, notes))
    return 1 if result.findings else 0
