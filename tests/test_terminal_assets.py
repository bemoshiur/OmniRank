"""docs/assets/terminal: real captures and the SVGs drawn from them stay in sync."""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TERMINAL = ROOT / "docs" / "assets" / "terminal"


def _renderer():
    spec = importlib.util.spec_from_file_location(
        "render_terminal_svg", ROOT / "scripts" / "render-terminal-svg.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_every_capture_names_its_command_and_how_it_was_made():
    captures = sorted(TERMINAL.glob("*.txt"))
    assert captures
    for path in captures:
        first, second = path.read_text(encoding="utf-8").splitlines()[:2]
        assert first.startswith("$ omnirank "), path.name
        assert second.startswith("# capture: ") and re.search(r"exit \d+$", second), path.name


def test_every_svg_is_a_fresh_render_of_its_capture():
    assert _renderer().main(["--check"]) == 0


def test_svgs_keep_text_as_text_and_are_labelled():
    for path in sorted(TERMINAL.glob("*.svg")):
        body = path.read_text(encoding="utf-8")
        assert 'role="img"' in body and "<title" in body and "<desc" in body, path.name
        assert "<text" in body and "<image" not in body, path.name
        assert "prefers-color-scheme: light" in body, path.name


def test_wrap_changes_only_whitespace():
    mod = _renderer()
    line = "    fix: " + "word " * 60
    rows = mod.wrap([mod.Span(line)], 40)
    joined = "".join(s.text for row in rows for s in row)
    assert joined.split() == line.split()
    assert all(sum(len(s.text) for s in row) <= 40 for row in rows)


def test_readme_embeds_only_svgs_that_exist():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for ref in re.findall(r'src="(docs/assets/[^"]+)"', readme):
        assert (ROOT / ref).is_file(), ref
