#!/usr/bin/env python3
"""Sync canonical agent skills and agent instruction files to their mirrors.

GENERATED FILES - DO NOT HAND-EDIT THE MIRRORS. Edit the canonical sources, then run
``python scripts/sync-skills.py``:

* ``.agents/skills/<name>/``  is the canonical source of every skill.
* ``skills/``, ``.claude/skills/``, ``.codex/skills/``, ``.gemini/skills/`` and
  ``.github/skills/`` get a byte-identical copy of each canonical skill directory.
  ``skills/`` is the path the Claude Code plugin manifest points at.
* ``AGENTS.md`` is the canonical agent instruction file; ``CLAUDE.md`` and
  ``GEMINI.md`` are byte-identical copies of it.

Only directories named in the canonical set are managed. Any other skill (for example
``.claude/skills/linkedin-post``) is never read, edited or deleted.

Modes: default writes the mirrors; ``--check`` writes nothing, prints each drifted path
and exits 1 on drift (0 when clean). Standard library only; output is deterministic.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

CANONICAL = Path(".agents/skills")
MIRRORS = (
    Path("skills"),
    Path(".claude/skills"),
    Path(".codex/skills"),
    Path(".gemini/skills"),
    Path(".github/skills"),
)
INSTRUCTION_SOURCE = Path("AGENTS.md")
INSTRUCTION_COPIES = (Path("CLAUDE.md"), Path("GEMINI.md"))


def default_root() -> Path:
    return Path(__file__).resolve().parent.parent


def validate_root(root: Path) -> Path:
    root = root.resolve()
    if not (root / CANONICAL).is_dir():
        raise SystemExit(f"error: {root} is not the repo root (no {CANONICAL}/ directory)")
    return root


def skill_names(root: Path) -> list[str]:
    names = sorted(p.name for p in (root / CANONICAL).iterdir() if p.is_dir())
    for name in names:
        if name in {".", ".."} or "/" in name or "\\" in name:
            raise SystemExit(f"error: unsafe skill name {name!r}")
    return names


def tree(path: Path) -> dict[str, bytes]:
    """Map relative posix path -> file bytes for every file under ``path``."""
    out: dict[str, bytes] = {}
    for item in sorted(path.rglob("*")):
        if item.is_symlink():
            raise SystemExit(f"error: refusing to follow symlink {item}")
        if item.is_file():
            out[item.relative_to(path).as_posix()] = item.read_bytes()
    return out


def drift(root: Path) -> list[str]:
    """Return the repo-relative paths whose content differs from the canonical source."""
    bad: list[str] = []
    for name in skill_names(root):
        want = tree(root / CANONICAL / name)
        for mirror in MIRRORS:
            dest = root / mirror / name
            have = tree(dest) if dest.is_dir() else None
            if have is None:
                bad.append((mirror / name).as_posix())
                continue
            for rel in sorted(set(want) | set(have)):
                if want.get(rel) != have.get(rel):
                    bad.append((mirror / name / rel).as_posix())
    src = root / INSTRUCTION_SOURCE
    for copy in INSTRUCTION_COPIES:
        dest = root / copy
        if not (src.is_file() and dest.is_file() and dest.read_bytes() == src.read_bytes()):
            bad.append(copy.as_posix())
    return bad


def write(root: Path) -> None:
    for name in skill_names(root):
        for mirror in MIRRORS:
            dest = root / mirror / name
            if dest.is_symlink():
                raise SystemExit(f"error: refusing to replace symlink {dest}")
            if dest.is_dir():
                shutil.rmtree(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(root / CANONICAL / name, dest)
    src = root / INSTRUCTION_SOURCE
    if src.is_file():
        for copy in INSTRUCTION_COPIES:
            shutil.copyfile(src, root / copy)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--check", action="store_true", help="report drift, write nothing")
    parser.add_argument("--root", type=Path, default=None, help="repo root (default: this repo)")
    args = parser.parse_args(argv)
    root = validate_root(args.root or default_root())
    if args.check:
        bad = drift(root)
        for path in bad:
            print(f"drift: {path}")
        if bad:
            print("run: python scripts/sync-skills.py", file=sys.stderr)
            return 1
        return 0
    write(root)
    return 0


if __name__ == "__main__":
    sys.exit(main())
