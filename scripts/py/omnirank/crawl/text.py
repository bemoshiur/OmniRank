"""Text hygiene for anything taken from a fetched page."""
from __future__ import annotations

from ..mcp_server import _strip_controls

MAX_FIELD = 1000


def clean(value: object, limit: int = MAX_FIELD) -> str:
    """Control characters and bidi overrides removed (the MCP server's rule), whitespace
    collapsed to single spaces, cut to ``limit`` characters."""
    text = _strip_controls(str(value))
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "…"


def words(text: str) -> list[str]:
    """Whitespace-separated tokens holding at least one letter or digit (Unicode-safe:
    Bengali vowel signs are not word breaks)."""
    return [w for w in text.split() if any(c.isalnum() for c in w)]
