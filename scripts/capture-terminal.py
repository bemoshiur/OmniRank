#!/usr/bin/env python3
"""Capture REAL `omnirank` CLI output into docs/assets/terminal/*.txt, offline.

Every capture runs the actual CLI entry point (`omnirank.cli.main`) in-process and
records exactly what it printed to stdout and stderr. Nothing is typed by hand.

Commands that fetch pages (`sweep`, `prescribe`, `apply`) are pointed at committed
fixture files through an in-process ``httpx.MockTransport`` (``omnirank.fetch``'s own
``transport_factory`` hook), so no socket is opened and the result never depends on a
third-party site. The mock serves the files under the fixture directory byte-for-byte;
a missing file is a 404, and a plain ``http://`` request gets a 301 to ``https://``
(the way a static host such as GitHub Pages answers). It sends no other headers, so
header-based findings (HSTS, CSP, ...) reflect that and nothing else.

    PYTHONPATH=scripts/py python scripts/capture-terminal.py           # rewrite captures
    PYTHONPATH=scripts/py python scripts/capture-terminal.py --check   # exit 1 if stale

The ``apply`` and ``undo`` captures run against a scratch copy of the demo fixture,
committed to a throwaway git repository in a temporary directory (``./site``), so the
committed fixture is never modified. The journal id ``apply --write`` prints is a
timestamp; it is shown as ``<journal-id>`` so a re-run produces the same text.

The first line of every capture is the command as a user would type it; the second
line says how the capture was produced. Render them with scripts/render-terminal-svg.py.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "py"))

import httpx  # noqa: E402
from omnirank import fetch as omnirank_fetch  # noqa: E402
from omnirank.cli import main as omnirank_main  # noqa: E402

OUT = ROOT / "docs" / "assets" / "terminal"
DEMO_SITE = ROOT / "scripts" / "fixtures" / "demo-site"
DOCS_SITE = ROOT / "docs" / "site"
DEMO_BASE = "https://trailhead.example"
DOCS_BASE = "https://bemoshiur.github.io/OmniRank"


def _mock_transport(site: Path, base: str) -> httpx.MockTransport:
    """Serve ``site`` at ``base``. ``sitemap.xml.tmpl`` (the demo fixture's sitemap with a
    ``__BASE_URL__`` placeholder) is served as ``sitemap.xml`` with the base filled in."""
    prefix = urlsplit(base).path.rstrip("/")
    host = urlsplit(base).netloc

    def handler(request: httpx.Request) -> httpx.Response:
        url = request.url
        if url.scheme == "http":
            return httpx.Response(301, headers={"Location": str(url.copy_with(scheme="https"))})
        if url.host != host or not url.path.startswith(prefix):
            return httpx.Response(404, text="not found")
        rel = url.path[len(prefix):].lstrip("/")
        path = site / rel
        if rel == "" or path.is_dir():
            path = path / "index.html"
        if rel == "sitemap.xml" and not path.is_file() and (site / "sitemap.xml.tmpl").is_file():
            body = (site / "sitemap.xml.tmpl").read_text(encoding="utf-8")
            return httpx.Response(200, text=body.replace("__BASE_URL__", base),
                                  headers={"Content-Type": "application/xml"})
        if not path.is_file() or site.resolve() not in path.resolve().parents:
            return httpx.Response(404, text="not found")
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        return httpx.Response(200, content=path.read_bytes(), headers={"Content-Type": ctype})

    return httpx.MockTransport(handler)


# Unset while capturing so `doctor` shows a clean machine, never the capturer's setup.
CREDENTIAL_ENV = ("OMNIRANK_GOOGLE_ACCESS_TOKEN", "GOOGLE_APPLICATION_CREDENTIALS",
                  "OMNIRANK_GOOGLE_OAUTH_CLIENT", "OMNIRANK_USE_KEYCHAIN",
                  "OMNIRANK_BING_API_KEY", "OMNIRANK_INDEXNOW_KEY", "OMNIRANK_YANDEX_TOKEN",
                  "GEMINI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY",
                  "PERPLEXITY_API_KEY")


def _run(argv: list[str], transport: httpx.MockTransport | None, cwd: Path) -> tuple[int, str]:
    out = io.StringIO()
    previous = omnirank_fetch.transport_factory
    old_cwd = Path.cwd()
    saved_env = dict(os.environ)
    try:
        for key in CREDENTIAL_ENV:
            os.environ.pop(key, None)
        os.environ["HOME"] = str(cwd / "home")
        omnirank_fetch.transport_factory = (lambda: transport) if transport else None
        os.chdir(cwd)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = omnirank_main(argv)
            except SystemExit as exc:  # argparse
                code = exc.code if isinstance(exc.code, int) else 1
    finally:
        omnirank_fetch.transport_factory = previous
        os.chdir(old_cwd)
        os.environ.clear()
        os.environ.update(saved_env)
    return code or 0, out.getvalue()


SCRATCH_NOTE = ("./site is a scratch git copy of scripts/fixtures/demo-site; pages served by "
                "an in-process mock transport (no network)")
JOURNAL_ID = re.compile(r"\b\d{8}T\d{12}Z\b")


def _scratch_site(work: Path) -> None:
    """Copy the demo fixture to ``work/site`` and commit it to a throwaway git repository,
    so ``apply --write`` runs under its normal git safety checks (no ``--force``)."""
    site = work / "site"
    shutil.copytree(DEMO_SITE, site)
    env = {**os.environ, "GIT_AUTHOR_NAME": "capture", "GIT_AUTHOR_EMAIL": "capture@example.invalid",
           "GIT_COMMITTER_NAME": "capture", "GIT_COMMITTER_EMAIL": "capture@example.invalid",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "fixture"]):
        subprocess.run(["git", *args], cwd=site, env=env, check=True)


# name -> (shown command, argv, served site or None, note)
CAPTURES: list[tuple[str, str, list[str], tuple[Path, str] | None, str]] = [
    ("sweep",
     "omnirank sweep https://trailhead.example/ --top 3 --out .omnirank/demo-sweep.json",
     ["sweep", f"{DEMO_BASE}/", "--top", "3", "--out", ".omnirank/demo-sweep.json"],
     (DEMO_SITE, DEMO_BASE),
     "scripts/fixtures/demo-site served by an in-process mock transport (no network)"),
    ("prescribe",
     "omnirank prescribe https://trailhead.example/ --root scripts/fixtures/demo-site",
     ["prescribe", f"{DEMO_BASE}/", "--root", "{root}/scripts/fixtures/demo-site"],
     (DEMO_SITE, DEMO_BASE),
     "scripts/fixtures/demo-site served by an in-process mock transport (no network)"),
    ("apply",
     "omnirank apply https://trailhead.example/ --root site",
     ["apply", f"{DEMO_BASE}/", "--root", "site"],
     (DEMO_SITE, DEMO_BASE),
     f"{SCRATCH_NOTE}; dry run"),
    ("apply-write",
     "omnirank apply https://trailhead.example/ --root site --write",
     ["apply", f"{DEMO_BASE}/", "--root", "site", "--write"],
     (DEMO_SITE, DEMO_BASE),
     f"{SCRATCH_NOTE}; journal id shown as <journal-id>"),
    ("undo",
     "omnirank undo --last --root site",
     ["undo", "--last", "--root", "site"],
     None,
     ("./site is the scratch git copy, right after the apply --write capture; no network; "
      "journal id shown as <journal-id>")),
    ("aeo",
     "omnirank aeo --file scripts/fixtures/demo-site/about/index.html",
     ["aeo", "--file", "{root}/scripts/fixtures/demo-site/about/index.html"],
     None,
     "local file, no network"),
    ("schema",
     "omnirank schema validate docs/site/index.html",
     ["schema", "validate", "{root}/docs/site/index.html"],
     None,
     "local file, no network"),
    ("geo",
     "omnirank geo https://trailhead.example/ --out public",
     ["geo", f"{DEMO_BASE}/", "--out", "public"],
     (DEMO_SITE, DEMO_BASE),
     "scripts/fixtures/demo-site served by an in-process mock transport (no network)"),
    ("doctor",
     "omnirank doctor --offline",
     ["doctor", "--offline", "--root", "."],
     None,
     "empty directory, credential variables unset, HOME shown as ~; no network"),
    ("dogfood",
     "omnirank sweep https://bemoshiur.github.io/OmniRank/ --out .omnirank/site-sweep.json",
     ["sweep", f"{DOCS_BASE}/", "--out", ".omnirank/site-sweep.json"],
     (DOCS_SITE, DOCS_BASE),
     "this repo's docs/site served by an in-process mock transport (no network; "
     "the public site is not deployed)"),
]


def render_all() -> dict[str, str]:
    results = {}
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        _scratch_site(work)
        for name, shown, argv, served, note in CAPTURES:
            argv = [a.replace("{root}", str(ROOT)) for a in argv]
            transport = _mock_transport(*served) if served else None
            code, text = _run(argv, transport, work)
            text = text.replace(str(work / "home"), "~")
            for prefix in (str(work.resolve()), str(work)):  # longest first
                text = text.replace(prefix + "/", "")
            text = JOURNAL_ID.sub("<journal-id>", text)
            text = text.replace(str(ROOT) + "/", "").replace(str(work) + "/", "")
            text = text.replace(str(ROOT), ".").replace(str(work), ".")
            header = f"$ {shown}\n# capture: {note}; exit {code}\n"
            results[f"{name}.txt"] = header + text.rstrip("\n") + "\n"
        shutil.rmtree(work / ".omnirank", ignore_errors=True)
    return results


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true",
                    help="write nothing; exit 1 if a committed capture differs")
    args = ap.parse_args(argv)
    results = render_all()
    stale = []
    for name, text in results.items():
        path = OUT / name
        if args.check:
            if not path.is_file() or path.read_text(encoding="utf-8") != text:
                stale.append(name)
            continue
        OUT.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {path.relative_to(ROOT)}")
    for name in stale:
        print(f"out of date: {name}", file=sys.stderr)
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())
