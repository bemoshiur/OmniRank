"""Run the rules, resolve overlapping edits, and render one unified diff."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date

from ..bands import Band
from ..clock import today
from ..fixes.base import newline_style, unified_diff
from .extract import parse_page, visible_text
from .rules import RULES, Ctx, Edit, Finding, band_for


@dataclass
class AeoResult:
    findings: list[Finding] = field(default_factory=list)
    diff: str = ""
    edited_text: str = ""
    intent: str = "unknown"
    entity: str | None = None
    lang: str | None = None
    questions: list[str] = field(default_factory=list)
    skipped: str | None = None
    source_path: str | None = None


def _overlaps(a: Edit, b: Edit) -> bool:
    if a.start == a.end and b.start == b.end:
        return False
    if a.start == a.end:
        return b.start < a.start < b.end
    if b.start == b.end:
        return a.start < b.start < a.end
    return a.start < b.end and b.start < a.end


def _resolve(findings: list[Finding]) -> tuple[list[Finding], list[Edit]]:
    """First finding wins; a later finding whose edit collides is kept as advice with no
    diff, so nothing is applied twice and nothing is half-applied."""
    accepted: list[Edit] = []
    out: list[Finding] = []
    for finding in findings:
        if finding.edits and any(_overlaps(e, a) for e in finding.edits for a in accepted):
            finding = replace(finding, edits=(), message=(
                finding.message + " Not part of the diff: it overlaps another proposal. "
                "Apply the diff, then run again."))
        accepted.extend(finding.edits)
        out.append(finding)
    return out, accepted


def apply_edits(text: str, edits: list[Edit]) -> str:
    out, cursor = [], 0
    for edit in sorted(edits, key=lambda e: (e.start, e.end)):
        out.append(text[cursor:edit.start])
        out.append(edit.text)
        cursor = edit.end
    out.append(text[cursor:])
    return "".join(out)


def analyse(text: str, *, source_path: str | None = None, as_of: date | None = None,
            band: Band | None = None) -> AeoResult:
    """Evaluate the twelve rules on one HTML document. Pure: reads nothing, writes nothing.

    `source_path` is the file `text` was read from; only then is a unified diff built.
    """
    page = parse_page(text)
    result = AeoResult(intent=page.intent, entity=page.entity, lang=page.lang,
                       questions=page.questions, source_path=source_path, edited_text=text)
    if page.noindex:
        result.skipped = "noindex"
        return result
    if page.h1 is None or not any(visible_text(b) for s in page.sections for b in s.blocks):
        result.skipped = "no-content"
        return result
    ctx = Ctx(page=page, src=page.source, band=band or band_for(page.lang),
              as_of=as_of or today(), nl=newline_style(text))
    found = [f for rule in RULES for f in rule(ctx)]
    result.findings, edits = _resolve(found)
    result.edited_text = apply_edits(text, edits)
    if source_path:
        result.diff = unified_diff(source_path, text, result.edited_text)
    return result
