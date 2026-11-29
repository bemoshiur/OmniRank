"""AI-product / app pack (spec section 9). Read-only: reads a project directory, writes nothing.

Everything in the SoftwareApplication markup comes from a file in the project (package.json,
pyproject.toml, README.md, pricing.json) and is recorded with that file as its source; what
the files do not say is left out and listed as a gap. Docs-site, agent-discovery, trust and
crawler checks report what the files show; "cannot be checked offline" is a result, not a
pass. See docs/ai-product-pack.md.
"""
from __future__ import annotations

import json
import math
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from .. import robots as robots_mod
from ..schema.catalog import generate_catalog
from ..schema.gate import Fact
from ..schema.validate import validate
from . import crawlers
from .frontmatter import split
from .mdscan import is_hidden_attrs, prose_lines
from .miniyaml import parse as yaml_parse
from .model import ADVICE, ERROR, WARNING, PackError, PackFinding

SKIP_DIRS = {"node_modules", ".git", ".omnirank", "dist", "build", "out", "_site", ".next",
             ".astro", ".nuxt", "vendor", "venv", ".venv", "__pycache__", "target", "coverage",
             ".tox", ".mypy_cache", ".pytest_cache"}
DOCS_DIRS = ("docs", "doc", "documentation", "website/docs")
STATIC_DIRS = ("public", "static", "website/static")
DOC_SUFFIXES = {".md", ".mdx", ".html", ".htm"}
MAX_FILE_BYTES = 2_000_000
MAX_JSON_BYTES = 1_000_000
OPENAPI_HEAD_LINES = 20_000
MAX_FILES = 20_000
MAX_DEPTH = 8
ALIAS_DIRS = {"latest", "stable", "current"}
TRADEOFF_WORDS = ("tradeoff", "trade-off", "limitation", "when not", "drawback", "downside",
                  "cons", "weakness")
AI_DEPS = {"openai", "@anthropic-ai/sdk", "anthropic", "langchain", "@langchain/core",
           "langchain-core", "llama-index", "llama_index", "ollama", "@google/generative-ai",
           "google-generativeai", "google-genai", "cohere", "cohere-ai", "transformers",
           "torch", "@mistralai/mistralai", "mistralai", "litellm"}
FEATURE_HEADINGS = {"features", "key features", "highlights"}
MARKUP_CHARS = set("`*_[]<>")
README_NAMES = ("readme.md", "readme.markdown", "readme.mdx", "readme")


@dataclass
class ProductReport:
    root: str
    findings: list[PackFinding] = field(default_factory=list)
    schema: dict = field(default_factory=dict)
    discovery: dict = field(default_factory=dict)
    trust: dict = field(default_factory=dict)
    pages: dict = field(default_factory=dict)
    crawlers: dict = field(default_factory=dict)
    snippet: str | None = None
    llms_preview: str | None = None
    llms_preview_notice: str | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "root": self.root, "writes": False,
            "findings": [f.to_dict() for f in self.findings],
            "schema": self.schema, "discovery": self.discovery, "trust": self.trust,
            "pages": self.pages, "crawlers": self.crawlers, "robotsSnippet": self.snippet,
            "llmsPreview": self.llms_preview, "llmsPreviewNotice": self.llms_preview_notice,
            "notes": self.notes,
        }


class _Run:
    def __init__(self, root: Path):
        self.root = root
        self.rep = ProductReport(str(root))
        self.files: list[Path] = []
        self.deps: set[str] = set()
        self.version: str | None = None
        self.homepage: str | None = None
        self.name: str | None = None
        self.license: tuple[str, str] | None = None

    def add(self, id_, severity, message, evidence, path=None, line=None):
        self.rep.findings.append(PackFinding(id_, severity, message, evidence, path, line))

    def note(self, text):
        self.rep.notes.append(text)

    def inside(self, p: Path) -> bool:
        """True when p, symlinks resolved, is still under the project root."""
        try:
            return p.resolve().is_relative_to(self.root.resolve())
        except (OSError, RuntimeError, ValueError):
            return False

    def rel(self, p: Path) -> str:
        return p.relative_to(self.root).as_posix()

    # -- file helpers
    def scan(self):
        count = 0
        for dirpath, dirnames, filenames in os.walk(self.root, followlinks=False):
            depth = len(Path(dirpath).relative_to(self.root).parts)
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS
                                 and (not d.startswith(".") or d == ".well-known")
                                 and depth < MAX_DEPTH)
            for name in sorted(filenames):
                count += 1
                if count > MAX_FILES:
                    self.note(f"scan stopped after {MAX_FILES} files")
                    return
                p = Path(dirpath) / name
                if not p.is_symlink():
                    self.files.append(p)

    def find(self, names: set[str], dirs: tuple[str, ...] = ("",), *, exact_dir=True) -> Path | None:
        wanted = {n.lower() for n in names}
        for d in dirs:
            base = self.root / d if d else self.root
            for p in self.files:
                if p.parent == base and p.name.lower() in wanted:
                    return p
        return None

    def read_text(self, p: Path, limit=MAX_FILE_BYTES) -> str | None:
        try:
            if p.stat().st_size > limit:
                self.note(f"{self.rel(p)} is larger than {limit} bytes and was not read")
                return None
            return p.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            self.note(f"{self.rel(p)} could not be read as UTF-8 text")
            return None

    def read_json(self, p: Path):
        text = self.read_text(p, MAX_JSON_BYTES)
        if text is None:
            raise ValueError("unreadable or too large")
        try:
            return json.loads(text)
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"not valid JSON ({exc.__class__.__name__})") from exc


# --- manifests -> records ----------------------------------------------------------------------


def _fact(value, where):
    return Fact(value, where)


def _http(url) -> bool:
    if not isinstance(url, str) or len(url) > 2000:
        return False
    parts = urlsplit(url.strip())
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def _read_package_json(run: _Run) -> tuple[dict, dict]:
    p = run.find({"package.json"})
    if p is None:
        return {}, {}
    rel = run.rel(p)
    try:
        data = run.read_json(p)
    except ValueError as exc:
        run.add("product.manifest.unreadable", WARNING, f"{rel}: {exc}", "[guideline]", rel)
        return {}, {}
    if not isinstance(data, dict):
        run.add("product.manifest.unreadable", WARNING,
                f"{rel}: the top level must be a JSON object", "[guideline]", rel)
        return {}, {}
    rec: dict = {}
    for key, prop in (("name", "name"), ("description", "description"),
                      ("version", "softwareVersion")):
        v = data.get(key)
        if v is None:
            continue
        if not isinstance(v, str):
            run.add("product.manifest.unreadable", WARNING,
                    f"{rel}: field {key!r} must be a string", "[guideline]", rel)
            continue
        if v.strip():
            rec[prop] = _fact(v.strip(), f"input:{p.name}:{key}")
    hp = data.get("homepage")
    if _http(hp):
        rec["url"] = _fact(hp.strip(), f"input:{p.name}:homepage")
    for dep_key in ("dependencies", "peerDependencies", "optionalDependencies"):
        deps = data.get(dep_key)
        if isinstance(deps, dict):
            run.deps |= {k.lower() for k in deps if isinstance(k, str)}
    extra = {"license": data.get("license") if isinstance(data.get("license"), str) else None,
             "file": rel}
    return rec, extra


def _read_pyproject(run: _Run) -> tuple[dict, dict]:
    p = run.find({"pyproject.toml"})
    if p is None:
        return {}, {}
    rel = run.rel(p)
    text = run.read_text(p, MAX_JSON_BYTES)
    if text is None:
        run.add("product.manifest.unreadable", WARNING, f"{rel}: unreadable or too large",
                "[guideline]", rel)
        return {}, {}
    try:
        data = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, RecursionError, ValueError) as exc:
        run.add("product.manifest.unreadable", WARNING,
                f"{rel}: not valid TOML ({exc.__class__.__name__})", "[guideline]", rel)
        return {}, {}
    proj = data.get("project")
    if not isinstance(proj, dict):
        if isinstance(data.get("tool", {}), dict) and "poetry" in data.get("tool", {}):
            run.note(f"{rel}: only PEP 621 [project] metadata is read; [tool.poetry] is not")
        return {}, {}
    rec: dict = {}
    gaps: list[dict] = []
    for key, prop in (("name", "name"), ("description", "description"),
                      ("version", "softwareVersion")):
        v = proj.get(key)
        if isinstance(v, str) and v.strip():
            rec[prop] = _fact(v.strip(), f"input:{p.name}:project.{key}")
    dynamic = proj.get("dynamic")
    if isinstance(dynamic, list) and "version" in dynamic and "softwareVersion" not in rec:
        gaps.append({"property": "SoftwareApplication.softwareVersion", "required": False,
                     "reason": f"{rel} declares the version as dynamic, so no static version "
                               "exists in the file"})
    urls = proj.get("urls")
    if isinstance(urls, dict):
        for k, v in urls.items():
            if isinstance(k, str) and k.lower() in ("homepage", "home") and _http(v):
                rec["url"] = _fact(v.strip(), f"input:{p.name}:project.urls.{k}")
                break
    cls = proj.get("classifiers")
    if isinstance(cls, list):
        oses = []
        for c in cls:
            if isinstance(c, str) and c.startswith("Operating System :: "):
                last = c.split("::")[-1].strip()
                if last and last != "OS Independent" and last not in oses:
                    oses.append(last)
        if oses:
            rec["operatingSystem"] = _fact(", ".join(oses), f"input:{p.name}:project.classifiers")
    deps = proj.get("dependencies")
    if isinstance(deps, list):
        for d in deps:
            if isinstance(d, str):
                name = re.split(r"[<>=!~;\[ (@]", d.strip(), maxsplit=1)[0].lower()
                if name:
                    run.deps.add(name)
    lic = proj.get("license")
    if isinstance(lic, dict):
        lic = lic.get("text")
    return rec, {"license": lic if isinstance(lic, str) else None, "gaps": gaps, "file": rel}


def _readme(run: _Run) -> tuple[dict, list[str], int]:
    p = run.find(set(README_NAMES))
    if p is None:
        return {}, [], 0
    text = run.read_text(p)
    if text is None:
        return {}, [], 0
    lines, _ = prose_lines(text)
    rec: dict = {}
    for ln in lines:
        s = ln.text.strip()
        if s.startswith("# ") and not s.startswith("##"):
            title = s[2:].strip().rstrip("#").strip()
            if title and not (MARKUP_CHARS & set(title)):
                rec["name"] = _fact(title, f"input:{p.name}:h1")
            break
    items, skipped, in_features, level = [], 0, False, 0
    for ln in lines:
        s = ln.text.strip()
        if s.startswith("#"):
            hashes = len(s) - len(s.lstrip("#"))
            heading = s[hashes:].strip().casefold()
            if in_features and hashes <= level:
                break
            if heading in FEATURE_HEADINGS and hashes >= 2:
                in_features, level = True, hashes
            continue
        if in_features and s[:2] in ("- ", "* ") and len(items) + skipped < 60:
            item = s[2:].strip()
            if not item or len(item) > 200 or (MARKUP_CHARS & set(item)):
                skipped += 1
            else:
                items.append(item)
    if items:
        rec["featureList"] = _fact(items, f"input:{p.name}:features")
    return rec, items, skipped


def _pricing(run: _Run):
    p = run.find({"pricing.json"}, ("", "docs", "public", "data", "static"))
    if p is None:
        run.add("product.pricing.none", ADVICE,
                "no machine-readable pricing file (pricing.json) found, so no Offer is written; "
                "if pricing lives on a web page, validate that page's own JSON-LD instead",
                "[guideline]")
        return None, []
    rel = run.rel(p)
    try:
        data = run.read_json(p)
    except ValueError as exc:
        run.add("product.pricing.unreadable", WARNING, f"{rel}: {exc}", "[guideline]", rel)
        return None, []
    plans = data.get("plans") if isinstance(data, dict) else data
    if not isinstance(plans, list):
        run.add("product.pricing.unreadable", WARNING,
                f"{rel}: expected a 'plans' list of {{name, price, currency}}", "[guideline]", rel)
        return None, []
    offers: list[dict] = []
    gaps: list[dict] = []
    no_price: list[str] = []
    period = False
    for i, plan in enumerate(plans[:200]):
        if not isinstance(plan, dict):
            continue
        name = plan.get("name") if isinstance(plan.get("name"), str) else f"plan #{i + 1}"
        price = plan.get("price")
        period = period or bool(plan.get("period") or plan.get("billingPeriod"))
        if price is None:
            no_price.append(name)
            gaps.append({"property": f"SoftwareApplication.offers[{i}]", "required": False,
                         "reason": f"plan {name!r} has no numeric price in {rel}; no Offer "
                                   "was written for it"})
            continue
        if isinstance(price, bool) or not isinstance(price, (int, float)) \
                or not math.isfinite(price) or price < 0:
            run.add("product.pricing.price-format", WARNING,
                    f"{rel}: plan {name!r} price {str(price)[:20]!r} is not a non-negative "
                    "number; no Offer was written for it (strings like '29' or '$29' are not "
                    "guessed)", "[guideline]", rel)
            continue
        cur = plan.get("currency", plan.get("priceCurrency"))
        if not (isinstance(cur, str) and len(cur) == 3 and cur.isascii() and cur.isupper()
                and cur.isalpha()):
            run.add("product.pricing.currency-missing", WARNING,
                    f"{rel}: plan {name!r} has no ISO 4217 currency code (such as USD); no "
                    "Offer was written for it", "[guideline]", rel)
            continue
        offers.append({"price": _fact(price, f"input:{p.name}:plans[{i}].price"),
                       "priceCurrency": _fact(cur, f"input:{p.name}:plans[{i}].currency")})
    if no_price:
        run.add("product.pricing.plan-without-price", ADVICE,
                f"{rel}: plan(s) without a machine-readable price: {', '.join(no_price)}; "
                "they are left out of the markup (a 'contact sales' plan is fine, but it "
                "cannot be an Offer)", "[guideline]", rel)
    return ({"offers": offers} if offers else None), gaps + ([{"period": True}] if period else [])


def _schema(run: _Run) -> None:
    pkg_rec, pkg_extra = _read_package_json(run)
    py_rec, py_extra = _read_pyproject(run)
    readme_rec, _items, skipped = _readme(run)
    pricing_rec, pricing_gaps = _pricing(run)
    if skipped:
        run.note(f"{skipped} feature list item(s) in README.md were skipped because they contain "
                 "markup; items are used verbatim or not at all")
    manifest_present = bool(pkg_rec or py_rec)
    pv, yv = pkg_rec.get("softwareVersion"), py_rec.get("softwareVersion")
    if pv and yv and pv.value != yv.value:
        run.add("product.manifest.version-conflict", WARNING,
                f"{pkg_extra.get('file')} says version {pv.value} but {py_extra.get('file')} "
                f"says {yv.value}; package.json is used, but the two should agree",
                "[guideline]")
    merged = {**{k: v for k, v in py_rec.items()}, **pkg_rec}
    run.license = next((x.get("license") and (x["license"], x["file"])
                        for x in (pkg_extra, py_extra) if x.get("license")), None)
    run.version = (merged.get("softwareVersion").value if merged.get("softwareVersion") else None)
    run.homepage = merged["url"].value if "url" in merged else None
    run.name = (merged.get("name") or readme_rec.get("name") or Fact(None, "")).value
    if not manifest_present and not (pkg_extra or py_extra):
        run.add("product.manifest.none", WARNING,
                "no package.json or pyproject.toml with usable fields; SoftwareApplication "
                "markup is not generated (the README alone is not treated as a manifest)",
                "[guideline]")
        run.rep.schema = {"jsonld": {"@context": "https://schema.org", "@graph": []},
                          "omitted": [], "sources": {}, "notes": [], "type": "SoftwareApplication",
                          "validation": None}
        return
    offers_rec = [{k: v for k, v in o.items()} for o in (pricing_rec or {}).get("offers", [])]
    records = [pkg_rec, py_rec, {k: v for k, v in readme_rec.items()
                                 if k in ("name", "featureList")}]
    if offers_rec:
        records.append({"offers": offers_rec})
    result = generate_catalog("SoftwareApplication", {}, records=tuple(records))
    omitted = [g.to_dict() for g in result.omitted]
    extra = []
    for src in (pkg_extra, py_extra):
        lic = src.get("license")
        if lic:
            omitted = [g for g in omitted if not g["property"].endswith(".license")]
            extra.append({"property": "SoftwareApplication.license", "required": False,
                          "reason": f"{src.get('file')} license is {lic!r}; schema.org license "
                                    "expects a URL and OmniRank does not turn identifiers "
                                    "into URLs"})
            break
    extra += py_extra.get("gaps", [])
    extra += [g for g in pricing_gaps if "property" in g]
    notes = list(result.notes)
    if any(g.get("period") for g in pricing_gaps):
        notes.append("billing period (month/year) is not representable in the generator's "
                     "Offer; the offers above carry price and currency only")
    notes.append("rich-result eligibility is not claimed: see validation.notEligible. Markup "
                 "without real ratings or reviews is valid but not eligible, and those are "
                 "never invented")
    jsonld = result.jsonld
    report = validate(jsonld) if jsonld.get("@graph") else None
    run.rep.schema = {
        "type": "SoftwareApplication", "jsonld": jsonld, "omitted": omitted + extra,
        "sources": result.sources, "notes": notes, "evidence": result.evidence,
        "validation": report.to_dict() if report else None,
    }


# --- docs-site health -----------------------------------------------------------------------------


def _version_key(name: str) -> tuple[int, ...] | None:
    s = name.lower()
    for pre in ("version-", "v"):
        if s.startswith(pre):
            s = s[len(pre):]
            break
    parts = s.split(".")
    if not 1 <= len(parts) <= 3 or not all(p.isdigit() or p == "x" for p in parts):
        return None
    if not any(p.isdigit() for p in parts):
        return None
    return tuple(int(p) if p.isdigit() else 0 for p in parts)


def _doc_roots(run: _Run) -> list[Path]:
    return [run.root / d for d in DOCS_DIRS
            if (run.root / d).is_dir() and run.inside(run.root / d)]


def _fence_blocks(text: str):
    """(opening line number, info string, content lines) per fenced block, plus unclosed line."""
    blocks, fence, start, info, buf = [], "", 0, "", []
    unclosed = None
    for no, raw in enumerate(text.split("\n"), 1):
        line = raw.rstrip("\r")
        stripped = line.lstrip(" ")
        indent_ok = len(line) - len(stripped) <= 3
        if not fence:
            if indent_ok and stripped.startswith(("```", "~~~")):
                mark = stripped[0] * (len(stripped) - len(stripped.lstrip(stripped[0])))
                if stripped[0] == "`" and "`" in stripped[len(mark):]:
                    continue
                fence, start, info, buf = mark, no, stripped[len(mark):].strip(), []
        else:
            if indent_ok and stripped.startswith(fence[0] * len(fence)) \
                    and not stripped.strip(fence[0]):
                blocks.append((start, info, buf))
                fence = ""
            else:
                buf.append(line)
    if fence:
        unclosed = start
    return blocks, unclosed


def _docs(run: _Run) -> None:
    roots = _doc_roots(run)
    if not roots:
        run.note("no docs directory (docs/, doc/, documentation/) found; docs-site health "
                 "checks were not run")
        return
    doc_files = [p for p in run.files if p.suffix.lower() in DOC_SUFFIXES
                 and any(p.is_relative_to(r) for r in roots)][:3000]
    # versioned docs
    for root in roots:
        children = [c for c in sorted(root.iterdir())
                    if c.is_dir() and c.name not in SKIP_DIRS and run.inside(c)]
        versions = {c.name: _version_key(c.name) for c in children}
        versioned = {n: k for n, k in versions.items() if k is not None}
        alias = [c for c in children if c.name.lower() in ALIAS_DIRS]
        unversioned_pages = any(p.parent == root and p.suffix.lower() in DOC_SUFFIXES
                                for p in doc_files) or any(
            c for c in children if c.name not in versioned and c not in alias
            and any(p.is_relative_to(c) for p in doc_files))
        if len(versioned) >= 2:
            if not alias and not unversioned_pages:
                run.add("product.docs.no-stable-url", WARNING,
                        f"{run.rel(root)} has only versioned directories "
                        f"({', '.join(sorted(versioned))}) and no latest/stable alias or "
                        "unversioned pages; every URL changes with the next release, so links "
                        "and citations to them go stale", "[guideline]", run.rel(root))
            newest = max(versioned, key=lambda n: versioned[n])
            for p in doc_files:
                if p.suffix.lower() not in (".html", ".htm"):
                    continue
                for vname in versioned:
                    vdir = root / vname
                    if vname == newest or not p.is_relative_to(vdir):
                        continue
                    _versioned_canonical(run, p, vdir, root / newest)
    # code blocks
    for p in doc_files:
        rel = run.rel(p)
        suffix = p.suffix.lower()
        text = run.read_text(p)
        if text is None:
            continue
        if suffix in (".html", ".htm"):
            _html_code(run, text, rel)
        else:
            blocks, unclosed = _fence_blocks(text)
            if unclosed:
                run.add("product.docs.unclosed-fence", ERROR,
                        "a code fence is opened here and never closed, so everything after it "
                        "renders as code", "[guideline]", rel, unclosed)
            for start, info, buf in blocks:
                body = [b for b in buf if b.strip()]
                if body and all(b.lstrip().startswith("$ ") for b in body):
                    run.add("product.docs.prompt-in-code", ADVICE,
                            "every line of this code block starts with '$ '; copying it pastes "
                            "the prompt into the reader's shell", "[guideline]", rel, start)


def _soup(text: str) -> BeautifulSoup:
    return BeautifulSoup(text, "html.parser")


MAX_ANCESTORS = 60
_HIDDEN_TAGS = {"script", "style", "template", "noscript", "head"}


def _tag_visible(tag) -> bool:
    """Visible to a reader, looking at no more than MAX_ANCESTORS ancestors; deeper
    nesting is treated as hostile and skipped (never as evidence)."""
    el = tag
    for _ in range(MAX_ANCESTORS):
        if el is None or el.name == "[document]":
            return True
        if el.name in _HIDDEN_TAGS or is_hidden_attrs(
                {k: (" ".join(v) if isinstance(v, list) else v) for k, v in el.attrs.items()}):
            return False
        el = el.parent
    return False


def _canonical(soup: BeautifulSoup) -> str | None:
    for t in soup.find_all("link"):
        if "canonical" in [r.lower() for r in (t.get("rel") or [])] and t.get("href"):
            return t["href"].strip()
    return None


def _versioned_canonical(run: _Run, page: Path, vdir: Path, newest: Path) -> None:
    text = run.read_text(page)
    if text is None:
        return
    rel = run.rel(page)
    canon = _canonical(_soup(text))
    if canon is None:
        run.add("product.docs.versioned-no-canonical", WARNING,
                "an older docs version with no canonical link: it competes with the current "
                "version for the same searches", "[guideline]", rel)
        return
    cpath = urlsplit(canon).path
    self_suffix = "/" + "/".join(Path(rel).parts)
    twin = newest / page.relative_to(vdir)
    if (cpath == self_suffix or cpath.rstrip("/") == self_suffix.rsplit("/index.html", 1)[0]
            or cpath.endswith(self_suffix)) and twin.exists():
        run.add("product.docs.versioned-self-canonical", ADVICE,
                f"canonical points at this old version although {run.rel(twin)} exists; point "
                "it at the current page only if the content is the same, and leave it if the "
                "old version should stay findable", "[guideline]", rel)


def _html_code(run: _Run, text: str, rel: str) -> None:
    soup = _soup(text)
    for pre in soup.find_all("pre")[:5000]:
        if _tag_visible(pre) and pre.find("code") is None:
            run.add("product.docs.pre-without-code", WARNING,
                    "<pre> without a <code> child: assistive tech and copy buttons treat "
                    "<pre><code> as the code-block pattern", "[guideline]", rel, pre.sourceline)
    for p in soup.find_all("p")[:20000]:
        if _tag_visible(p) and "```" in p.get_text():
            run.add("product.docs.fenced-in-html", WARNING,
                    "markdown code fences appear as text in a paragraph: the code block was "
                    "not rendered", "[guideline]", rel, p.sourceline)
    for code in soup.find_all("code")[:20000]:
        if code.find_parent("pre") is None and _tag_visible(code) \
                and "\n" in code.get_text().strip():
            run.add("product.docs.multiline-inline-code", WARNING,
                    "multi-line text inside an inline <code>; use <pre><code> for blocks",
                    "[guideline]", rel, code.sourceline)


def _changelog(run: _Run) -> None:
    cand = None
    bases = [run.root] + _doc_roots(run)
    for p in sorted(run.files):
        stem = p.stem.lower()
        if p.parent in bases and p.suffix.lower() in (".md", ".mdx", ".rst", ".txt", ".html") \
                and stem.startswith(("changelog", "changes", "release-notes", "releases",
                                     "history")):
            cand = p
            break
    if cand is None:
        run.add("product.changelog.missing", WARNING,
                "no changelog file (CHANGELOG.md, docs/changelog.*, releases) found; readers "
                "and agents have nowhere to see what changed between versions", "[guideline]")
        return
    run.rep.discovery["changelog"] = run.rel(cand)
    text = run.read_text(cand)
    if text is None or not run.version:
        return
    v = re.escape(run.version)
    if not re.search(rf"(?<![\w.]){'v?'}{v}(?![\w.]*\d)", text[:MAX_FILE_BYTES]):
        run.add("product.changelog.version-missing", WARNING,
                f"the manifest version {run.version} does not appear in {run.rel(cand)}; the "
                "released version and the changelog disagree", "[guideline]", run.rel(cand))


def _llms(run: _Run, preview: bool) -> None:
    # [experimental] llms.txt is a developer convenience, not a ranking or citation lever.
    found = run.find({"llms.txt"}, ("", "public", "static", "docs", "website/static"))
    full = run.find({"llms-full.txt"}, ("", "public", "static", "docs", "website/static"))
    if found is None:
        run.add("product.llms.none", ADVICE,
                "no llms.txt. It is optional: llms.txt is a developer convenience for tools "
                "that read docs, with no evidence that it affects rankings or AI citations, "
                "so skip it unless you want an agent-readable index", "[experimental]")
    else:
        text = run.read_text(found) or ""
        first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
        if not first.startswith("# "):
            # [experimental] llms.txt: not a ranking or citation lever
            run.add("product.llms.no-title", ADVICE,
                    "llms.txt does not start with a '# Title' line, the shape its proposal "
                    "describes (a developer convenience, not a ranking lever)",
                    "[experimental]", run.rel(found), 1)
    run.rep.discovery["llms"] = {"llms_txt": run.rel(found) if found else None,
                                 "llms_full_txt": run.rel(full) if full else None,
                                 "evidence": "[experimental]"}
    if not preview:
        return
    if not run.homepage or not run.name:
        # [experimental] llms.txt preview: not a ranking or citation lever
        run.note("llms.txt preview needs a name and a homepage URL in the manifest; none was "
                 "found, so no preview was built")
        return
    from ..config import Config
    from ..geo_artifacts import Page, build_llms_txt

    pages = []
    for root in _doc_roots(run):
        for p in sorted(run.files):
            if p.suffix.lower() in (".md", ".mdx") and p.is_relative_to(root) and len(pages) < 200:
                t = run.read_text(p)
                if t is None:
                    continue
                fm = split(t)
                title = fm.data.get("title") if isinstance(fm.data.get("title"), str) else None
                desc = fm.data.get("description") if isinstance(fm.data.get("description"), str) else ""
                if not title:
                    lines, _ = prose_lines(fm.body)
                    title = next((ln.text[2:].strip() for ln in lines
                                  if ln.text.startswith("# ")), p.stem)
                pages.append(Page(run.rel(p), title, desc or "", ""))
    config = Config({"site": {"name": run.name, "url": run.homepage.rstrip("/"),
                              "entityType": "SoftwareApplication"}})
    text = build_llms_txt(config, pages, include_licence=False)
    lic_file = run.find({"license", "license.md", "license.txt", "licence", "licence.md"})
    if run.license or lic_file:
        bits = []
        if run.license:
            bits.append(f"the project manifest ({run.license[1]}) declares license: "
                        f"{run.license[0]}")
        if lic_file:
            bits.append(f"a {run.rel(lic_file)} file is in the repository")
        joined = "; ".join(bits)
        text += "\n## License\n\n" + joined[0].upper() + joined[1:] + ". This line only " \
            "repeats those files; it is not a grant for the documentation.\n"
    else:
        run.add("product.llms.preview-no-licence", ADVICE,
                "no license field in the manifest and no LICENSE file, so the llms.txt preview "
                "states no licence; OmniRank does not invent one", "[experimental]")
    run.rep.llms_preview = text
    run.rep.llms_preview_notice = (
        "[experimental] Preview only; nothing was written. llms.txt is a developer "
        "convenience, not a ranking or citation lever. Link targets are repository paths, not "
        "URLs: replace them with your published URLs. No licence statement is written beyond "
        "quoting the manifest or LICENSE file.")


# --- agent discovery ----------------------------------------------------------------------------------


def _discovery(run: _Run) -> None:
    d = run.rep.discovery
    agents = run.find({"agents.md"})
    d["agents_md"] = run.rel(agents) if agents else None
    if agents is None:
        run.add("product.agents.no-agents-md", ADVICE,
                "no AGENTS.md at the repository root; it is a community convention that gives "
                "coding agents build and test instructions, with no effect on search",
                "[experimental]")
    # OpenAPI
    spec = run.find({f"{n}.{e}" for n in ("openapi", "swagger") for e in ("json", "yaml", "yml")},
                    ("", "docs", "public", "static", ".well-known", "api", "spec", "website/static"))
    d["openapi"] = None
    if spec is not None:
        rel = run.rel(spec)
        data = None
        truncated = False
        text = run.read_text(spec, 20_000_000)
        if text is not None:
            if spec.suffix.lower() == ".json":
                try:
                    data = json.loads(text)
                except (ValueError, RecursionError):
                    data = None
            else:
                lines = text.splitlines()
                head = lines[:OPENAPI_HEAD_LINES]
                data, _ = yaml_parse(head, only_top_keys={"openapi", "swagger", "info"})
                truncated = len(lines) > OPENAPI_HEAD_LINES
        info = data.get("info") if isinstance(data, dict) else None
        ver = (data or {}).get("openapi", (data or {}).get("swagger")) if isinstance(data, dict) else None
        title = info.get("title") if isinstance(info, dict) else None
        iver = info.get("version") if isinstance(info, dict) else None
        complete = ver is not None and isinstance(title, str) and iver is not None
        if not complete and truncated:
            run.note(f"{rel} is too large to validate fully (only its first "
                     f"{OPENAPI_HEAD_LINES} lines were read and they lack the version or "
                     "info.title/info.version); it was not judged invalid")
        elif not complete:
            run.add("product.openapi.invalid", WARNING,
                    f"{rel} is not a usable OpenAPI description: it needs an 'openapi' (or "
                    "'swagger') version and info.title and info.version", "[guideline]", rel)
        else:
            d["openapi"] = {"path": rel, "title": title, "version": str(iver),
                            "spec_version": str(ver)}
        parts = Path(rel).parts
        if parts[0] not in ("public", "static", "website") and ".well-known" not in parts:
            run.add("product.openapi.not-served", ADVICE,
                    f"{rel} is in the repository, but OmniRank cannot check offline that it is "
                    "served at a stable public URL; confirm that agents and tools can fetch it",
                    "[guideline]", rel)
    # .well-known
    wk: dict = {"api-catalog": None, "other": []}
    for base in (run.root / ".well-known", run.root / "public" / ".well-known",
                 run.root / "static" / ".well-known"):
        if not base.is_dir() or not run.inside(base):
            continue
        for entry in sorted(base.iterdir()):
            if not run.inside(entry):
                run.note(f"{run.rel(entry)} points outside the project and was not read")
                continue
            low = entry.name.lower()
            if low == "api-catalog" and entry.is_file():
                wk["api-catalog"] = _api_catalog(run, entry)
            elif low == "api-catalog.json":
                run.add("product.well-known.api-catalog-nonstandard", ADVICE,
                        f"{run.rel(entry)}: RFC 9727 names the file /.well-known/api-catalog "
                        "with no .json suffix; this file is not validated as the standard "
                        "location", "[standard]", run.rel(entry))
                wk["other"].append(entry.name)
            else:
                wk["other"].append(entry.name)
    d["well_known"] = wk
    if wk["other"]:
        run.note("other /.well-known/ entries are listed but not validated (no standard is "
                 "checked for them here): " + ", ".join(wk["other"]))
    if wk["api-catalog"] is not None:
        run.note("the api-catalog media type (application/linkset+json with profile="
                 "\"https://www.rfc-editor.org/info/rfc9727\", per RFC 9727) is set by your "
                 "server and cannot be checked offline")
    if wk["api-catalog"] is None and d["openapi"]:
        run.add("product.well-known.no-api-catalog", ADVICE,
                "an OpenAPI description exists but there is no /.well-known/api-catalog; "
                "RFC 9727 defines that location for publishing API descriptions (optional)",
                "[standard]")
    # MCP
    mcp = run.find({"server.json", "mcp.json"}, ("", ".well-known", "public/.well-known"))
    readme = run.find(set(README_NAMES))
    mentions = False
    if readme is not None:
        rt = run.read_text(readme) or ""
        low = rt[:500_000]
        mentions = bool(re.search(r"\bMCP\b", low)) or "model context protocol" in low.casefold()
    d["mcp"] = {"manifest": run.rel(mcp) if mcp else None, "readme_mentions": mentions}
    if mcp is not None:
        try:
            md = run.read_json(mcp)
        except ValueError:
            md = None
        mv = md.get("version") if isinstance(md, dict) else None
        if isinstance(mv, str) and run.version and mv != run.version:
            run.add("product.mcp.version-mismatch", WARNING,
                    f"{run.rel(mcp)} says version {mv} but the package manifest says "
                    f"{run.version}", "[guideline]", run.rel(mcp))
        run.note(f"{run.rel(mcp)} is listed as the MCP manifest; its contents are not validated "
                 "against a schema offline")
    elif mentions:
        run.add("product.mcp.no-manifest", ADVICE,
                "the README mentions MCP but no server.json / mcp.json manifest was found",
                "[experimental]")


def _api_catalog(run: _Run, path: Path) -> dict:
    rel = run.rel(path)
    out = {"path": rel, "valid": False}

    def bad(msg):
        run.add("product.well-known.api-catalog-invalid", ERROR, f"{rel}: {msg}", "[standard]", rel)

    try:
        data = run.read_json(path)
    except ValueError as exc:
        bad(f"api-catalog is not valid JSON ({exc})")
        return out
    ls = data.get("linkset") if isinstance(data, dict) else None
    if not isinstance(ls, list) or not ls:
        bad("expected a non-empty 'linkset' array (application/linkset+json, RFC 9727)")
        return out
    for i, item in enumerate(ls[:200]):
        if not isinstance(item, dict) or not _http(item.get("anchor")):
            bad(f"linkset entry {i} has no absolute 'anchor' URL")
            return out
        # RFC 9727 examples use service-desc/service-doc/service-meta/status, "item" (an
        # anchor listing its APIs) and "api-catalog" (nested catalogs); other relations
        # are allowed, so any relation whose value is a list of link objects is checked.
        rels = [k for k, v in item.items() if k != "anchor" and isinstance(v, list)]
        if not rels:
            bad(f"linkset entry {i} has no link relations (service-desc, service-doc, "
                "service-meta, status, item, ...)")
            return out
        for r in rels:
            for link in item[r]:
                if not isinstance(link, dict) or not isinstance(link.get("href"), str):
                    bad(f"a {r} link in entry {i} has no 'href'")
                    return out
    out["valid"] = True
    out["entries"] = len(ls)
    out["note"] = "link targets are not fetched"
    return out


# --- trust pages and comparison pages -----------------------------------------------------------------


def _trust(run: _Run) -> None:
    docs = [p for p in run.files if p.suffix.lower() in (".md", ".mdx", ".html", ".htm", ".rst", ".txt")
            and len(p.relative_to(run.root).parts) <= 4]

    def first(pred):
        for p in sorted(docs):
            if pred(p.stem.lower()):
                return run.rel(p)
        return None

    trust = {
        "security": first(lambda s: "security" in s),
        "privacy": first(lambda s: "privacy" in s),
        "terms": first(lambda s: s.startswith(("terms", "tos"))),
        "status": first(lambda s: s.startswith("status")),
        "model_disclosure": first(lambda s: any(k in s for k in (
            "model", "ai-disclosure", "ai-use", "data-handling", "subprocessor",
            "responsible-ai", "transparency"))),
    }
    if trust["status"] is None:
        readme = run.find(set(README_NAMES))
        if readme is not None and re.search(r"https?://status\.[A-Za-z0-9.-]{1,100}",
                                            (run.read_text(readme) or "")[:500_000]):
            trust["status"] = run.rel(readme)
    run.rep.trust = trust
    if trust["security"] is None:
        run.add("product.trust.security-missing", ADVICE,
                "no security page or SECURITY.md (how to report vulnerabilities)", "[guideline]")
    if trust["privacy"] is None:
        run.add("product.trust.privacy-missing", ADVICE,
                "no privacy or data-handling page found", "[guideline]")
    if trust["status"] is None:
        run.add("product.trust.status-missing", ADVICE,
                "no status page found or linked (status pages are usually hosted outside the "
                "repository, so link yours from the README or docs)", "[guideline]")
    ai = sorted(run.deps & AI_DEPS)
    run.rep.trust["ai_dependencies"] = ai
    if ai and trust["model_disclosure"] is None:
        run.add("product.trust.model-disclosure-missing", ADVICE,
                f"the project depends on {', '.join(ai)} but no page discloses which models or "
                "providers power it and where user data goes", "[guideline]")


def _pages(run: _Run) -> None:
    cats = {"comparison": [], "integration": [], "use_case": []}
    for p in sorted(run.files):
        if p.suffix.lower() not in DOC_SUFFIXES or len(p.relative_to(run.root).parts) > 5:
            continue
        s = p.stem.lower()
        if "-vs-" in s or s.startswith("vs-") or s.endswith("-vs") or "alternative" in s \
                or "compar" in s:
            cats["comparison"].append(run.rel(p))
        elif "integration" in s:
            cats["integration"].append(run.rel(p))
        elif "use-case" in s or "usecase" in s:
            cats["use_case"].append(run.rel(p))
    run.rep.pages = cats
    for rel in cats["comparison"]:
        text = run.read_text(run.root / rel, 400_000)
        if text is None:
            continue
        if rel.lower().endswith((".html", ".htm")):
            heads = [h.get_text(" ", strip=True) for h in _soup(text).find_all(["h1", "h2", "h3", "h4"])]
        else:
            lines, _ = prose_lines(split(text).body)
            heads = [ln.text.strip().lstrip("#").strip() for ln in lines if ln.text.lstrip().startswith("#")]
        if not any(w in h.casefold() for h in heads for w in TRADEOFF_WORDS):
            run.add("product.pages.comparison-no-tradeoffs", ADVICE,
                    "comparison page with no limitations / trade-offs heading; an honest "
                    "comparison says where the alternative is better", "[guideline]", rel)
    if not any(cats.values()):
        run.add("product.pages.none", ADVICE,
                "no comparison, integration or use-case pages found; they are optional, and "
                "should be written only from facts you can support", "[guideline]")


# --- crawlers -----------------------------------------------------------------------------------------------


def _crawlers(run: _Run, choices: dict[str, str]) -> None:
    p = run.find({"robots.txt"}, ("", "public", "static", "website/static"))
    text = run.read_text(p, 500_000) if p else None
    if p is None:
        run.note("no robots.txt in the project; it may be generated at build time (a framework "
                 "route or plugin), so the crawler state below is not shown")
    run.rep.crawlers = crawlers.describe(text, run.rel(p) if p else None)
    if text is not None:
        verdict = robots_mod.disallowed_urls(text, ["https://probe.invalid/"], "Googlebot")
        if verdict.evaluated and verdict.disallowed:
            run.add("product.robots.blocks-everything", WARNING,
                    "robots.txt disallows the whole site to Googlebot (and so to any crawler "
                    "that follows the * group); search engines cannot crawl it. If that is not "
                    "intended, fix it before choosing anything about AI crawlers",
                    "[standard]", run.rel(p))
    run.rep.snippet = crawlers.render_snippet(choices, text)
    if choices:
        for cat in crawlers.CATEGORIES:
            if cat not in choices:
                run.note(f"no choice made for {cat!r}: no rule was written for it")


def run_product(root: str | Path, *, choices: dict | None = None,
                llms_preview: bool = False) -> ProductReport:
    root = Path(root)
    if not root.is_dir():
        raise PackError(f"--root {root} is not a directory")
    chosen = crawlers.validate_choices(choices)
    run = _Run(root)
    run.scan()
    _schema(run)
    _docs(run)
    _changelog(run)
    _llms(run, llms_preview)
    _discovery(run)
    _trust(run)
    _pages(run)
    _crawlers(run, chosen)
    run.rep.findings.sort(key=lambda f: (f.path or "", f.line or 0, f.id, f.message))
    return run.rep
