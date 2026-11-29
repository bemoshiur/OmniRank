"""docs/assets/demo-*.svg: animated replays of real captures, CSS-only, reduced-motion safe."""
from __future__ import annotations

import importlib.util
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "docs" / "assets"
TERMINAL = ASSETS / "terminal"
MAX_BYTES = 300 * 1024


def _animator():
    spec = importlib.util.spec_from_file_location(
        "render_terminal_animation", ROOT / "scripts" / "render-terminal-animation.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _demos():
    return sorted(_animator().DEMOS)


def test_every_animated_svg_is_a_fresh_render_of_its_captures():
    assert _animator().main(["--check"]) == 0


def test_animated_svgs_are_css_only_labelled_and_small():
    for name in _demos():
        path = ASSETS / f"{name}.svg"
        body = path.read_text(encoding="utf-8")
        ET.fromstring(body)
        assert path.stat().st_size < MAX_BYTES, name
        assert "<script" not in body and "<animate" not in body and "<set" not in body, name
        assert "@keyframes" in body, name
        assert re.search(r"prefers-reduced-motion:\s*reduce\)\{\.a\{animation:none!important",
                         body), name
        assert 'role="img"' in body and "<title" in body and "<desc" in body, name
        assert "prefers-color-scheme: light" in body, name


def test_every_drawn_row_comes_from_a_capture():
    """Each visible text row is a (soft-wrapped) piece of a capture, or the cut-off note."""
    mod = _animator()
    for name in _demos():
        _title, specs = mod.DEMOS[name]
        corpus = " ".join(" ".join((TERMINAL / src).read_text(encoding="utf-8").split())
                          for src, _rows in specs)
        body = (ASSETS / f"{name}.svg").read_text(encoding="utf-8")
        root = ET.fromstring(body)
        ns = "{http://www.w3.org/2000/svg}"
        for text in root.iter(f"{ns}text"):
            if text.get("class") == "title":
                continue
            row = " ".join("".join(text.itertext()).split())
            if not row or row.startswith("··· "):
                continue
            assert row in corpus, f"{name}: {row!r} is not in its captures"


def test_gifs_if_present_are_small_gifs():
    for name in _demos():
        gif = ASSETS / f"{name}.gif"
        if gif.exists():
            assert gif.read_bytes()[:6] in (b"GIF87a", b"GIF89a"), name
            assert gif.stat().st_size < MAX_BYTES, name
