"""Regenerate the machine-generated parts of docs/site, deterministically.

    python scripts/build-site.py            # rewrite the generated parts
    python scripts/build-site.py --check    # exit 1 and list files that are out of date

Generated parts (everything else in docs/site is hand-written):

* the JSON-LD block of every page (between the ``omnirank:jsonld`` markers), produced by
  running OmniRank's own ``omnirank schema generate`` on the page source (the page with
  that block removed, so the output never depends on itself) with ``site.config.json``
  and the records in ``jsonld-plan.json``;
* ``sitemap.xml`` from the pages' canonical URLs;
* ``llms.txt``, ``llms-full.txt`` and ``facts.json`` through ``omnirank.geo_artifacts``,
  with the build date pinned to ``asOf`` in the plan so the output never depends on the
  clock, and ``llms.txt`` marked ``[experimental]`` (not a ranking or citation lever).

No network is used.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "py"))

from bs4 import BeautifulSoup
from omnirank.cli import main as omnirank_main
from omnirank.config import load_config
from omnirank.geo_artifacts import (
    Page,
    build_facts,
    build_llms_full,
    build_llms_txt,
)

DEFAULT_SITE = ROOT / "docs" / "site"
BLOCK = re.compile(
    r"<!-- omnirank:jsonld:start -->.*?<!-- omnirank:jsonld:end -->", re.DOTALL)
EMPTY_BLOCK = "<!-- omnirank:jsonld:start -->\n<!-- omnirank:jsonld:end -->"
EXPERIMENTAL_NOTE = (
    "> [experimental] A developer and agent convenience. "
    "This file is not a ranking or citation lever; see evidence-and-limits.html.")
# llms.txt / llms-full.txt are [experimental] and not a ranking or citation lever.
GENERATED_STATIC = ("sitemap.xml", "llms.txt", "llms-full.txt", "facts.json")


class BuildError(Exception):
    pass


def _plan(site: Path) -> dict:
    return json.loads((site / "jsonld-plan.json").read_text(encoding="utf-8"))


def managed_files(site: Path) -> list[str]:
    """Relative names of every file this script generates or rewrites."""
    return [*_plan(site)["pageOrder"], *GENERATED_STATIC]


def _generate(type_: str, source_html: str, config: Path, data: dict | None) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "page.html"
        src.write_text(source_html, encoding="utf-8")
        argv = ["schema", "generate", type_, "--file", str(src), "--config", str(config),
                "--json"]
        if data is not None:
            data_path = Path(tmp) / "data.json"
            data_path.write_text(json.dumps(data), encoding="utf-8")
            argv += ["--data", str(data_path)]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = omnirank_main(argv)
        if code != 0:
            raise BuildError(f"schema generate {type_} failed (exit {code}): "
                             f"{out.getvalue()[-400:]}{err.getvalue()[-400:]}")
        return json.loads(out.getvalue())


def _match_root_url(node, root: str):
    """The generator strips the trailing slash from ``site.url`` (and the config cannot
    keep it), but the root page's canonical URL, and the sitemap, carry it. A ``url``
    equal to the slash-less root is rewritten to the canonical form so structured data and
    canonical agree. Only that exact value changes."""
    if isinstance(node, dict):
        return {k: (root + "/" if k == "url" and v == root else _match_root_url(v, root))
                for k, v in node.items()}
    if isinstance(node, list):
        return [_match_root_url(v, root) for v in node]
    return node


def _script(jsonld: dict) -> str:
    body = json.dumps(jsonld, indent=2, ensure_ascii=False).replace("<", "\\u003c")
    return f'<script type="application/ld+json">\n{body}\n</script>'


def normalise_root_urls(node, root: str):
    """The generator strips the trailing slash of ``site.url``, but a project site's root is
    served (and canonicalised) with one: ``/OmniRank`` redirects to ``/OmniRank/``. Rewrite
    only ``url`` values that equal the bare root so the JSON-LD agrees with the canonical
    link. No value is added or invented; every other string is left alone."""
    if isinstance(node, dict):
        return {k: (root + "/" if k == "url" and v == root else normalise_root_urls(v, root))
                for k, v in node.items()}
    if isinstance(node, list):
        return [normalise_root_urls(v, root) for v in node]
    return node


def render_page(site: Path, name: str, plan: dict) -> str:
    text = (site / name).read_text(encoding="utf-8")
    if not BLOCK.search(text):
        raise BuildError(f"{name} has no omnirank:jsonld markers")
    source = BLOCK.sub(lambda _m: EMPTY_BLOCK, text)
    scripts = []
    root = load_config(site / "site.config.json").site_url
    for entry in plan["pages"][name]:
        data = plan[entry["data"]] if entry.get("data") else None
        result = _generate(entry["type"], source, site / "site.config.json", data)
        scripts.append(_script(_match_root_url(result["jsonld"], root)))
    block = "<!-- omnirank:jsonld:start -->\n" + "\n".join(scripts) + \
        "\n<!-- omnirank:jsonld:end -->"
    return BLOCK.sub(lambda _m: block, source)


def _canonical(site: Path, name: str) -> str:
    soup = BeautifulSoup((site / name).read_text(encoding="utf-8"), "lxml")
    link = soup.find("link", rel="canonical")
    if not link or not link.get("href"):
        raise BuildError(f"{name} has no canonical link")
    return link["href"]


def render_sitemap(site: Path, plan: dict) -> str:
    urls = [_canonical(site, n) for n in plan["pageOrder"]]
    rows = "\n".join(f"  <url><loc>{u}</loc></url>" for u in urls)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            f"{rows}\n</urlset>\n")


def _pages(site: Path, plan: dict, selector: str) -> list[Page]:
    pages = []
    for name in plan["pageOrder"]:
        soup = BeautifulSoup((site / name).read_text(encoding="utf-8"), "lxml")
        meta = soup.find("meta", attrs={"name": "description"})
        title = soup.find("title")
        block = soup.select_one(selector)
        pages.append(Page(
            url=_canonical(site, name),
            title=title.get_text(" ", strip=True) if title else "",
            description=(meta.get("content") or "").strip() if meta else "",
            answer=block.get_text(" ", strip=True) if block else ""))
    return pages


def _mark_experimental(text: str) -> str:
    head, _, rest = text.partition("\n")
    return f"{head}\n\n{EXPERIMENTAL_NOTE}\n{rest}"


def render_geo(site: Path, plan: dict) -> dict[str, str]:
    config = load_config(site / "site.config.json")
    pages = _pages(site, plan, plan.get("answerSelector", ".answer-block"))
    facts = build_facts(config)
    facts["generatedAt"] = f"{plan['asOf']}T00:00:00Z"
    # [experimental] llms.txt / llms-full.txt: not a ranking or citation lever (note added)
    return {
        "llms.txt": _mark_experimental(build_llms_txt(config, pages)) + "\n",
        "llms-full.txt": _mark_experimental(build_llms_full(config, pages)) + "\n",
        "facts.json": json.dumps(facts, indent=2, ensure_ascii=False) + "\n",
    }


def render_all(site: Path) -> dict[str, str]:
    plan = _plan(site)
    out = {name: render_page(site, name, plan) for name in plan["pageOrder"]}
    # sitemap and llms files are derived from the pages' hand-written head, which the
    # JSON-LD block does not touch, so they can be computed from the files as they are
    out["sitemap.xml"] = render_sitemap(site, plan)
    out.update(render_geo(site, plan))
    return out


def check(site: Path = DEFAULT_SITE) -> list[str]:
    """Names of generated files whose committed content differs from a fresh render."""
    stale = []
    for name, expected in render_all(site).items():
        path = site / name
        if not path.is_file() or path.read_text(encoding="utf-8") != expected:
            stale.append(name)
    return sorted(stale)


def build(site: Path = DEFAULT_SITE) -> list[str]:
    """Write every generated file; return the names that changed."""
    changed = []
    for name, expected in render_all(site).items():
        path = site / name
        if not path.is_file() or path.read_text(encoding="utf-8") != expected:
            path.write_text(expected, encoding="utf-8", newline="\n")
            changed.append(name)
    return sorted(changed)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--site", type=Path, default=DEFAULT_SITE)
    ap.add_argument("--check", action="store_true",
                    help="write nothing; exit 1 if any generated file is out of date")
    args = ap.parse_args(argv)
    try:
        if args.check:
            stale = check(args.site)
            for name in stale:
                print(f"out of date: {name}", file=sys.stderr)
            return 1 if stale else 0
        for name in build(args.site):
            print(f"wrote {name}")
        return 0
    except BuildError as exc:
        print(f"build-site: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
