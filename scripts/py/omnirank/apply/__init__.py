"""Write the MECHANICAL fixes `prescribe` previews: `omnirank apply` / `undo`.

`engine` decides and writes; `patch` applies diffs strictly; `journal` records
every write so it can be undone. See docs/apply.md.
"""
from __future__ import annotations

from .engine import (
    ApplyAborted,
    Candidate,
    Decision,
    FileChange,
    UndoRefused,
    check_target,
    decide,
    plan,
    preflight,
    undo,
    write,
)

__all__ = ["ApplyAborted", "Candidate", "Decision", "FileChange", "UndoRefused",
           "check_target", "decide", "plan", "preflight", "undo", "write"]
