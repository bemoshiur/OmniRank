"""Every mention of llms.txt / llms-full.txt must say it is `[experimental]` (an agent /
developer-convenience interface, not a ranking or citation lever).

A mention passes when the literal `[experimental]` appears within WINDOW lines of it (same
paragraph, table or string block). Dated plans/research notes, tests, fixtures, licence text
and packaging metadata are exempt (listed below, with the reason).
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import httpx
import respx
from omnirank.fetch import make_client
from omnirank.gates import geo

ROOT = Path(__file__).resolve().parents[1]
MENTION = re.compile(r"llms(?:-full)?\.txt|llms-txt|llms-full", re.IGNORECASE)
QUALIFIER = "[experimental]"
WINDOW = 6

EXEMPT_PREFIXES = (
    "docs/superpowers/",      # dated plans: history, not guidance
    "docs/research/",         # dated research notes
    "tests/", "scripts/fixtures/", "scripts/node/src/generate.test.ts",
    ".claude/", ".codex/", ".gemini/", ".github/skills/", ".agents/",   # mirrors of skills/
    "CLAUDE.md", "GEMINI.md",                                           # mirrors of AGENTS.md
)
EXEMPT_FILES = {
    "LICENSE-CONTENT": "legal text naming the files it covers",
    "CITATION.cff": "citation metadata keywords",
    "scripts/py/pyproject.toml": "package metadata (description pinned by test_packaging)",
    ".claude-plugin/plugin.json": "plugin metadata keywords",
    "scripts/setup-repo.sh": "GitHub topic list",
    "scripts/py/omnirank/registry.py": "gate/finding id identifiers, not prose",
    "scripts/py/omnirank/schemas/omnirank.config.schema.json": "gate-name enum",
    "schemas/omnirank.config.schema.json": "gate-name enum",
}
TEXT_SUFFIXES = {".md", ".py", ".ts", ".json", ".txt", ".yml", ".yaml", ".toml"}


def tracked_and_new() -> list[str]:
    out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"],
                         cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [p for p in out.splitlines() if (ROOT / p).is_file()]


def violations(root_files: list[str], read=lambda p: (ROOT / p).read_text("utf-8")) -> list[str]:
    bad = []
    for rel in root_files:
        if rel.startswith(EXEMPT_PREFIXES) or rel in EXEMPT_FILES:
            continue
        if Path(rel).suffix not in TEXT_SUFFIXES:
            continue
        lines = read(rel).splitlines()
        for i, line in enumerate(lines):
            if not MENTION.search(line):
                continue
            lo, hi = max(0, i - WINDOW), min(len(lines), i + WINDOW + 1)
            if not any(QUALIFIER in ln for ln in lines[lo:hi]):
                bad.append(f"{rel}:{i + 1}: {line.strip()[:90]}")
    return bad


def test_every_llms_mention_in_docs_gates_skills_and_readmes_is_qualified():
    bad = violations(tracked_and_new())
    assert not bad, "llms.txt mentioned without [experimental]:\n" + "\n".join(bad)


def test_the_wording_check_is_not_vacuous():
    files = tracked_and_new()
    assert "README.md" in files and "scripts/py/omnirank/gates/geo.py" in files
    assert violations(["README.md"], read=lambda p: "We generate llms.txt for you.\n")
    assert not violations(["README.md"], read=lambda p: "[experimental] llms.txt note\n")
    # a qualifier far away does not count
    far = "llms.txt\n" + "x\n" * 20 + "[experimental]\n"
    assert violations(["README.md"], read=lambda p: far)
    mentions = sum(1 for f in files if Path(f).suffix in TEXT_SUFFIXES
                   and not f.startswith(EXEMPT_PREFIXES) and f not in EXEMPT_FILES
                   and MENTION.search((ROOT / f).read_text("utf-8")))
    assert mentions >= 20


def _mock(llms=404, full=404, robots="User-agent: *\nAllow: /\n"):
    respx.get("https://x.example/llms.txt").mock(return_value=httpx.Response(llms, text="# X"))
    respx.get("https://x.example/llms-full.txt").mock(
        return_value=httpx.Response(full if full != 403 else 403, text="x"))
    respx.get("https://x.example/facts.json").mock(return_value=httpx.Response(200, text="{}"))
    respx.get("https://x.example/robots.txt").mock(return_value=httpx.Response(200, text=robots))


@respx.mock
def test_gate_output_for_llms_is_experimental_info_and_never_costs_rank():
    _mock(llms=404, full=403)
    fs = [f for f in geo.run(make_client(), "https://x.example") if "llms" in f.id
          or f.id == "geo.citation-licence.missing"]
    assert {f.id for f in fs} == {"geo.llms.missing", "geo.llms-full.forbidden"}
    for f in fs:
        assert f.severity == "info" and QUALIFIER in f.fix
        low = (f.observed + f.expected + f.fix).lower()
        assert "not a ranking or citation lever" in low
        for phrase in ("lose rank", "cost rank", "visibility", "hurt", "penal"):
            assert phrase not in low


@respx.mock
def test_missing_llms_files_do_not_change_the_score():
    from omnirank.report import Report
    _mock()
    r = Report(site="x", kind="audit")
    r.layers_run.add("geo")
    r.extend(geo.run(make_client(), "https://x.example"))
    assert r.score()["geo"] == 100


@respx.mock
def test_citation_licence_finding_is_info_and_experimental():
    _mock(llms=200)
    respx.get("https://x.example/llms.txt").mock(
        return_value=httpx.Response(200, text="# X\nplain"))
    f = next(f for f in geo.run(make_client(), "https://x.example")
             if f.id == "geo.citation-licence.missing")
    assert f.severity == "info" and QUALIFIER in f.fix
