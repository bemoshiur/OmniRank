"""Framework adapters: abstract page edits -> a framework's source file.

`plan()` takes a URL and a list of `Edit`s (set title / meta description /
canonical / Open Graph / robots / lang, inject a JSON-LD node such as one built
by `omnirank.schema`) and returns the edited text of the ONE file that owns
that URL, as a unified diff. It writes nothing; `omnirank.apply.engine`
writes (hash-checked, journaled, undoable) -- see `engine.plan_edits`.

The adapter is chosen from `framework.detect`, never guessed:

| framework detected | adapter | edits |
|---|---|---|
| static, jekyll, hugo | `html` | `<head>` of `.html`/`.htm` files |
| next-app-router | `nextjs` | `export const metadata` + JSON-LD in the page component |
| astro | `astro` | the page's `<head>` or its layout component's props |

Any other framework (Next.js pages router, Nuxt, SvelteKit, Eleventy,
WordPress, unknown) is skipped with that reason.

`route_finding()` lets `omnirank apply` express two mechanical canonical fixes
through an adapter for Next.js and Astro pages, where the generic HTML
generator declines.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from ..fixes.base import FixOutcome, outcome, read_text, unified_diff
from ..framework import Detection, detect
from ..locator import Location, blast_radius, locate
from ..report import Finding
from .astro import AstroAdapter
from .base import (
    Adapter,
    Context,
    Edit,
    Rendered,
    inject_jsonld,
    set_canonical,
    set_description,
    set_lang,
    set_og,
    set_robots,
    set_title,
)
from .html import HtmlAdapter
from .nextjs import NextAdapter

ADAPTERS: tuple[Adapter, ...] = (HtmlAdapter(), NextAdapter(), AstroAdapter())
BY_NAME: dict[str, Adapter] = {adapter.name: adapter for adapter in ADAPTERS}

__all__ = ["ADAPTERS", "BY_NAME", "Adapter", "Edit", "Planned", "explain", "for_detection",
           "inject_jsonld", "plan", "route_finding", "set_canonical", "set_description",
           "set_lang", "set_og", "set_robots", "set_title", "suffixes_for"]


def for_detection(detection: Detection) -> Adapter | str:
    """The adapter for a detected framework, or the reason there is none."""
    for adapter in ADAPTERS:
        if detection.framework in adapter.frameworks:
            return adapter
    return (f"skipped: no adapter for framework {detection.framework!r} "
            f"(adapters exist for plain HTML, Next.js App Router and Astro); "
            "nothing is guessed")


def suffixes_for(name: str | None) -> tuple[str, ...] | None:
    adapter = BY_NAME.get(name or "")
    return adapter.suffixes if adapter is not None else None


@dataclass
class Planned:
    """One URL's adapter plan: the file, its text before and after, per-edit results."""

    url: str
    detection: Detection
    location: Location
    adapter: str | None
    before: str | None = None
    after: str | None = None
    reason: str | None = None            # set when no edit could be considered
    rendered: Rendered | None = None
    refused: list[tuple[Edit, str]] = field(default_factory=list)

    @property
    def diff(self) -> str:
        if self.location.path is None or self.before is None or self.after is None:
            return ""
        return unified_diff(self.location.path, self.before, self.after)


def plan(root: str | Path, url: str, edits: Sequence[Edit], *,
         detection: Detection | None = None) -> Planned:
    """Plan `edits` for the file that serves `url`. Reads only."""
    root = Path(root)
    detection = detection or detect(root)
    chosen = for_detection(detection)
    location = locate(url, detection=detection, root=root)
    if isinstance(chosen, str):
        return Planned(url, detection, location, None, reason=chosen,
                       refused=[(e, chosen) for e in edits])

    def whole(reason: str) -> Planned:
        return Planned(url, detection, location, chosen.name, reason=reason,
                       refused=[(e, reason) for e in edits])

    if location.path is None:
        return whole(f"skipped: no source file could be located for {url} "
                     f"({detection.framework}); nothing is guessed")
    if not chosen.owns(location.path):
        return whole(f"skipped: {location.path} is not a file the {chosen.name} adapter "
                     f"edits ({', '.join(chosen.suffixes)})")
    routes = blast_radius(location, detection=detection, root=root)
    if routes != 1:
        seen = "an unknown number of" if routes is None else str(routes)
        return whole(f"refused: {location.path} serves {seen} routes; a page-level "
                     "value written there would apply to every one of them")
    text = read_text(root / location.path)
    if text is None:
        return whole(f"refused: {location.path} could not be read as UTF-8 text")
    rendered = chosen.render(Context(root, location.path), text, edits)
    return Planned(url, detection, location, chosen.name, before=text,
                   after=rendered.text, rendered=rendered,
                   refused=list(rendered.refused))


def explain(location: Location, root: Path, detection: Detection) -> str | None:
    """The adapter's own file-wide refusal (e.g. Next.js `generateMetadata`),
    used to say WHY a located file is not editable. Reads only."""
    chosen = for_detection(detection)
    if isinstance(chosen, str) or location.path is None or not chosen.owns(location.path):
        return None
    text = read_text(root / location.path)
    return None if text is None else chosen.describe(Context(root, location.path), text)


# --- mechanical findings through adapters (apply only) -------------------------------------

ROUTED = ("seo.canonical.missing", "seo.canonical.chained")
_ROUTED_FRAMEWORKS = ("next-app-router", "astro")


def route_finding(finding: Finding, location: Location, root: Path,
                  findings: Sequence[Finding], detection: Detection) -> FixOutcome | None:
    """An adapter-made outcome for `finding`, or None to use the generator.

    Only for Next.js and Astro pages, and only `seo.canonical.missing` (add a
    canonical where none is declared) and `seo.canonical.chained` (repoint an
    existing canonical at a proven-terminal target). Called after the
    applicability gate in `fixes.generate`, so the tier, locator-confidence
    and blast-radius ceilings have already passed.
    """
    if finding.id not in ROUTED or detection.framework not in _ROUTED_FRAMEWORKS:
        return None
    chosen = for_detection(detection)
    if isinstance(chosen, str) or location.path is None or not chosen.owns(location.path):
        return None
    from ..fixes.canonical import onward_target

    if finding.id == "seo.canonical.chained":
        onward = onward_target(finding.observed)
        if onward is None:
            return outcome(finding, location, reason=(
                "the onward target could not be recovered from the finding text; "
                "refusing to guess which URL this canonical should point at"))
        if any(other.id == "seo.canonical.chained" and other.url == onward
               for other in findings):
            return outcome(finding, location, reason=(
                f"{onward} is not terminal -- it canonicalises onward too, so "
                "repointing here would land mid-chain again"))
        target, mode = onward, "replace"
    else:
        target, mode = finding.url, "insert"
    try:
        edit = replace(set_canonical(target), mode=mode)
    except ValueError as exc:
        return outcome(finding, location, reason=f"refused: the canonical URL is not "
                       f"usable ({exc})")
    text = read_text(root / location.path)
    if text is None:
        return outcome(finding, location,
                       reason=f"{location.path} could not be read as UTF-8 text")
    rendered = chosen.render(Context(root, location.path), text, [edit])
    made = _adapter_outcome(finding, location, chosen, text, rendered)
    return made


def _adapter_outcome(finding: Finding, location: Location, adapter: Adapter,
                     text: str, rendered: Rendered) -> FixOutcome:
    if rendered.refused:
        return outcome(finding, location, reason=f"{adapter.name} adapter: "
                       f"{rendered.refused[0][1]}")
    if rendered.unchanged:
        return outcome(finding, location, reason="already in the desired state")
    diff = unified_diff(location.path or "", text, rendered.text)
    made = outcome(finding, location, diff=diff)
    return FixOutcome(finding_id=made.finding_id, url=made.url, fix_tier=made.fix_tier,
                      applicability=made.applicability, path=made.path, diff=made.diff,
                      reason=None, adapter=adapter.name)
