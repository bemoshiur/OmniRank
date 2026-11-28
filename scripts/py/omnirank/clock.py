"""The one place the tool asks "what day is it?" for date-dependent checks.

`OMNIRANK_AS_OF=YYYY-MM-DD` pins the date. It is a testing aid (reproducible audits,
fixtures that must not rot); normal use never sets it. Anything that is not a real
ISO date is an error rather than a silent fallback to the system clock.
"""
from __future__ import annotations

import os
from datetime import date

ENV_VAR = "OMNIRANK_AS_OF"


def today() -> date:
    raw = os.environ.get(ENV_VAR, "").strip()
    if not raw:
        return date.today()
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise ValueError(f"{ENV_VAR}={raw!r} is not a YYYY-MM-DD date") from None
