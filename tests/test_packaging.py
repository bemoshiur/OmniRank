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
    # v0.5.0 is on PyPI: the docs lead with `pip install omnirank` and keep the git install
    # as the way to try unreleased code. They must not still claim it is unpublished.
    for name in ("README.md", "docs/getting-started.md"):
        text = (ROOT / name).read_text()
        assert "pip install omnirank" in text, name
        assert "uvx omnirank sweep https://example.com" in text, name
        assert f'pip install "{GIT_URL}"' in text, name
        assert "PyPI: not published yet" not in text, name
        assert "not on PyPI yet" not in text, name


def test_packaged_config_schema_matches_root_copy():
    packaged = ROOT / "scripts" / "py" / "omnirank" / "schemas" / "omnirank.config.schema.json"
    root = ROOT / "schemas" / "omnirank.config.schema.json"
    assert packaged.read_bytes() == root.read_bytes()


def test_config_schema_is_read_from_inside_the_package():
    from omnirank import config

    pkg_dir = Path(omnirank.__file__).resolve().parent
    assert pkg_dir in Path(str(config.SCHEMA_RESOURCE)).resolve().parents
    assert config.SCHEMA_RESOURCE.is_file()


def test_package_data_includes_schemas():
    data = PYPROJECT["tool"]["setuptools"]["package-data"]["omnirank"]
    assert "schemas/*.json" in data


def test_config_loads_without_root_schemas_dir(tmp_path, monkeypatch):
    from omnirank import config

    root_schema = ROOT / "schemas" / "omnirank.config.schema.json"
    real_read = Path.read_text

    def guarded(self, *a, **k):
        assert self.resolve() != root_schema.resolve(), "root schemas/ consulted"
        return real_read(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", guarded)
    cfg = tmp_path / "c.json"
    cfg.write_text("{}")
    try:
        config.load_config(cfg)
    except config.ConfigError as exc:
        assert "failed validation" in str(exc)
