"""The finding record shared by both packs."""
from __future__ import annotations

from dataclasses import asdict, dataclass

ERROR, WARNING, ADVICE = "error", "warning", "advice"
SEVERITIES = (ERROR, WARNING, ADVICE)
EVIDENCE_TAGS = ("[standard]", "[guideline]", "[correlational]", "[experimental]")


@dataclass(frozen=True)
class PackFinding:
    """One thing a pack noticed. ``advice`` never affects the exit code."""

    id: str
    severity: str
    message: str
    evidence: str
    path: str | None = None
    line: int | None = None

    def __post_init__(self):
        if self.severity not in SEVERITIES:
            raise ValueError(f"bad severity {self.severity!r}")
        if self.evidence not in EVIDENCE_TAGS:
            raise ValueError(f"bad evidence tag {self.evidence!r}")

    @property
    def location(self) -> str:
        if self.path and self.line:
            return f"{self.path}:{self.line}"
        return self.path or ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d["location"] = self.location
        return d


def has_findings(findings: list[PackFinding]) -> bool:
    """Exit-code rule: errors and warnings count; advice does not."""
    return any(f.severity in (ERROR, WARNING) for f in findings)


class PackError(Exception):
    """A usage or configuration problem (bad path, unusable CSV). The CLI exits 2."""
