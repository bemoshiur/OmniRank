"""Packaging metadata and install-truth checks (no network, no build)."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import omnirank

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = tomllib.loads((ROOT / "scripts" / "py" / "pyproject.toml").read_text())
PROJECT = PYPROJECT["project"]
GIT_URL = "git+https://github.com/bemoshiur/OmniRank.git#subdirectory=scripts/py"


def test_versions_agree_across_sources():
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
    citation = (ROOT / "CITATION.cff").read_text()
    match = re.search(r"^version:\s*['\"]?([^\s'\"]+)", citation, re.MULTILINE)
    assert match, "CITATION.cff has no version line"
    versions = {
        "pyproject": PROJECT["version"],
        "__version__": omnirank.__version__,
        "plugin.json": plugin["version"],
        "CITATION.cff": match.group(1),
    }
    assert len(set(versions.values())) == 1, versions


def test_description_and_license():
    assert PROJECT["description"] == (
        "Open-source SEO, AEO and GEO CLI: sweep a site, preview fixes, "
        "generate llms.txt and facts.json."
    )
    assert PROJECT["license"] == {"text": "MIT"}


def test_readme_file_exists():
    readme = PROJECT["readme"]
    assert (ROOT / "scripts" / "py" / readme).is_file()


def test_keywords_and_classifiers():
    assert set(PROJECT["keywords"]) >= {
        "seo", "aeo", "geo", "schema-org", "json-ld", "llms-txt", "claude-code",
        "agent-skills", "structured-data", "technical-seo",
    }
    assert set(PROJECT["classifiers"]) >= {
        "Development Status :: 3 - Alpha",
        "Environment :: Console",
        "Intended Audience :: Developers",
        "License :: OSI Approved :: MIT License",
        "Programming Language :: Python :: 3.11",
        "Programming Language :: Python :: 3.12",
        "Programming Language :: Python :: 3.13",
        "Topic :: Internet :: WWW/HTTP :: Indexing/Search",
    }


def test_project_urls():
    urls = PROJECT["urls"]
    assert set(urls) >= {"Homepage", "Repository", "Issues", "Changelog"}
    for url in urls.values():
        assert url.startswith("https://github.com/bemoshiur/OmniRank")


def test_entry_point():
    assert PYPROJECT["project"]["scripts"]["omnirank"] == "omnirank.cli:main"


def test_install_docs_are_truthful():
    for name in ("README.md", "docs/getting-started.md"):
        text = (ROOT / name).read_text()
        assert f'pip install "{GIT_URL}"' in text, name
        assert f'uvx --from "{GIT_URL}" omnirank sweep https://example.com' in text, name
        assert "PyPI: not published yet" in text, name
        assert "uvx omnirank " not in text, name
