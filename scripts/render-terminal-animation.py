#!/usr/bin/env python3
"""Render ANIMATED terminal replays of real captures (docs/assets/terminal/*.txt).

Each demo replays one or more captures made by scripts/capture-terminal.py: the command on
the capture's first line is "typed", then the captured output appears line by line, then
the next capture (scene) starts, and the whole thing loops. Nothing is typed by hand: every
character drawn comes from a capture file, through the same colouring and soft-wrapping
rules as scripts/render-terminal-svg.py (which this script reuses). A capture that is cut
short says so on its last visible line, naming the full capture file.

    python scripts/render-terminal-animation.py            # write docs/assets/demo-*.svg
    python scripts/render-terminal-animation.py --check    # exit 1 if an SVG is stale
    python scripts/render-terminal-animation.py --gif      # also write demo-*.gif (Pillow)

SVG output is stdlib-only and deterministic. It animates with CSS only (no script, no
SMIL), because GitHub shows README images through ``<img>``, which never runs scripts.
Under ``prefers-reduced-motion: reduce`` every animation is switched off and the SVG shows
its final frame. The window follows the viewer's colour scheme like the static renders.

``--gif`` additionally rasterises the same timeline into an animated GIF (dark theme) for
places that do not run SVG animation. It needs Pillow (in the ``dev`` extra) and a
monospace TrueType font (Menlo, DejaVu Sans Mono or Liberation Mono); it is optional and
not part of ``--check`` because glyph rasterisation differs between machines.
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
TERMINAL = ROOT / "docs" / "assets" / "terminal"
ASSETS = ROOT / "docs" / "assets"


def _load_renderer():
    spec = importlib.util.spec_from_file_location(
        "render_terminal_svg", Path(__file__).resolve().parent / "render-terminal-svg.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(spec.name, mod)
    spec.loader.exec_module(mod)
    return mod


R = _load_renderer()

COLS = 104
# demo name -> (window title, [(capture file, max rows or None), ...])
DEMOS: dict[str, tuple[str, list[tuple[str, int | None]]]] = {
    "demo-sweep": ("omnirank sweep", [("sweep.txt", 24)]),
    "demo-prescribe-apply": ("omnirank prescribe, apply --write, undo",
                             [("prescribe.txt", None), ("apply-write.txt", None),
                              ("undo.txt", None)]),
    "demo-geo": ("omnirank geo", [("geo.txt", None)]),
}

# Timeline (seconds). Typing and line cadence are presentation only.
LEAD_IN = 0.6        # prompt shown, before the first keystroke
PER_CHAR = 0.035     # typing speed
AFTER_TYPING = 0.45  # "enter", before output starts
PER_ROW = 0.05       # output cadence
HOLD = 3.2           # final frame of a scene
HOLD_LAST = 5.0      # final frame of the last scene, before the loop restarts


@dataclass
class Scene:
    source: str
    command: str
    rows: list[list]                 # rows after the command row, as Span lists
    start: float = 0.0
    type_start: float = 0.0
    type_end: float = 0.0
    row_times: list[float] = field(default_factory=list)
    end: float = 0.0


def load_scene(name: str, max_rows: int | None) -> Scene:
    path = TERMINAL / name
    text = path.read_text(encoding="utf-8").rstrip("\n")
    lines = text.split("\n")
    if not lines[0].startswith("$ "):
        raise SystemExit(f"{name}: first line is not a command")
    command = lines[0][2:]
    if len(lines[0]) > COLS:
        raise SystemExit(f"{name}: command longer than {COLS} columns")
    rows: list[list] = []
    for spans in R.to_spans(lines)[1:]:
        rows.extend(R.wrap(spans, COLS))
    if max_rows is not None and len(rows) > max_rows:
        dropped = len(rows) - (max_rows - 1)
        rows = rows[:max_rows - 1]
        rows.append([R.Span(f"··· {dropped} more line(s) not shown; full capture: "
                            f"docs/assets/terminal/{name}", "dim")])
    return Scene(source=name, command=command, rows=rows)


def build_timeline(scenes: list[Scene]) -> float:
    t = 0.0
    for i, sc in enumerate(scenes):
        sc.start = t
        sc.type_start = t + LEAD_IN
        sc.type_end = sc.type_start + PER_CHAR * len(sc.command)
        t = sc.type_end + AFTER_TYPING
        sc.row_times = []
        for _ in sc.rows:
            sc.row_times.append(t)
            t += PER_ROW
        t += HOLD_LAST if i == len(scenes) - 1 else HOLD
        sc.end = t
    return t


# --- SVG ------------------------------------------------------------------------------

ANIM_STYLE = """
.cur{fill:#e6edf3}
@media (prefers-color-scheme: light){.cur{fill:#1f2328}}
.a{animation-duration:%(T).2fs;animation-iteration-count:infinite;animation-timing-function:linear}
.off{opacity:0}.ty{opacity:0}
@media (prefers-reduced-motion: reduce){.a{animation:none!important}}
"""


def _pct(t: float, total: float) -> str:
    return f"{min(100.0, max(0.0, 100.0 * t / total)):.3f}".rstrip("0").rstrip(".")


def _row_text(spans: list, y: int, extra: str = "") -> str:
    tspans = "".join(f'<tspan class="{s.cls}">{escape(s.text)}</tspan>' for s in spans if s.text)
    return f'<text x="{R.PAD_X}" y="{y}" xml:space="preserve"{extra}>{tspans}</text>'


def render_svg(title: str, scenes: list[Scene]) -> str:
    total = build_timeline(scenes)
    max_rows = max(len(sc.rows) for sc in scenes) + 1
    width = round(R.PAD_X * 2 + COLS * R.CHAR_W)
    height = R.PAD_TOP + max_rows * R.LINE_H + R.PAD_BOTTOM
    sources = ", ".join(f"docs/assets/terminal/{sc.source}" for sc in scenes)
    commands = "; then ".join(sc.command for sc in scenes)
    desc = (f"Animated terminal replay of real captured runs of: {commands}. Every "
            f"character comes from the capture files ({sources}); only the typing and "
            f"line-by-line timing are added. It loops every {total:.0f} seconds; with "
            "reduced motion, the final frame is shown without animation.")
    keyframes: list[str] = []
    body: list[str] = []
    n = 0

    def kf(rule: str) -> str:
        nonlocal n
        n += 1
        name = f"k{n}"
        keyframes.append(f"@keyframes {name}{{{rule}}}")
        return name

    for i, sc in enumerate(scenes):
        last = i == len(scenes) - 1
        a, b = _pct(sc.start, total), _pct(sc.end, total)
        if len(scenes) == 1:
            scene_attr = ""
        else:
            if sc.start == 0:
                rule = f"0%,{b}%{{opacity:1}}{_pct(sc.end + 0.01, total)}%,100%{{opacity:0}}"
            elif last:
                rule = (f"0%,{a}%{{opacity:0}}{_pct(sc.start + 0.01, total)}%,"
                        f"100%{{opacity:1}}")
            else:
                rule = (f"0%,{a}%{{opacity:0}}{_pct(sc.start + 0.01, total)}%,{b}%{{opacity:1}}"
                        f"{_pct(sc.end + 0.01, total)}%,100%{{opacity:0}}")
            scene_attr = (f' class="a{"" if last else " off"}" '
                          f'style="animation-name:{kf(rule)}"')
        body.append(f"<g{scene_attr}>")
        y = R.PAD_TOP
        line = "$ " + sc.command
        body.append(_row_text(
            [R.Span("$ ", "green bold"), R.Span(sc.command, "t bold")], y,
            f' textLength="{len(line) * R.CHAR_W:.2f}" lengthAdjust="spacing"'))
        # typing: a background-coloured cover with the cursor on its left edge slides
        # right one character per step, uncovering the command typed so far
        x0 = R.PAD_X + 2 * R.CHAR_W
        shift = len(sc.command) * R.CHAR_W
        ts, te = _pct(sc.type_start, total), _pct(sc.type_end, total)
        rule = (f"0%{{transform:translateX(0);opacity:1}}"
                f"{ts}%{{transform:translateX(0);opacity:1;"
                f"animation-timing-function:steps({len(sc.command)},end)}}"
                f"{te}%{{transform:translateX({shift:.2f}px);opacity:1}}"
                f"{_pct(sc.type_end + AFTER_TYPING, total)}%,100%"
                f"{{transform:translateX({shift:.2f}px);opacity:0}}")
        body.append(f'<g class="a ty" style="animation-name:{kf(rule)}">'
                    f'<rect class="bg" x="{x0:.2f}" y="{y - 14}" '
                    f'width="{shift + R.CHAR_W + 2:.2f}" height="{R.LINE_H}"/>'
                    f'<rect class="cur" x="{x0:.2f}" y="{y - 13}" width="{R.CHAR_W:.2f}" '
                    'height="16"/></g>')
        for row, t in zip(sc.rows, sc.row_times):
            y += R.LINE_H
            rule = (f"0%,{_pct(t, total)}%{{opacity:0}}"
                    f"{_pct(t + 0.04, total)}%,100%{{opacity:1}}")
            body.append(_row_text(row, y, f' class="a" style="animation-name:{kf(rule)}"'))
        body.append("</g>")

    style = R.STYLE + ANIM_STYLE % {"T": total} + "\n".join(keyframes) + "\n"
    parts = [
        (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-labelledby="t d">'),
        f'<title id="t">{escape(title)} (animated replay)</title>',
        f'<desc id="d">{escape(desc)}</desc>',
        f"<style>{style}</style>",
        (f'<clipPath id="w"><rect x="1" y="1" width="{width - 2}" height="{height - 2}" '
        'rx="10"/></clipPath>'),
        (f'<rect class="bg edge" x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" '
        'rx="10" stroke-width="1"/>'),
        f'<path class="bar" d="M1 30V11a10 10 0 0 1 10-10h{width - 22}a10 10 0 0 1 10 10v19z"/>',
        '<circle cx="20" cy="16" r="6" fill="#ff5f57"/>',
        '<circle cx="40" cy="16" r="6" fill="#febc2e"/>',
        '<circle cx="60" cy="16" r="6" fill="#28c840"/>',
        (f'<text class="title" x="{width / 2:.0f}" y="20" text-anchor="middle" '
        f'style="font-size:12px">{escape(title)}</text>'),
        '<g clip-path="url(#w)">',
        *body,
        "</g>",
        "</svg>",
    ]
    return "\n".join(parts) + "\n"


def render_demo(name: str) -> tuple[str, list[Scene]]:
    title, specs = DEMOS[name]
    scenes = [load_scene(src, rows) for src, rows in specs]
    return render_svg(title, scenes), scenes


# --- GIF (optional, Pillow) -----------------------------------------------------------

DARK = {"bg": "#0d1117", "bar": "#161b22", "edge": "#30363d", "title": "#8b949e",
        "t": "#e6edf3", "dim": "#8b949e", "red": "#ff7b72", "green": "#7ee787",
        "amber": "#e3b341", "blue": "#79c0ff", "cyan": "#56d4dd", "magenta": "#d2a8ff"}
FONT_CANDIDATES = [
    ("/System/Library/Fonts/Menlo.ttc", 0, 1),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", None, None),
    ("/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf", None, None),
]


def _fonts(size: int):
    from PIL import ImageFont
    for path, regular, bold in FONT_CANDIDATES:
        if Path(path).is_file():
            if regular is None:
                f = ImageFont.truetype(path, size)
                bold_path = path.replace("Mono.ttf", "Mono-Bold.ttf").replace(
                    "Regular", "Bold")
                fb = ImageFont.truetype(bold_path, size) if Path(bold_path).is_file() else f
                return f, fb
            return (ImageFont.truetype(path, size, index=regular),
                    ImageFont.truetype(path, size, index=bold))
    return None


def render_gif(title: str, scenes: list[Scene], dest: Path, scale: float = 1.0) -> bool:
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        print("gif: Pillow is not installed; skipped", file=sys.stderr)
        return False
    fonts = _fonts(round(13 * scale))
    if fonts is None:
        print("gif: no monospace TrueType font found; skipped", file=sys.stderr)
        return False
    regular, bold = fonts
    total = build_timeline(scenes)
    max_rows = max(len(sc.rows) for sc in scenes) + 1
    cw = R.CHAR_W * scale
    width = round((R.PAD_X * 2 + COLS * R.CHAR_W) * scale)
    height = round((R.PAD_TOP + max_rows * R.LINE_H + R.PAD_BOTTOM) * scale)

    def colour(cls: str) -> str:
        return DARK.get(cls.split()[0], DARK["t"])

    def frame(sc: Scene, typed: int, shown: int, cursor: bool):
        im = Image.new("RGB", (width, height), DARK["bg"])
        d = ImageDraw.Draw(im)
        d.rounded_rectangle([0, 0, width - 1, height - 1], radius=round(10 * scale),
                            fill=DARK["bg"], outline=DARK["edge"])
        d.rounded_rectangle([1, 1, width - 2, round(30 * scale)], radius=round(10 * scale),
                            fill=DARK["bar"])
        d.rectangle([1, round(20 * scale), width - 2, round(30 * scale)], fill=DARK["bar"])
        for cx, c in ((20, "#ff5f57"), (40, "#febc2e"), (60, "#28c840")):
            r = 6 * scale
            d.ellipse([cx * scale - r, 16 * scale - r, cx * scale + r, 16 * scale + r], fill=c)
        d.text((width / 2, 20 * scale), title, fill=DARK["title"], font=regular, anchor="ms")

        def draw_row(spans, row_index: int):
            x = R.PAD_X * scale
            y = (R.PAD_TOP + row_index * R.LINE_H) * scale
            for s in spans:
                if s.text:
                    font = bold if "bold" in s.cls else regular
                    d.text((x, y), s.text, fill=colour(s.cls), font=font, anchor="ls")
                x += len(s.text) * cw
        draw_row([R.Span("$ ", "green bold"), R.Span(sc.command[:typed], "t bold")], 0)
        if cursor:
            cx = (R.PAD_X + (2 + typed) * R.CHAR_W) * scale
            cy = (R.PAD_TOP - 13) * scale
            d.rectangle([cx, cy, cx + cw - 1, cy + 16 * scale], fill=DARK["t"])
        for k in range(shown):
            draw_row(sc.rows[k], k + 1)
        return im

    frames, durations = [], []

    def add(im, seconds: float):
        ms = max(40, round(seconds * 1000 / 10) * 10)
        frames.append(im)
        durations.append(ms)

    for i, sc in enumerate(scenes):
        add(frame(sc, 0, 0, True), sc.type_start - sc.start)
        step = 3
        for typed in range(step, len(sc.command) + step, step):
            typed = min(typed, len(sc.command))
            add(frame(sc, typed, 0, True), PER_CHAR * step)
        add(frame(sc, len(sc.command), 0, False), AFTER_TYPING)
        group = 2
        for shown in range(group, len(sc.rows) + group, group):
            shown = min(shown, len(sc.rows))
            last_frame = shown == len(sc.rows)
            hold = (HOLD_LAST if i == len(scenes) - 1 else HOLD) if last_frame else 0
            add(frame(sc, len(sc.command), shown, False), PER_ROW * group + hold)
    palette = frames[-1].quantize(colors=96, method=Image.Quantize.MEDIANCUT)
    paletted = [f.quantize(palette=palette, dither=Image.Dither.NONE) for f in frames]
    paletted[0].save(dest, save_all=True, append_images=paletted[1:], duration=durations,
                     loop=0, optimize=True, disposal=1)
    print(f"wrote {dest.relative_to(ROOT)} ({dest.stat().st_size // 1024} KB, "
          f"{len(frames)} frames, {total:.1f}s)")
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true",
                    help="write nothing; exit 1 if an animated SVG differs from a fresh render")
    ap.add_argument("--gif", action="store_true",
                    help="also write docs/assets/demo-*.gif (needs Pillow and a mono font)")
    ap.add_argument("--gif-scale", type=float, default=1.0)
    args = ap.parse_args(argv)
    stale = []
    for name in DEMOS:
        svg, scenes = render_demo(name)
        dest = ASSETS / f"{name}.svg"
        if args.check:
            if not dest.is_file() or dest.read_text(encoding="utf-8") != svg:
                stale.append(dest.name)
            continue
        dest.write_text(svg, encoding="utf-8", newline="\n")
        print(f"wrote {dest.relative_to(ROOT)} ({len(svg.encode()) // 1024} KB)")
        if args.gif:
            render_gif(DEMOS[name][0], scenes, ASSETS / f"{name}.gif", args.gif_scale)
    for name in stale:
        print(f"out of date: {name}", file=sys.stderr)
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())
