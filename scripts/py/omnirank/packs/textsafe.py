"""Text that came from a file the owner did not write (anchor text, page text, CSV cells).

``clean`` strips control and format characters (ANSI escapes, bidi overrides, zero-width
characters) so untrusted text is safe to print to a terminal. ``csv_cell``/``to_csv`` make
every cell safe to open in a spreadsheet: a cell that would be read as a formula is
prefixed with an apostrophe.
"""
from __future__ import annotations

import csv
import io
import unicodedata

FORMULA_LEAD = ("=", "+", "-", "@", "\t", "\r", "\n")
_STRIP = {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"}


def clean(text, limit: int = 300) -> str:
    """Printable, single-line text: control/format characters removed, whitespace collapsed."""
    out = []
    for ch in str(text):
        cat = unicodedata.category(ch)
        if cat in _STRIP:
            if ch in "\t\n\r":
                out.append(" ")
            continue
        out.append(" " if cat == "Zs" else ch)
    s = " ".join("".join(out).split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def csv_cell(value) -> str:
    """One CSV cell. Numbers pass through; text that starts like a formula gets a leading
    apostrophe (after any leading spaces, so " =1+1" is also neutralised)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    s = str(value)
    if s.lstrip(" ").startswith(FORMULA_LEAD):
        return "'" + s
    return s


def to_csv(header: list[str], rows: list[list]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow([csv_cell(h) for h in header])
    for r in rows:
        w.writerow([csv_cell(c) for c in r])
    return buf.getvalue()
