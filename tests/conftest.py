import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "py"))


import pytest


@pytest.fixture(autouse=True)
def _pin_clock(monkeypatch):
    """Pin "today" so date-dependent checks (stale content, future dates) cannot rot.

    Fixtures are dated relative to this day. Tests that exercise the pin itself override it.
    """
    monkeypatch.setenv("OMNIRANK_AS_OF", "2026-11-29")
