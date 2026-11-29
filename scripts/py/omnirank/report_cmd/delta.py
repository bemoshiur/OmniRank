"""Before/after comparison of two sweep reports (pure, no I/O)."""
from __future__ import annotations

from dataclasses import dataclass, field

REGRESSION_SEVERITIES = ("error", "warning")


def _key(f: dict) -> tuple[str, str, str]:
    return (f["id"], f["url"], f["gate"])


@dataclass
class Delta:
    previous: dict | None
    current: dict
    new_findings: list[dict] = field(default_factory=list)
    resolved: list[dict] = field(default_factory=list)
    score_changes: dict[str, int] = field(default_factory=dict)
    new_layers: list[str] = field(default_factory=list)
    new_not_evaluated: list[dict] = field(default_factory=list)
    min_drop: int = 1

    @property
    def regressions(self) -> list[dict]:
        return [f for f in self.new_findings if f["severity"] in REGRESSION_SEVERITIES]

    @property
    def score_drops(self) -> dict[str, int]:
        return {k: v for k, v in self.score_changes.items() if v <= -self.min_drop}

    @property
    def has_regression(self) -> bool:
        return bool(self.regressions or self.score_drops)


def compute(previous: dict | None, current: dict, min_drop: int = 1) -> Delta:
    """``min_drop``: a layer score must fall by at least this many points to count as a
    regression on its own (new error/warning findings always count)."""
    if previous is None:
        return Delta(previous=None, current=current, min_drop=min_drop)
    before = {_key(f) for f in previous["findings"]}
    after = {_key(f) for f in current["findings"]}
    changes = {layer: current["score"][layer] - previous["score"][layer]
               for layer in current["score"]
               if layer != "overall" and layer in previous["score"]}
    prev_ne = {(e["gate"], e["reason"], e["target"]) for e in previous["notEvaluated"]}
    return Delta(
        previous=previous, current=current,
        new_findings=[f for f in current["findings"] if _key(f) not in before],
        resolved=[f for f in previous["findings"] if _key(f) not in after],
        score_changes=changes,
        new_layers=[layer for layer in current["score"]
                    if layer != "overall" and layer not in previous["score"]],
        min_drop=min_drop,
        new_not_evaluated=[e for e in current["notEvaluated"]
                           if (e["gate"], e["reason"], e["target"]) not in prev_ne],
    )
