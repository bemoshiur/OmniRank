"""The no-fabrication gate (spec section 6).

A property reaches the output only through :meth:`Gate.emit` (a value read from a
recorded source) or :meth:`Gate.derive` (structure computed from facts that
already have a source, such as ``@id`` links). Anything else becomes a ``Gap``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .vocab import is_duration, is_http_url, is_iso_date, is_number, is_time

SOURCE_PREFIXES = ("html:", "config:", "frontmatter:", "input:", "derived:")
NO_VALUE = "no value found on the page, in the config or in frontmatter"


@dataclass(frozen=True)
class Fact:
    """A value plus where it was read from (``html:...``, ``config:...``, ``frontmatter:...``)."""

    value: Any
    where: str
    # Identity of the page element behind the value; defaults to ``where``. Two properties
    # sharing a claim cannot both be filled (one element, one property).
    claim: str | None = None


@dataclass(frozen=True)
class Gap:
    """A property that was left out, and why. ``required`` gaps make the CLI exit 1."""

    property: str
    reason: str
    required: bool = False

    def to_dict(self) -> dict:
        return {"property": self.property, "reason": self.reason, "required": self.required}


def _blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, dict)):
        return len(value) == 0
    return False


@dataclass
class Gate:
    omitted: list[Gap] = field(default_factory=list)
    sources: dict[str, str] = field(default_factory=dict)
    # When set, one page element (an ``html:`` source) may fill only one property.
    exclusive_html: bool = False
    _claims: dict[str, str] = field(default_factory=dict)

    def gap(self, label: str, reason: str, required: bool = False) -> None:
        self.omitted.append(Gap(label, reason, required))

    def emit(self, node: dict, scope: str, prop: str, fact: Fact | None, *,
             path: str | None = None, required: bool = False, kind: str = "text") -> bool:
        """Write ``node[prop]`` from ``fact`` iff it has a real, well-formed source."""
        label = f"{scope}.{path or prop}"
        if fact is None:
            self.gap(label, NO_VALUE, required)
            return False
        if not isinstance(fact.where, str) or not fact.where.startswith(SOURCE_PREFIXES) \
                or not fact.where.split(":", 1)[1].strip():
            self.gap(label, "value has no recorded source; refusing to emit it", required)
            return False
        if _blank(fact.value):
            self.gap(label, f"value from {fact.where} is empty", required)
            return False
        if self.exclusive_html and fact.where.startswith("html:"):
            owner = next((o for k in (fact.claim or fact.where).split("|")
                          if (o := self._claims.get(k, label)) != label), label)
            if owner != label:
                self.gap(label, f"{fact.where} already supplies {owner}; one page element "
                                "never fills two properties", required)
                return False
        value = fact.value
        if kind == "texts":
            items = value if isinstance(value, list) else [value]
            if not items or not all(isinstance(v, str) and v.strip() for v in items):
                self.gap(label, f"value from {fact.where} is not a list of non-empty text", required)
                return False
            value = items
        elif kind == "urls":
            items = value if isinstance(value, list) else [value]
            good = [v for v in items if is_http_url(v)]
            if len(good) != len(items):
                self.gap(label, f"dropped value(s) from {fact.where} that are not absolute "
                                "http(s) URLs", False)
            if not good:
                return False
            value = good
        else:
            check = {"text": lambda v: isinstance(v, str) and bool(v.strip()),
                     "url": is_http_url, "date": is_iso_date,
                     "int": lambda v: isinstance(v, int) and not isinstance(v, bool),
                     "number": is_number, "duration": is_duration, "time": is_time}[kind]
            if not check(value):
                self.gap(label, f"value from {fact.where} is not a valid {kind}: {value!r}",
                         required)
                return False
        node[prop] = value
        if self.exclusive_html and fact.where.startswith("html:"):
            for key in (fact.claim or fact.where).split("|"):
                self._claims[key] = label
        self.sources[label] = fact.where
        return True

    def derive(self, node: dict, scope: str, prop: str, value: Any, *, from_: str,
               path: str | None = None) -> None:
        """Structure computed from sourced facts (an @id link, an ordinal, a template)."""
        if not from_ or not from_.strip():
            raise ValueError("derive() needs the name of the facts it derives from")
        node[prop] = value
        self.sources[f"{scope}.{path or prop}"] = f"derived:{from_}"
