"""Every mention of llms.txt / llms-full.txt must say it is `[experimental]` (an agent /
developer-convenience interface, not a ranking or citation lever).

Every paragraph (blank-line block; +-10 lines in code) that mentions the files must contain
`[experimental]` and, for file names, "not a ranking or citation lever", and must not pitch
citation or rank (see BANNED). Dated plans/research notes, tests, fixtures, licence text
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


FILE_MENTION = re.compile(r"llms(?:-full)?\.txt", re.IGNORECASE)
LEVER = "not a ranking or citation lever"
# Phrases that pitch llms.txt / facts.json as a way to be cited or ranked. A paragraph that
# mentions the files may not use them, except where it is explicitly rejecting the claim.
BANNED = ("evidence-backed", "can cite", "citable", "to cite", "increase citations",
          "increases citations", "boost", "rank higher", "cited by ai")
REJECTING = "unproven"
CODE_SUFFIXES = {".py", ".ts"}
CODE_WINDOW = 10


def _paragraphs(lines: list[str]) -> list[tuple[int, int]]:
    """Blank-line separated blocks as (first, last) line indexes."""
    out, start = [], None
    for i, ln in enumerate(lines + [""]):
        if ln.strip() and start is None:
            start = i
        elif not ln.strip() and start is not None:
            out.append((start, i - 1))
            start = None
    merged: list[tuple[int, int]] = []
    for blk in out:        # a heading belongs to the paragraph under it
        if merged and all(ln.startswith("#") for ln in lines[merged[-1][0]:merged[-1][1] + 1]
                          if ln.strip()):
            merged[-1] = (merged[-1][0], blk[1])
        else:
            merged.append(blk)
    return merged


def _norm(lines: list[str]) -> str:
    return re.sub(r"\s+", " ", " ".join(lines)).lower()


def violations(root_files: list[str], read=lambda p: (ROOT / p).read_text("utf-8")) -> list[str]:
    bad = []
    for rel in root_files:
        if rel.startswith(EXEMPT_PREFIXES) or rel in EXEMPT_FILES:
            continue
        suffix = Path(rel).suffix
        if suffix not in TEXT_SUFFIXES:
            continue
        lines = read(rel).splitlines()
        if suffix in CODE_SUFFIXES:
            blocks = [(max(0, i - CODE_WINDOW), min(len(lines) - 1, i + CODE_WINDOW))
                      for i, ln in enumerate(lines) if MENTION.search(ln)]
        else:
            blocks = _paragraphs(lines)
        for lo, hi in blocks:
            chunk = lines[lo:hi + 1]
            if not any(MENTION.search(ln) for ln in chunk):
                continue
            first = next(lo + k for k, ln in enumerate(chunk) if MENTION.search(ln))
            label = f"{rel}:{first + 1}: {lines[first].strip()[:80]}"
            text = _norm(chunk).replace("how to cite", "")   # the licence block's own heading
            if QUALIFIER not in text:
                bad.append(f"{label}  [missing {QUALIFIER}]")
            if any(FILE_MENTION.search(ln) for ln in chunk) and LEVER not in text:
                bad.append(f"{label}  [missing '{LEVER}']")
            hit = [b for b in BANNED if b in text]
            if hit and REJECTING not in text:
                bad.append(f"{label}  [pitches citation/rank: {hit}]")
    return sorted(set(bad))


def test_every_llms_mention_in_docs_gates_skills_and_readmes_is_qualified():
    bad = violations(tracked_and_new())
    assert not bad, "llms.txt mentioned without [experimental]:\n" + "\n".join(bad)


def test_the_wording_check_is_not_vacuous():
    files = tracked_and_new()
    assert "README.md" in files and "scripts/py/omnirank/gates/geo.py" in files
    good = "[experimental] llms.txt is not a ranking or citation lever.\n"
    assert violations(["README.md"], read=lambda p: "We generate llms.txt for you.\n")
    assert not violations(["README.md"], read=lambda p: good)
    assert violations(["README.md"], read=lambda p: "[experimental] llms.txt note\n")   # no lever text
    # a qualifier in another paragraph does not count
    assert violations(["README.md"], read=lambda p: "llms.txt\n\n" + good)
    # the qualifier may wrap across lines inside one paragraph
    assert not violations(["README.md"], read=lambda p: "[experimental] llms.txt is not a\nranking or citation lever.\n")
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


OLD_WORDING = [
    "so the page becomes machine-readable ground truth an AI engine can cite directly. llms.txt",
    ("Publishing llms.txt grants an explicit citation licence, which removes a real barrier; "
     "it is a low-cost, evidence-backed bet. [experimental] not a ranking or citation lever"),
    "Make a site citable: generate llms.txt [experimental], not a ranking or citation lever.",
    "llms.txt will boost your visibility. [experimental] not a ranking or citation lever",
    "llms.txt lets you rank higher. [experimental] not a ranking or citation lever",
]


def test_the_old_citation_pitch_is_caught():
    for text in OLD_WORDING:
        assert violations(["README.md"], read=lambda p, t=text: t + "\n"), text
    rejecting = "Unproven: llms.txt causes engines to cite you. [experimental] not a ranking or citation lever."
    assert not violations(["README.md"], read=lambda p: rejecting + "\n")


@respx.mock
def test_only_the_llms_findings_are_optional_wording():
    _mock(llms=404, full=404)
    respx.get("https://x.example/facts.json").mock(return_value=httpx.Response(404))
    by = {f.id: f for f in geo.run(make_client(), "https://x.example")}
    assert by["geo.llms.missing"].fix.startswith("Optional:")
    assert not by["geo.facts.missing"].fix.startswith("Optional")
