"""README.md: every relative link and asset exists, every shown command parses, and no
fabricated trust signal or outcome promise creeps in."""
from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
BODY = README.read_text(encoding="utf-8")

MD_LINK = re.compile(r"\]\(([^)\s]+)\)")
HTML_REF = re.compile(r'(?:src|srcset|href)="([^"]+)"')


def _relative_targets() -> list[str]:
    targets = MD_LINK.findall(BODY) + HTML_REF.findall(BODY)
    out = []
    for t in targets:
        if t.startswith(("http://", "https://", "mailto:", "#")):
            continue
        out.append(t)
    return sorted(set(out))


def _anchors() -> set[str]:
    anchors = set()
    for line in BODY.splitlines():
        m = re.match(r"^#{1,6} (.+)$", line)
        if m:
            slug = re.sub(r"[^\w\- ]", "", m.group(1).strip().lower()).replace(" ", "-")
            anchors.add(slug)
    return anchors


def test_relative_links_and_assets_exist():
    missing = [t for t in _relative_targets()
               if not (ROOT / t.split("#", 1)[0]).exists()]
    assert not missing, f"README links to missing paths: {missing}"


def test_in_page_anchors_resolve():
    anchors = _anchors()
    bad = [a for a in re.findall(r"\]\(#([^)]+)\)", BODY) if a not in anchors]
    assert not bad, f"README links to missing headings: {bad}"


def test_logo_uses_picture_with_both_colour_schemes():
    assert "<picture>" in BODY
    assert 'media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg"' in BODY
    assert 'media="(prefers-color-scheme: light)" srcset="docs/assets/logo-light.svg"' in BODY


def test_embedded_demos_are_the_animated_replays():
    for name in ("demo-sweep", "demo-prescribe-apply", "demo-geo"):
        assert f'src="docs/assets/{name}.svg"' in BODY, name


def _shown_commands() -> list[str]:
    commands = []
    for block in re.findall(r"```bash\n(.*?)```", BODY, re.DOTALL):
        joined = re.sub(r"\\\n\s*", " ", block)
        for line in joined.splitlines():
            line = line.split(" #", 1)[0].strip()
            line = re.sub(r"^(?:[A-Z_]+=\S+\s+)+", "", line)   # env assignments
            line = line.split(" > ", 1)[0]
            if line.startswith("omnirank "):
                commands.append(line)
    return commands


def test_readme_shows_commands():
    assert len(_shown_commands()) >= 20


@pytest.mark.parametrize("command", _shown_commands())
def test_every_shown_command_parses(command):
    from omnirank.cli import _build_parser

    argv = shlex.split(command)[1:]
    try:
        _build_parser().parse_args(argv)
    except SystemExit as exc:  # argparse rejects an unknown command or flag
        pytest.fail(f"`{command}` does not parse (exit {exc.code})")


def test_every_table_command_is_a_real_subcommand():
    from omnirank.cli import _build_parser

    parser = _build_parser()
    sub = next(a for a in parser._actions if a.__class__.__name__ == "_SubParsersAction")
    names = set(sub.choices)
    shown = set(re.findall(r"`omnirank ([a-z]+)", BODY))
    assert shown and shown <= names, f"unknown subcommands: {sorted(shown - names)}"


# --- no fabricated trust signals, no promised outcome ---------------------------------

NEGATION = re.compile(r"\b(no|not|nothing|never|cannot|can't|does not|doesn't|without)\b",
                      re.IGNORECASE)
FAKE_SIGNALS = [
    r"img\.shields\.io/github/(stars|forks|watchers|downloads)",
    r"img\.shields\.io/(pypi|npm)/d[mwt]?\b",
    r"img\.shields\.io/pepy",
    r"\btrusted by\b",
    r"\bused by\b",
    r"\b\d[\d,.]*\s*[kKmM]?\+?\s+(stars|downloads|users|installs|companies|customers|teams)\b",
    r"\b(award|awarded|best[- ]in[- ]class|#1|number one|industry[- ]leading)\b",
    r"\btestimonials?\b",
    r"★|⭐",
    r"\b\d(\.\d)?\s*/\s*5\b",
]


@pytest.mark.parametrize("pattern", FAKE_SIGNALS)
def test_no_fabricated_trust_signals(pattern):
    hits = [ln for ln in BODY.splitlines() if re.search(pattern, ln, re.IGNORECASE)]
    assert not hits, f"README carries an unverifiable trust signal: {hits}"


def test_guarantees_appear_only_as_denials():
    for line in BODY.splitlines():
        if re.search(r"guarante", line, re.IGNORECASE):
            assert NEGATION.search(line), f"affirmative guarantee: {line!r}"


def test_no_promise_of_rankings_or_citations():
    lowered = " ".join(BODY.split()).lower()
    for phrase in ("guaranteed rankings", "guaranteed ai citations", "will rank higher",
                   "boost your rankings", "get cited by ai", "rank #1"):
        assert phrase not in lowered, phrase
