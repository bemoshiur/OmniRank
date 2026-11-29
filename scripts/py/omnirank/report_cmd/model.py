"""Load and validate sweep reports (``Report.to_dict()`` JSON) from a file or a directory.

A report may come from a file somebody else produced, so every field is checked, every
string is cleaned of terminal control characters and length-capped, and the size and the
number of findings are bounded. Nothing here fetches anything.
"""
from __future__ import annotations

import json
import unicodedata
from pathlib import Path

MAX_REPORT_BYTES = 20_000_000
MAX_FINDINGS = 50_000
MAX_TEXT = 2000
SEVERITIES = ("error", "warning", "info")
_BIDI = frozenset(chr(c) for c in (*range(0x202A, 0x202F), *range(0x2066, 0x206A)))
_FINDING_STR = ("id", "severity", "layer", "url", "gate", "observed", "expected", "fix")


class ReportError(Exception):
    """The input is not a usable sweep report."""


def clean(value: object, limit: int = MAX_TEXT) -> str:
    """Printable text: control characters (ANSI escapes, NUL, bell) and bidi overrides
    removed, newlines and tabs turned into spaces, truncated to ``limit`` characters.
    Letters of any script, including Bengali and joiners, are kept."""
    text = value if isinstance(value, str) else str(value)
    kept = "".join(" " if c in "\n\r\t" else c for c in text
                   if c not in _BIDI and (c in "\n\r\t" or unicodedata.category(c) != "Cc"))
    if len(kept) > limit:
        kept = kept[: max(0, limit - 1)] + "…"
    return kept


def _is_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def validate(raw: object) -> dict:
    if not isinstance(raw, dict):
        raise ReportError("not a sweep report: the top level is not a JSON object")
    site, score, findings = raw.get("site"), raw.get("score"), raw.get("findings")
    if not isinstance(site, str) or not isinstance(score, dict) or not isinstance(findings, list):
        raise ReportError("not a sweep report: needs string 'site', object 'score' and "
                          "list 'findings'")
    if len(findings) > MAX_FINDINGS:
        raise ReportError(f"report has more than {MAX_FINDINGS} findings; refusing it")
    clean_score: dict[str, int] = {}
    for layer, value in score.items():
        if not isinstance(layer, str) or not _is_int(value) or not 0 <= value <= 100:
            raise ReportError(f"score {layer!r} is not an integer from 0 to 100")
        clean_score[clean(layer, 40)] = value
    out_findings = []
    for f in findings:
        if not isinstance(f, dict) or any(not isinstance(f.get(k), str) for k in _FINDING_STR):
            raise ReportError("a finding is missing one of: " + ", ".join(_FINDING_STR))
        if f["severity"] not in SEVERITIES:
            raise ReportError(f"unknown finding severity {clean(f['severity'], 30)!r}")
        item = {k: clean(f[k]) for k in _FINDING_STR}
        item["fixTier"] = clean(f.get("fixTier", ""), 40) if isinstance(
            f.get("fixTier"), str) else ""
        out_findings.append(item)
    ne = raw.get("notEvaluated", [])
    if not isinstance(ne, list):
        raise ReportError("'notEvaluated' is not a list")
    out_ne = []
    for e in ne:
        if not isinstance(e, dict) or not isinstance(e.get("gate"), str) \
                or not isinstance(e.get("reason"), str):
            raise ReportError("a notEvaluated entry needs string 'gate' and 'reason'")
        out_ne.append({"gate": clean(e["gate"], 80), "reason": clean(e["reason"], 80),
                       "target": clean(e.get("url") or e.get("site") or "", 500)})
    stats = raw.get("stats") if isinstance(raw.get("stats"), dict) else {}
    checked = stats.get("urlsChecked")
    return {
        "site": clean(site, 500),
        "kind": clean(raw.get("kind", "audit") if isinstance(raw.get("kind"), str) else "audit",
                      40),
        "generatedAt": clean(raw.get("generatedAt", ""), 40)
        if isinstance(raw.get("generatedAt"), str) else "",
        "score": clean_score,
        "urlsChecked": checked if _is_int(checked) and checked >= 0 else None,
        "findings": out_findings,
        "notEvaluated": out_ne,
    }


def load_report(path: str | Path) -> dict:
    p = Path(path)
    try:
        size = p.stat().st_size
    except OSError as exc:
        raise ReportError(f"cannot read {clean(p, 300)}: {exc.strerror or exc}") from None
    if not p.is_file():
        raise ReportError(f"{clean(p, 300)} is not a file")
    if size > MAX_REPORT_BYTES:
        raise ReportError(f"{clean(p, 300)} is larger than {MAX_REPORT_BYTES} bytes")
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        raise ReportError(f"{clean(p, 300)} is not valid JSON: {clean(exc, 200)}") from None
    return validate(raw)


def candidates(directory: Path) -> list[Path]:
    """Report files in a directory, oldest first by name. Prefers
    ``<dir>/.omnirank/reports``; symlinks that resolve outside the directory are ignored."""
    base = directory / ".omnirank" / "reports"
    search = base if base.is_dir() else directory
    root = directory.resolve()
    found = []
    for f in sorted(search.glob("*.json")):
        try:
            if f.is_file() and f.resolve().is_relative_to(root):
                found.append(f)
        except OSError:
            continue
    return found


def load_pair(source: str | Path, previous: str | Path | None) -> tuple[dict, dict | None]:
    """The current report and (if any) the previous one.

    ``source`` is a report file or a directory; in a directory the newest valid report is
    current and the next newest valid one is previous unless ``previous`` is given.
    """
    src = Path(source)
    if src.is_dir():
        valid = []
        for f in reversed(candidates(src)):
            try:
                valid.append(load_report(f))
            except ReportError:
                continue
            if len(valid) == 2:
                break
        if not valid:
            raise ReportError(f"no report JSON found in {clean(src, 300)} (looked in "
                              ".omnirank/reports and the directory itself)")
        cur = valid[0]
        prev = load_report(previous) if previous else (valid[1] if len(valid) > 1 else None)
        return cur, prev
    return load_report(src), (load_report(previous) if previous else None)


def to_raw(report: dict) -> dict:
    """The validated form back in the on-disk shape ``validate`` accepts (round trip)."""
    return {
        "site": report["site"], "kind": report["kind"], "generatedAt": report["generatedAt"],
        "score": report["score"],
        "stats": {"urlsChecked": report["urlsChecked"]} if report["urlsChecked"] is not None
        else {},
        "findings": report["findings"],
        "notEvaluated": [{"gate": e["gate"], "reason": e["reason"], "url": e["target"]}
                         for e in report["notEvaluated"]],
    }
