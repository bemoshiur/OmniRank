"""Input files are confined to a root directory: no symlinks, no ``..`` or absolute-path
escape."""
from __future__ import annotations

from pathlib import Path


class PathError(Exception):
    pass


def confined(name: str, root: Path) -> Path:
    root_real = root.resolve()
    candidate = Path(name) if Path(name).is_absolute() else root / name
    if candidate.is_symlink():
        raise PathError(f"{name} is a symlink; not followed")
    real = candidate.resolve()
    if real != root_real and root_real not in real.parents:
        raise PathError(f"{name} is outside the root {root} (use --root)")
    if not real.is_file():
        raise PathError(f"{name} is not a regular file (or does not exist)")
    return real
