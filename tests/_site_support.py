"""Helpers for the Pages-site tests: load scripts by path, serve docs/site in-process.

No socket is opened: an httpx MockTransport answers every request from the files on disk,
which is what lets `omnirank sweep` score the site with no network and no server.
"""
from __future__ import annotations

import importlib.util
import mimetypes
import sys
from pathlib import Path
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "docs" / "site"


def load_script(rel: str, name: str):
    path = ROOT / rel
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def make_handler(site_dir: Path, base: str):
    """Serve ``site_dir`` under ``base``. http:// answers with a redirect to https://,
    standing in for the HTTPS enforcement GitHub Pages offers (UNVERIFIED for this repo)."""
    base = base.rstrip("/")
    parts = urlsplit(base)
    prefix = parts.path

    def handler(request: httpx.Request) -> httpx.Response:
        url = request.url
        if url.host != parts.hostname:
            return httpx.Response(404, text="not this site")
        if url.scheme == "http":
            return httpx.Response(301, headers={"location": str(url).replace("http://", "https://", 1)})
        path = url.path
        if not path.startswith(prefix):
            return httpx.Response(404, text="not found")
        rel = path[len(prefix):].lstrip("/") or "index.html"
        target = (site_dir / rel).resolve()
        if not target.is_relative_to(site_dir.resolve()) or not target.is_file():
            return httpx.Response(404, text="not found")
        ctype = mimetypes.guess_type(rel)[0] or "application/octet-stream"
        return httpx.Response(200, content=target.read_bytes(), headers={"content-type": ctype})

    return handler


def sweep_site(site_dir: Path):
    from omnirank.audit import audit_site
    from omnirank.config import load_config
    from omnirank.fetch import USER_AGENT

    config = load_config(site_dir / "site.config.json")
    transport = httpx.MockTransport(make_handler(site_dir, config.site_url))
    with httpx.Client(transport=transport, follow_redirects=False,
                      headers={"User-Agent": USER_AGENT}) as client:
        return audit_site(config, client)
