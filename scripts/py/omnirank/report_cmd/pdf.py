"""PDF output without a new dependency: only through a converter that happens to be installed.

A PDF cannot be produced with the standard library. ``weasyprint`` or ``wkhtmltopdf`` is
used if found on PATH; the command is an argv list run without a shell, every path is made
absolute (so it can never look like an option) and NUL bytes are refused. With neither
installed the caller exits 2 with guidance: the HTML report is print-optimized, so any
browser's "Save as PDF" gives the same result.
"""
from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

from .model import clean

TIMEOUT_SECONDS = 120

GUIDANCE = ("no PDF converter found on PATH. Install weasyprint or wkhtmltopdf and re-run, "
            "or run `omnirank report --format html` and print the page to PDF from a "
            "browser (the HTML is print-optimized, with no external assets).")


class PdfError(Exception):
    pass


class PdfUnavailable(PdfError):
    def __init__(self) -> None:
        super().__init__(GUIDANCE)


_CONVERTERS: tuple[tuple[str, Callable[[str, str, str], list[str]]], ...] = (
    ("weasyprint", lambda exe, i, o: [exe, i, o]),
    ("wkhtmltopdf", lambda exe, i, o: [exe, "--quiet", "--disable-javascript", i, o]),
)


def _abs(p: str | Path) -> str:
    s = str(p)
    if "\x00" in s or "\n" in s or "\r" in s:
        raise PdfError("refusing a path with NUL or newline characters")
    return str(Path(s).resolve())


def build_argv(exe: str, html: str | Path, out: str | Path, *, name: str | None = None) -> list[str]:
    exe_s = str(exe)
    if "\x00" in exe_s:
        raise PdfError("refusing a converter path with a NUL character")
    base = name or Path(exe_s).name
    for cname, build in _CONVERTERS:
        if cname == base:
            return build(exe_s, _abs(html), _abs(out))
    raise PdfError(f"unsupported converter {clean(base, 40)!r}")


def convert(html: str | Path, out: str | Path, *,
            which: Callable[[str], str | None] | None = None,
            run: Callable | None = None) -> str:
    """Convert ``html`` to ``out``; returns the converter's name."""
    which = which or shutil.which
    run = run or subprocess.run
    for name, _ in _CONVERTERS:
        exe = which(name)
        if not exe:
            continue
        argv = build_argv(exe, html, out, name=name)
        try:
            proc = run(argv, shell=False, capture_output=True, timeout=TIMEOUT_SECONDS,
                       check=False, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise PdfError(f"{name} did not finish within {TIMEOUT_SECONDS}s") from None
        except OSError as exc:
            raise PdfError(f"could not run {name}: {clean(exc, 200)}") from None
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", "replace") if isinstance(
                proc.stderr, bytes) else str(proc.stderr)
            raise PdfError(f"{name} failed (exit {proc.returncode}): {clean(err, 300)}")
        if not Path(out).is_file():
            raise PdfError(f"{name} reported success but wrote no file")
        return name
    raise PdfUnavailable()
