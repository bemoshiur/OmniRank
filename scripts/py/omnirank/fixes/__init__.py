"""Fix generators for the MECHANICAL tier.

Every generator returns a unified diff and nothing in this package opens a
file for writing. Writing lives in `omnirank.apply` (`omnirank apply --write`),
which re-checks every diff against the file's hash before writing it; the split
is deliberate, so the generators can never be the thing that writes.

`generate()` is the ONLY entry point, and it is where applicability is
enforced. A generator is never called for an instance that is not `safe`, so
the safety calculation cannot be bypassed by adding a new generator that
forgets to check.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

from ..applicability import compute_applicability
from ..framework import Detection
from ..locator import Location
from ..report import Finding
from . import canonical, schema
from .base import FixOutcome, outcome, unified_diff

Generator = Callable[[Finding, Location, Path, int | None, Sequence[Finding]],
                     FixOutcome]

# Exactly the four MECHANICAL ids, and no others.
# tests/test_fixes_canonical.py asserts this equals registry.MECHANICAL_IDS.
GENERATORS: dict[str, Generator] = {
    "seo.canonical.missing": canonical.missing,
    "seo.canonical.relative": canonical.relative,
    "seo.canonical.chained": canonical.chained,
    "seo.schema.no-context": schema.no_context,
}

__all__ = ["GENERATORS", "FixOutcome", "Generator", "generate", "outcome",
           "unified_diff"]


def generate(finding: Finding, location: Location, *, root: str | Path,
             routes_served: int | None,
             findings: Sequence[Finding],
             allow_inferred: bool = False,
             detection: Detection | None = None) -> FixOutcome:
    """The diff for one finding, or the reason there isn't one. Writes nothing.

    `allow_inferred` (only `omnirank apply --allow-inferred` sets it) lifts
    exactly one ceiling: an `inferred` locator is treated like `exact` for the
    gate below. Tier, blast radius and protected surfaces still apply, and the
    outcome is labelled with its REAL applicability (`unsafe`), never `safe`.

    `detection` (only `omnirank apply` passes it) routes the canonical fixes
    for Next.js and Astro pages through `omnirank.adapters`, AFTER the gate
    below. Without it -- `prescribe`, `fix` -- the output is unchanged.
    """
    generator = GENERATORS.get(finding.id)
    if generator is None:
        return outcome(finding, location, verdict="display-only", reason=(
            f"{finding.id} has no mechanical fix generator "
            f"(tier: {finding.fix_tier})"))

    verdict = compute_applicability(
        finding.id, locator_confidence=location.confidence,
        routes_served=routes_served)
    lifted = allow_inferred and location.confidence == "inferred"
    gate = compute_applicability(
        finding.id, locator_confidence="exact",
        routes_served=routes_served) if lifted else verdict
    if gate != "safe":
        seen = "unknown" if routes_served is None else str(routes_served)
        why = ""
        if detection is not None:
            from ..adapters import explain
            detail = explain(location, Path(root), detection)
            why = f"; {detail}" if detail else ""
        return outcome(finding, location, verdict=verdict, reason=(
            f"applicability is {gate}, not safe (locator confidence: "
            f"{location.confidence}; routes served: {seen}){why}"))

    made = None
    if detection is not None:
        from ..adapters import route_finding
        made = route_finding(finding, location, Path(root), findings, detection)
    if made is None:
        made = generator(finding, location, Path(root), routes_served, findings)
    if not lifted:
        return made
    return FixOutcome(finding_id=made.finding_id, url=made.url,
                      fix_tier=made.fix_tier, applicability=verdict,
                      path=made.path, diff=made.diff, reason=made.reason,
                      adapter=made.adapter)
