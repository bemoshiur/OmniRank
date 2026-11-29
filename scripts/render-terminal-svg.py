#!/usr/bin/env python3
"""Render captured terminal text (docs/assets/terminal/*.txt) as SVG "screenshots".

Stdlib only. The text stays real ``<text>`` in the SVG (selectable, searchable, read by
screen readers); nothing is rasterised. The window follows the viewer's colour scheme
(dark by default, light under ``prefers-color-scheme: light``).

    python scripts/render-terminal-svg.py                       # every capture
    python scripts/render-terminal-svg.py docs/assets/terminal/sweep.txt --max-lines 30
    python scripts/render-terminal-svg.py --check               # exit 1 if an SVG is stale

Colour: ANSI SGR escapes in a capture are honoured. OmniRank itself prints plain text, so
for plain captures the renderer adds colour from a small, fixed rule set (prompt, diff
markers, ERRORS/WARNINGS/INFO headings, ``fix:`` and ``e.g.`` prefixes, doctor states).
Colour is presentation only: the characters drawn are exactly the characters captured.
Long lines are soft-wrapped at ``--cols`` (at a space, with a hanging indent). ``--max-lines`` drops the
tail and says so on a visible final line, naming the full capture file.
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
TERMINAL = ROOT / "docs" / "assets" / "terminal"

# Per-capture defaults used when rendering everything (name -> (max_lines, title)).
DEFAULTS: dict[str, tuple[int | None, str]] = {
    "sweep": (26, "omnirank sweep"),
    "prescribe": (None, "omnirank prescribe"),
    "apply": (None, "omnirank apply (dry run)"),
    "apply-write": (None, "omnirank apply --write"),
    "undo": (None, "omnirank undo"),
    "aeo": (None, "omnirank aeo"),
    "schema": (None, "omnirank schema validate"),
    "geo": (None, "omnirank geo"),
    "doctor": (None, "omnirank doctor"),
    "dogfood": (14, "omnirank sweep (this repo's site)"),
}

FONT_SIZE = 13
CHAR_W = 7.83          # advance of a 13px monospace glyph (~0.602em)
LINE_H = 19
PAD_X = 20
PAD_TOP = 48           # below the title bar
PAD_BOTTOM = 18

STYLE = """
.bg{fill:#0d1117}.bar{fill:#161b22}.edge{stroke:#30363d}.title{fill:#8b949e}
.t{fill:#e6edf3}.dim{fill:#8b949e}.red{fill:#ff7b72}.green{fill:#7ee787}
.amber{fill:#e3b341}.blue{fill:#79c0ff}.cyan{fill:#56d4dd}.magenta{fill:#d2a8ff}
.bold{font-weight:700}
@media (prefers-color-scheme: light){
.bg{fill:#ffffff}.bar{fill:#f6f8fa}.edge{stroke:#d0d7de}.title{fill:#57606a}
.t{fill:#1f2328}.dim{fill:#6e7781}.red{fill:#cf222e}.green{fill:#116329}
.amber{fill:#9a6700}.blue{fill:#0550ae}.cyan{fill:#1b7c83}.magenta{fill:#8250df}}
text{font-family:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,"Liberation Mono",monospace;
font-size:13px;white-space:pre}
"""

ANSI = re.compile(r"\x1b\[([0-9;]*)m")
ANSI_FG = {30: "dim", 31: "red", 32: "green", 33: "amber", 34: "blue", 35: "magenta",
           36: "cyan", 37: "t", 90: "dim", 91: "red", 92: "green", 93: "amber",
           94: "blue", 95: "magenta", 96: "cyan", 97: "t"}


@dataclass
class Span:
    text: str
    cls: str = "t"


def parse_ansi(line: str) -> list[Span]:
    spans, colour, bold, pos = [], "t", False, 0
    for m in ANSI.finditer(line):
        if m.start() > pos:
            spans.append(Span(line[pos:m.start()], colour + (" bold" if bold else "")))
        for code in [int(c) if c else 0 for c in m.group(1).split(";")]:
            if code == 0:
                colour, bold = "t", False
            elif code == 1:
                bold = True
            elif code == 2:
                colour = "dim"
            elif code == 22:
                bold = False
            elif code in ANSI_FG:
                colour = ANSI_FG[code]
            elif code == 39:
                colour = "t"
        pos = m.end()
    if pos < len(line):
        spans.append(Span(line[pos:], colour + (" bold" if bold else "")))
    return spans or [Span("")]


# --- plain-text highlighting (presentation only) -----------------------------------
HEADINGS = {"ERRORS": "red bold", "WARNINGS": "amber bold", "INFO": "blue bold",
            "NOT FIXED": "amber bold", "SKIPPED": "amber bold", "NOT EVALUATED": "dim bold",
            "VALID": "green bold",
            "NOT ELIGIBLE": "amber bold", "Notes": "dim bold"}
DOCTOR_STATE = re.compile(r"^(  \S.*?\s{2,})(ok|warning|absent|not checked|problem|error)(\b.*)$")
SCORE = re.compile(r"(overall \d+/100)")
PREFIX = re.compile(r"^(\s+)(fix:|e\.g\.|observed:|before:|after:|todo:|expected:|report:"
                    r"|wrote|restored|journal:|undo:)(.*)$")
TAG = re.compile(r"^(\s+)(\[\d+×\]|\[experimental\]|\[guideline\]|\[required\]|\[recommended\]"
                 r"|\[correlational\])(.*)$")
STATE_CLS = {"ok": "green", "warning": "amber", "absent": "dim", "not checked": "dim",
             "problem": "red", "error": "red"}
PREFIX_CLS = {"fix:": "green", "e.g.": "dim", "observed:": "dim", "before:": "red",
              "after:": "green", "todo:": "amber", "expected:": "dim", "report:": "dim",
              "wrote": "green", "restored": "green", "journal:": "dim", "undo:": "dim"}


def highlight(line: str, in_diff: bool) -> list[Span]:
    if line.startswith("$ "):
        return [Span("$ ", "green bold"), Span(line[2:], "t bold")]
    if line.startswith("# "):
        return [Span(line, "dim")]
    if in_diff:
        if line.startswith(("--- ", "+++ ")):
            return [Span(line, "t bold")]
        if line.startswith("@@"):
            return [Span(line, "cyan")]
        if line.startswith("+"):
            return [Span(line, "green")]
        if line.startswith("-"):
            return [Span(line, "red")]
    stripped = line.strip()
    for head, cls in HEADINGS.items():
        if stripped == head or stripped.startswith(head + " (") or stripped.startswith(head + ":"):
            return [Span(line, cls)]
    if line.startswith("OmniRank ") or line.startswith("omnirank "):
        return [Span(line, "t bold")]
    m = SCORE.search(line)
    if m:
        return [Span(line[:m.start()], "t"), Span(m.group(1), "cyan bold"),
                Span(line[m.end():], "t")]
    m = DOCTOR_STATE.match(line)
    if m:
        return [Span(m.group(1), "t"), Span(m.group(2), STATE_CLS[m.group(2)]),
                Span(m.group(3), "dim")]
    m = TAG.match(line)
    if m:
        tag = m.group(2)
        cls = ("magenta" if tag in ("[experimental]", "[guideline]", "[correlational]")
               else "amber" if tag == "[recommended]" else "red" if tag == "[required]"
               else "blue")
        return [Span(m.group(1)), Span(tag, cls + " bold"), Span(m.group(3), "t")]
    m = PREFIX.match(line)
    if m:
        cls = PREFIX_CLS[m.group(2)]
        rest = "dim" if cls == "dim" else "t"
        return [Span(m.group(1)), Span(m.group(2), cls), Span(m.group(3), rest)]
    if line.startswith("AI crawler policy"):
        return [Span(line, "magenta bold")]
    return [Span(line, "t")]


def to_spans(lines: list[str]) -> list[list[Span]]:
    out, in_diff = [], False
    for line in lines:
        if ANSI.search(line):
            out.append(parse_ansi(line))
            continue
        if line.startswith("--- a/") or line.startswith("--- "):
            in_diff = True
        elif in_diff and line and not line.startswith((" ", "+", "-", "@@")):
            in_diff = False
        out.append(highlight(line, in_diff))
    return out


def _slice(spans: list[Span], start: int, end: int) -> list[Span]:
    out, pos = [], 0
    for span in spans:
        a, b = max(start, pos), min(end, pos + len(span.text))
        if a < b:
            out.append(Span(span.text[a - pos:b - pos], span.cls))
        pos += len(span.text)
    return out


def wrap(spans: list[Span], cols: int) -> list[list[Span]]:
    """Soft-wrap one logical line at ``cols`` characters, at a space where there is one,
    keeping each span's class. The space at a break becomes the line break and
    continuation rows get the line's own indent plus two spaces: only whitespace changes."""
    text = "".join(s.text for s in spans)
    if len(text) <= cols:
        return [spans]
    indent = " " * min(len(text) - len(text.lstrip(" ")) + 2, cols // 2)
    rows, start, width = [], 0, cols
    while len(text) - start > width:
        cut = text.rfind(" ", start + 1, start + width + 1)
        end = cut if cut > start + width // 3 else start + width
        rows.append(_slice(spans, start, end))
        start = end + 1 if end == cut else end
        width = cols - len(indent)
    rows.append(_slice(spans, start, len(text)))
    return [rows[0]] + [[Span(indent)] + row for row in rows[1:]]


def render(text: str, title: str, cols: int = 104, max_lines: int | None = None,
           source_name: str = "") -> str:
    lines = text.rstrip("\n").split("\n")
    command = lines[0][2:] if lines and lines[0].startswith("$ ") else title
    rows: list[list[Span]] = []
    for spans in to_spans(lines):
        rows.extend(wrap(spans, cols))
    dropped = 0
    if max_lines is not None and len(rows) > max_lines:
        dropped = len(rows) - (max_lines - 1)
        rows = rows[:max_lines - 1]
        rows.append([Span(f"··· {dropped} more line(s) not shown; full capture: "
                          f"{source_name}", "dim")])
    width = round(PAD_X * 2 + cols * CHAR_W)
    height = PAD_TOP + len(rows) * LINE_H + PAD_BOTTOM
    desc = (f"Terminal screenshot rendered from a real captured run of: {command}. "
            f"The text is the program's actual output"
            + (f"; the last {dropped} line(s) are cut and named on the final line" if dropped
               else "") + ".")
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-labelledby="t d">',
        f'<title id="t">{escape(title)}</title>',
        f'<desc id="d">{escape(desc)}</desc>',
        f"<style>{STYLE}</style>",
        f'<rect class="bg edge" x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" '
        'rx="10" stroke-width="1"/>',
        f'<path class="bar" d="M1 30V11a10 10 0 0 1 10-10h{width - 22}a10 10 0 0 1 10 10v19z"/>',
        '<circle cx="20" cy="16" r="6" fill="#ff5f57"/>',
        '<circle cx="40" cy="16" r="6" fill="#febc2e"/>',
        '<circle cx="60" cy="16" r="6" fill="#28c840"/>',
        f'<text class="title" x="{width / 2:.0f}" y="20" text-anchor="middle" '
        f'style="font-size:12px">{escape(title)}</text>',
    ]
    y = PAD_TOP
    for row in rows:
        tspans = "".join(f'<tspan class="{s.cls}">{escape(s.text)}</tspan>'
                         for s in row if s.text)
        parts.append(f'<text x="{PAD_X}" y="{y}" xml:space="preserve">{tspans}</text>')
        y += LINE_H
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def render_file(src: Path, cols: int, max_lines: int | None, title: str | None) -> str:
    stem = src.stem
    default_lines, default_title = DEFAULTS.get(stem, (None, f"omnirank {stem}"))
    try:
        name = str(src.resolve().relative_to(ROOT))
    except ValueError:
        name = src.name
    return render(src.read_text(encoding="utf-8"), title or default_title, cols,
                  max_lines if max_lines is not None else default_lines, name)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("files", nargs="*", type=Path,
                    help="captures to render (default: every docs/assets/terminal/*.txt)")
    ap.add_argument("--cols", type=int, default=104)
    ap.add_argument("--max-lines", type=int, default=None)
    ap.add_argument("--title", default=None)
    ap.add_argument("--check", action="store_true",
                    help="write nothing; exit 1 if an SVG differs from a fresh render")
    args = ap.parse_args(argv)
    files = args.files or sorted(TERMINAL.glob("*.txt"))
    stale = []
    for src in files:
        svg = render_file(src, args.cols, args.max_lines, args.title)
        dest = src.with_suffix(".svg")
        if args.check:
            if not dest.is_file() or dest.read_text(encoding="utf-8") != svg:
                stale.append(dest.name)
            continue
        dest.write_text(svg, encoding="utf-8", newline="\n")
        print(f"wrote {dest}")
    for name in stale:
        print(f"out of date: {name}", file=sys.stderr)
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())
