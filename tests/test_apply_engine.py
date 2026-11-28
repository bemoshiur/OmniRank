"""`omnirank apply` / `omnirank undo`: the first code path that writes user files.

Every guarantee here is demonstrated on a real tmp_path project tree (a real
git repository where git matters), never asserted from the code's shape:

- dry-run writes nothing, byte for byte, across the whole tree;
- write + undo round-trips byte for byte (CRLF and Bengali UTF-8 included);
- a second `apply --write` is a no-op (no diff, no write, no new journal);
- symlink escape, `.env`, key files, lockfiles and dirty files are refused;
- a hash mismatch on ANY file aborts the whole write before anything changes,
  and a failure part-way through the commit phase rolls back what was written;
- the journal records what was written and undo refuses when the user edited
  the file since (unless --force);
- `--only` is respected and an unknown id is a usage error.

The audit itself is mocked (`omnirank.cli.audit_site`) -- no network.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
from omnirank import cli
from omnirank.apply import engine, journal, patch
from omnirank.fixes.base import FixOutcome, unified_diff
from omnirank.locator import Location
from omnirank.report import Finding, Report

from tests._patch import git_apply

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

SITE = "https://x.example"

PAGE = """<!doctype html>
<html lang="en">
  <head>
    <title>Home</title>
  </head>
  <body><h1>Home</h1></body>
</html>
"""

BENGALI_CRLF = (
    "<!doctype html>\r\n"
    '<html lang="bn">\r\n'
    "  <head>\r\n"
    "    <title>বাংলা শিরোনাম — পরীক্ষা</title>\r\n"
    '    <meta name="description" content="এটি একটি পরীক্ষামূলক পাতা।">\r\n'
    "  </head>\r\n"
    "  <body><h1>স্বাগতম</h1></body>\r\n"
    "</html>\r\n"
)

WITH_CANONICAL = PAGE.replace(
    "    <title>Home</title>\n",
    '    <title>Home</title>\n    <link rel="canonical" href="https://x.example/">\n')

NO_CONTEXT_PAGE = """<!doctype html>
<html lang="en">
  <head>
    <title>B</title>
    <link rel="canonical" href="https://x.example/b">
    <script type="application/ld+json">
{
  "@type": "Organization",
  "name": "X"
}
    </script>
  </head>
  <body><h1>B</h1></body>
</html>
"""


# --- helpers -----------------------------------------------------------------


def finding(url: str = f"{SITE}/", fid: str = "seo.canonical.missing",
            observed: str = "no rel=canonical") -> Finding:
    return Finding(id=fid, severity="error", layer="seo", url=url, gate="canonical",
                   observed=observed, expected="x", fix="x")


def git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
         "-c", "commit.gpgsign=false", *args],
        cwd=root, capture_output=True, check=True)


def git_repo(root: Path, files: dict[str, str | bytes]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(body, bytes):
            path.write_bytes(body)
        else:
            with path.open("w", encoding="utf-8", newline="") as handle:
                handle.write(body)
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "init")
    return root


def snapshot(root: Path) -> dict[str, bytes]:
    """Every file under root (outside .git), with its bytes."""
    out = {}
    for path in sorted(root.rglob("*")):
        if ".git" in path.relative_to(root).parts:
            continue
        if path.is_file() or path.is_symlink():
            out[str(path.relative_to(root))] = (
                b"<symlink>" if path.is_symlink() else path.read_bytes())
    return out


def candidate(root: Path, rel: str, find: Finding | None = None,
              confidence: str = "exact") -> engine.Candidate:
    """A real candidate: the real generator run against the real file."""
    find = find or finding()
    return engine.make_candidate(
        find, Location(path=rel, line=1, confidence=confidence), root=root,
        routes_served=1, findings=[find], allow_inferred=confidence == "inferred")


def forged(root: Path, rel: str, before: bytes, after: bytes) -> engine.Candidate:
    """A candidate carrying a diff no generator would make -- for proving the
    engine's OWN refusals do not depend on the generators declining first."""
    diff = unified_diff(rel, before.decode(), after.decode())
    find = finding()
    outcome = FixOutcome(finding_id=find.id, url=find.url, fix_tier="mechanical",
                         applicability="safe", path=rel, diff=diff, reason=None)
    return engine.Candidate(finding=find, location=Location(path=rel, confidence="exact"),
                            outcome=outcome, snapshot=before, stable=True)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def mock_audit(monkeypatch, findings: list[Finding]) -> None:
    def fake(config):
        report = Report(site=SITE, kind="audit")
        report.extend(findings)
        return report
    monkeypatch.setattr(cli, "audit_site", fake)


def run(argv: list[str], capsys) -> tuple[int, str, str]:
    code = cli.main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


# --- patch.py: strict, hash-checked application -------------------------------


def test_patch_applies_exactly_and_matches_git_apply(tmp_path):
    root = git_repo(tmp_path / "p", {"index.html": BENGALI_CRLF})
    made = candidate(root, "index.html")
    assert made.outcome.fixed, made.outcome.reason
    ours = patch.apply(BENGALI_CRLF, patch.parse(made.outcome.diff))
    theirs = git_apply_bytes(root, "index.html", made.outcome.diff)
    assert ours.encode("utf-8") == theirs


def git_apply_bytes(root: Path, rel: str, diff: str) -> bytes:
    result = git_apply(root, diff)
    assert result.returncode == 0, result.stderr
    data = (root / rel).read_bytes()
    git(root, "checkout", "--", rel)
    return data


def test_patch_refuses_when_context_does_not_match():
    diff = unified_diff("a.html", PAGE, PAGE.replace("</head>", "<x>\n</head>"))
    with pytest.raises(patch.PatchError):
        patch.apply(PAGE.replace("Home", "Changed"), patch.parse(diff))


def test_patch_handles_a_file_without_a_trailing_newline():
    before = PAGE.rstrip("\n")
    after = before.replace("<h1>Home</h1>", "<h1>Home!</h1>")
    assert patch.apply(before, patch.parse(unified_diff("a.html", before, after))) == after


def test_patch_reverse_restores_the_original():
    after = PAGE.replace("</head>", '<link rel="canonical" href="/">\n  </head>')
    forward = patch.parse(unified_diff("a.html", PAGE, after))
    backward = patch.parse(unified_diff("a.html", after, PAGE))
    assert patch.apply(patch.apply(PAGE, forward), backward) == PAGE


# --- path safety: refuse, never guess -----------------------------------------


@pytest.mark.parametrize("rel", [
    ".env", ".env.local", "config/production.env", "deploy/server.key",
    "certs/site.pem", "id_rsa", "package-lock.json", "yarn.lock",
    "pnpm-lock.yaml", "poetry.lock", "Cargo.lock", "go.sum",
])
def test_secrets_and_lockfiles_are_refused(tmp_path, rel):
    before = b"A=1\n"
    root = git_repo(tmp_path / "p", {rel: before})
    decision = engine.decide(root, [forged(root, rel, before, b"A=2\n")])
    assert decision.changes == []
    assert len(decision.skipped) == 1
    reason = decision.skipped[0].reason
    assert "refused" in reason and rel.rsplit("/", 1)[-1] in reason


def test_non_html_file_types_are_refused(tmp_path):
    root = git_repo(tmp_path / "p", {"app/page.tsx": "export default 1\n"})
    decision = engine.decide(root, [forged(root, "app/page.tsx", b"export default 1\n",
                                           b"export default 2\n")])
    assert decision.changes == []
    assert ".html" in decision.skipped[0].reason


def test_a_symlinked_file_pointing_outside_root_is_refused(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "real.html").write_text(PAGE)
    root = git_repo(tmp_path / "p", {"keep.txt": "x\n"})
    (root / "index.html").symlink_to(outside / "real.html")
    decision = engine.decide(root, [candidate(root, "index.html")])
    assert decision.changes == []
    assert "symlink" in decision.skipped[0].reason
    with pytest.raises(engine.ApplyAborted):
        engine.write(root, [_unchecked_change(root, "index.html")], site=SITE)
    assert (outside / "real.html").read_text() == PAGE


def _unchecked_change(root: Path, rel: str) -> engine.FileChange:
    """A FileChange that skipped decide(): write() must re-check on its own."""
    before = PAGE.encode()
    after = PAGE.replace("</head>", "<!-- x -->\n  </head>").encode()
    return engine.FileChange(path=rel, before=before, after=after,
                             fixes=(("seo.canonical.missing", f"{SITE}/"),))


def test_a_symlinked_directory_escaping_root_is_refused(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "index.html").write_text(PAGE)
    root = git_repo(tmp_path / "p", {"keep.txt": "x\n"})
    (root / "blog").symlink_to(outside, target_is_directory=True)
    decision = engine.decide(root, [candidate(root, "blog/index.html")])
    assert decision.changes == []
    assert "symlink" in decision.skipped[0].reason
    assert (outside / "index.html").read_text() == PAGE


def test_dotdot_paths_are_refused(tmp_path):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    (tmp_path / "evil.html").write_text(PAGE)
    decision = engine.decide(root, [forged(root, "../evil.html", PAGE.encode(),
                                           PAGE.replace("Home", "X").encode())])
    assert decision.changes == []
    assert "outside" in decision.skipped[0].reason


def test_a_dirty_file_is_refused_unless_forced(tmp_path):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    edited = PAGE.replace("<h1>Home</h1>", "<h1>Home (my draft)</h1>")
    (root / "index.html").write_text(edited)
    decision = engine.decide(root, [candidate(root, "index.html")])
    assert decision.changes == []
    assert "uncommitted" in decision.skipped[0].reason

    forced = engine.decide(root, [candidate(root, "index.html")], force=True)
    assert [c.path for c in forced.changes] == ["index.html"]


def test_an_untracked_file_counts_as_uncommitted_work(tmp_path):
    root = git_repo(tmp_path / "p", {"keep.txt": "x\n"})
    (root / "index.html").write_text(PAGE)
    decision = engine.decide(root, [candidate(root, "index.html")])
    assert decision.changes == []
    assert "uncommitted" in decision.skipped[0].reason


def test_a_non_git_project_refuses_write_unless_forced(tmp_path):
    root = tmp_path / "p"
    root.mkdir()
    (root / "index.html").write_text(PAGE)
    assert "not a git repository" in engine.preflight(root, force=False)
    assert engine.preflight(root, force=True) is None


def test_a_merge_in_progress_refuses_even_with_force(tmp_path):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    git_dir = root / ".git"
    (git_dir / "MERGE_HEAD").write_text("0" * 40 + "\n")
    assert "in progress" in engine.preflight(root, force=False)
    assert "in progress" in engine.preflight(root, force=True)


def test_locator_confidence_inferred_needs_allow_inferred(tmp_path):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    plain = engine.make_candidate(
        finding(), Location(path="index.html", confidence="inferred"), root=root,
        routes_served=1, findings=[finding()], allow_inferred=False)
    assert not plain.outcome.fixed
    assert "unsafe" in plain.outcome.reason
    assert engine.decide(root, [plain]).changes == []

    allowed = candidate(root, "index.html", confidence="inferred")
    assert allowed.outcome.fixed
    assert allowed.outcome.applicability == "unsafe", (
        "--allow-inferred lets the fix through; it must not relabel it safe")
    assert engine.decide(root, [allowed], allow_inferred=False).changes == []
    assert [c.path for c in engine.decide(root, [allowed], allow_inferred=True).changes] \
        == ["index.html"]


def test_allow_inferred_never_lifts_the_blast_radius_ceiling(tmp_path):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    made = engine.make_candidate(
        finding(), Location(path="index.html", confidence="inferred"), root=root,
        routes_served=None, findings=[finding()], allow_inferred=True)
    assert not made.outcome.fixed
    assert "display-only" in made.outcome.reason


# --- the write: atomic, journaled, reversible ---------------------------------


def test_write_then_undo_round_trips_byte_for_byte_crlf_bengali(tmp_path):
    root = git_repo(tmp_path / "p", {"index.html": BENGALI_CRLF})
    original = (root / "index.html").read_bytes()
    os.chmod(root / "index.html", 0o640)

    decision = engine.decide(root, [candidate(root, "index.html")])
    result = engine.write(root, decision.changes, site=SITE)
    written = (root / "index.html").read_bytes()

    assert written != original
    assert written == git_apply_bytes_from(original, decision.changes[0].diff, tmp_path)
    assert b"\r\n" in written and b"\n" not in written.replace(b"\r\n", b"")
    assert "বাংলা শিরোনাম — পরীক্ষা".encode() in written
    assert b'<link rel="canonical" href="https://x.example/">\r\n' in written
    assert stat.S_IMODE((root / "index.html").stat().st_mode) == 0o640

    engine.undo(root, result.journal_id)
    assert (root / "index.html").read_bytes() == original
    assert stat.S_IMODE((root / "index.html").stat().st_mode) == 0o640


def git_apply_bytes_from(before: bytes, diff: str, tmp_path: Path) -> bytes:
    """What real `git apply` makes of `diff` on a scratch copy of `before`."""
    scratch = tmp_path / "scratch"
    scratch.mkdir(exist_ok=True)
    (scratch / "index.html").write_bytes(before)
    result = git_apply(scratch, diff)
    assert result.returncode == 0, result.stderr
    return (scratch / "index.html").read_bytes()


def test_journal_records_files_hashes_mode_and_a_reverse_patch(tmp_path):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    before = (root / "index.html").read_bytes()
    decision = engine.decide(root, [candidate(root, "index.html")])
    result = engine.write(root, decision.changes, site=SITE)
    after = (root / "index.html").read_bytes()

    path = root / ".omnirank" / "journal" / f"{result.journal_id}.json"
    assert path == result.journal_path
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["id"] == result.journal_id
    assert data["status"] == "applied"
    assert data["site"] == SITE
    (entry,) = data["files"]
    assert entry["path"] == "index.html"
    assert entry["beforeSha256"] == sha(before)
    assert entry["afterSha256"] == sha(after)
    assert entry["mode"] == oct(stat.S_IMODE((root / "index.html").stat().st_mode))
    assert entry["fixes"] == [{"id": "seo.canonical.missing", "url": f"{SITE}/"}]
    assert entry["reversePatch"].startswith("--- a/index.html")
    assert patch.apply(after.decode(), patch.parse(entry["reversePatch"])) == before.decode()


def test_write_adds_omnirank_to_gitignore_once_and_touches_nothing_else(tmp_path):
    root = git_repo(tmp_path / "p", {"index.html": PAGE, ".gitignore": "node_modules/"})
    decision = engine.decide(root, [candidate(root, "index.html")])
    engine.write(root, decision.changes, site=SITE)
    assert (root / ".gitignore").read_text() == "node_modules/\n.omnirank/\n"
    status = git(root, "status", "--porcelain").stdout.decode()
    assert ".omnirank" not in status

    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "applied")
    (root / "about.html").write_text(PAGE)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "about")
    decision = engine.decide(root, [candidate(root, "about.html",
                                              finding(f"{SITE}/about"))])
    engine.write(root, decision.changes, site=SITE)
    assert (root / ".gitignore").read_text() == "node_modules/\n.omnirank/\n"


def test_a_hash_mismatch_on_one_file_aborts_every_file(tmp_path):
    root = git_repo(tmp_path / "p", {"a.html": PAGE, "b.html": PAGE})
    decision = engine.decide(root, [candidate(root, "a.html", finding(f"{SITE}/a")),
                                    candidate(root, "b.html", finding(f"{SITE}/b"))])
    assert [c.path for c in decision.changes] == ["a.html", "b.html"]

    (root / "b.html").write_text(PAGE.replace("Home", "Edited after the plan"))
    before = snapshot(root)
    with pytest.raises(engine.ApplyAborted) as exc:
        engine.write(root, decision.changes, site=SITE)
    assert "b.html" in str(exc.value)
    assert snapshot(root) == before, "nothing may be written, journal included"
    assert not (root / ".omnirank").exists()


def test_a_failure_while_committing_rolls_back_files_already_replaced(tmp_path, monkeypatch):
    root = git_repo(tmp_path / "p", {"a.html": PAGE, "b.html": PAGE})
    originals = {name: (root / name).read_bytes() for name in ("a.html", "b.html")}
    decision = engine.decide(root, [candidate(root, "a.html", finding(f"{SITE}/a")),
                                    candidate(root, "b.html", finding(f"{SITE}/b"))])

    real_replace = os.replace
    calls = {"n": 0}

    def flaky(src, dst):
        if str(dst).endswith("b.html"):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("disk full")
        return real_replace(src, dst)

    monkeypatch.setattr(engine.os, "replace", flaky)
    with pytest.raises(engine.ApplyAborted) as exc:
        engine.write(root, decision.changes, site=SITE)
    assert "rolled back" in str(exc.value)
    for name, data in originals.items():
        assert (root / name).read_bytes() == data
    leftovers = [p.name for p in root.iterdir() if p.name.startswith(".omnirank-")]
    assert leftovers == [], "temporary files must be cleaned up"
    (journal_file,) = (root / ".omnirank" / "journal").glob("*.json")
    assert json.loads(journal_file.read_text())["status"] == "rolled-back"
    assert not (root / ".gitignore").exists(), (
        ".gitignore is only edited after the files were written successfully")


def test_two_fixes_on_one_file_compose_when_they_do_not_overlap(tmp_path):
    page = NO_CONTEXT_PAGE.replace(
        '    <link rel="canonical" href="https://x.example/b">\n', "")
    page = page.replace("<body><h1>B</h1></body>",
                        "<body>\n" + "\n".join(f"<p>{i}</p>" for i in range(12))
                        + "\n<h1>B</h1></body>")
    page = page.replace("    <title>B</title>\n", "")
    page = page.replace("  </head>", "    <title>B</title>\n" + "".join(
        f"    <meta name=m{i}>\n" for i in range(8)) + "  </head>")
    root = git_repo(tmp_path / "p", {"b.html": page})
    url = f"{SITE}/b"
    findings = [finding(url),
                finding(url, "seo.schema.no-context", "Organization node without @context")]
    cands = [engine.make_candidate(f, Location(path="b.html", confidence="exact"),
                                   root=root, routes_served=1, findings=findings,
                                   allow_inferred=False) for f in findings]
    assert all(c.outcome.fixed for c in cands), [c.outcome.reason for c in cands]
    decision = engine.decide(root, cands)
    (change,) = decision.changes
    assert len(change.fixes) == 2
    text = change.after.decode()
    assert '"@context": "https://schema.org"' in text
    assert '<link rel="canonical" href="https://x.example/b">' in text


def test_overlapping_fixes_on_one_file_defer_the_second(tmp_path):
    root = git_repo(tmp_path / "p", {"b.html": NO_CONTEXT_PAGE.replace(
        '    <link rel="canonical" href="https://x.example/b">\n', "")})
    url = f"{SITE}/b"
    findings = [finding(url),
                finding(url, "seo.schema.no-context", "Organization node without @context")]
    cands = [engine.make_candidate(f, Location(path="b.html", confidence="exact"),
                                   root=root, routes_served=1, findings=findings,
                                   allow_inferred=False) for f in findings]
    decision = engine.decide(root, cands)
    (change,) = decision.changes
    assert len(change.fixes) == 1
    assert any("overlaps" in s.reason and "re-run" in s.reason for s in decision.skipped)


def test_a_file_changing_while_the_plan_is_computed_is_refused(tmp_path):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    made = candidate(root, "index.html")
    unstable = engine.Candidate(finding=made.finding, location=made.location,
                                outcome=made.outcome, snapshot=made.snapshot,
                                stable=False)
    decision = engine.decide(root, [unstable])
    assert decision.changes == []
    assert "changed while" in decision.skipped[0].reason


# --- undo -----------------------------------------------------------------------


def test_undo_refuses_when_the_file_was_edited_since_and_force_overrides(tmp_path):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    original = (root / "index.html").read_bytes()
    decision = engine.decide(root, [candidate(root, "index.html")])
    result = engine.write(root, decision.changes, site=SITE)

    edited = (root / "index.html").read_bytes() + b"<!-- my edit -->\n"
    (root / "index.html").write_bytes(edited)
    with pytest.raises(engine.UndoRefused) as exc:
        engine.undo(root, result.journal_id)
    assert "index.html" in str(exc.value) and "changed since" in str(exc.value)
    assert (root / "index.html").read_bytes() == edited

    engine.undo(root, result.journal_id, force=True)
    assert (root / "index.html").read_bytes() == original


def test_undo_last_picks_the_newest_applied_journal_and_refuses_twice(tmp_path):
    root = git_repo(tmp_path / "p", {"a.html": PAGE, "b.html": PAGE})
    first = engine.write(root, engine.decide(
        root, [candidate(root, "a.html", finding(f"{SITE}/a"))]).changes, site=SITE)
    second = engine.write(root, engine.decide(
        root, [candidate(root, "b.html", finding(f"{SITE}/b"))]).changes, site=SITE)
    assert first.journal_id < second.journal_id

    done = engine.undo(root, last=True)
    assert done.journal_id == second.journal_id
    assert (root / "b.html").read_text() == PAGE
    assert (root / "a.html").read_text() != PAGE

    with pytest.raises(engine.UndoRefused):
        engine.undo(root, second.journal_id)
    assert engine.undo(root, last=True).journal_id == first.journal_id
    assert (root / "a.html").read_text() == PAGE
    with pytest.raises(engine.UndoRefused):
        engine.undo(root, last=True)


def test_undo_rejects_a_journal_id_that_is_not_one(tmp_path):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    for bad in ("../../etc/passwd", "x", "20261129T000000000000Z/../a"):
        with pytest.raises(engine.UndoRefused):
            engine.undo(root, bad)


def test_undo_refuses_a_tampered_journal_path(tmp_path):
    outside = tmp_path / "outside.html"
    outside.write_text(PAGE)
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    result = engine.write(root, engine.decide(root, [candidate(root, "index.html")]).changes,
                          site=SITE)
    data = json.loads(result.journal_path.read_text())
    data["files"][0]["path"] = "../outside.html"
    result.journal_path.write_text(json.dumps(data))
    with pytest.raises(engine.UndoRefused):
        engine.undo(root, result.journal_id, force=True)
    assert outside.read_text() == PAGE


def test_journal_ids_are_unique_and_sortable(tmp_path):
    ids = [journal.new_id() for _ in range(50)]
    assert all(journal.is_valid_id(i) for i in ids)
    assert ids == sorted(ids)


# --- the CLI ------------------------------------------------------------------


def test_cli_unreachable_page_is_not_reported_as_a_clean_nothing_to_write(
        tmp_path, monkeypatch, capsys):
    root = git_repo(tmp_path / "p", {"index.html": PAGE, ".gitignore": "x\n"})
    mock_audit(monkeypatch, [finding(fid="seo.page.unreachable",
                                     observed="could not fetch (connection refused)")])
    code, out, _ = run(["apply", SITE, "--root", str(root)], capsys)
    assert code == 2, out
    assert "could not be fetched" in out and f"{SITE}/" in out
    assert "audit is incomplete" in out


def test_cli_dry_run_writes_nothing_and_exits_one(tmp_path, monkeypatch, capsys):
    root = git_repo(tmp_path / "p", {"index.html": PAGE, ".gitignore": "x\n"})
    mock_audit(monkeypatch, [finding()])
    before = snapshot(root)
    code, out, _ = run(["apply", SITE, "--root", str(root)], capsys)
    assert code == 1, out
    assert "--- a/index.html" in out
    assert '+    <link rel="canonical" href="https://x.example/">' in out
    assert "dry run" in out.lower()
    assert snapshot(root) == before


def test_cli_write_then_second_write_is_a_no_op(tmp_path, monkeypatch, capsys):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    mock_audit(monkeypatch, [finding()])
    code, out, _ = run(["apply", SITE, "--root", str(root), "--write"], capsys)
    assert code == 0, out
    assert "wrote index.html" in out
    first = snapshot(root)
    journals = list((root / ".omnirank" / "journal").glob("*.json"))
    assert len(journals) == 1

    code, out, _ = run(["apply", SITE, "--root", str(root), "--write"], capsys)
    assert code == 0, out
    assert "nothing to write" in out.lower()
    assert snapshot(root) == first
    assert len(list((root / ".omnirank" / "journal").glob("*.json"))) == 1

    code, out, _ = run(["apply", SITE, "--root", str(root)], capsys)
    assert code == 0, "a dry run after apply must find no diff"


def test_cli_undo_last_restores_and_reports(tmp_path, monkeypatch, capsys):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    original = (root / "index.html").read_bytes()
    mock_audit(monkeypatch, [finding()])
    assert run(["apply", SITE, "--root", str(root), "--write"], capsys)[0] == 0
    code, out, _ = run(["undo", "--last", "--root", str(root)], capsys)
    assert code == 0, out
    assert "restored index.html" in out
    assert (root / "index.html").read_bytes() == original
    code, _, err = run(["undo", "--last", "--root", str(root)], capsys)
    assert code == 1
    assert "nothing to undo" in err


def test_cli_undo_needs_last_or_an_id(tmp_path, capsys):
    assert run(["undo", "--root", str(tmp_path)], capsys)[0] == 2


def test_cli_only_filters_by_finding_id(tmp_path, monkeypatch, capsys):
    root = git_repo(tmp_path / "p", {"index.html": PAGE, "b.html": NO_CONTEXT_PAGE})
    mock_audit(monkeypatch, [
        finding(),
        finding(f"{SITE}/b", "seo.schema.no-context", "Organization node without @context"),
    ])
    code, out, _ = run(["apply", SITE, "--root", str(root), "--write",
                        "--only", "seo.schema.no-context"], capsys)
    assert code == 0, out
    assert (root / "index.html").read_text() == PAGE
    assert '"@context": "https://schema.org"' in (root / "b.html").read_text()


def test_cli_only_rejects_an_unknown_id(tmp_path, monkeypatch, capsys):
    mock_audit(monkeypatch, [finding()])
    code, _, err = run(["apply", SITE, "--root", str(tmp_path),
                        "--only", "seo.canonical.mising"], capsys)
    assert code == 2
    assert "seo.canonical.mising" in err


def test_cli_write_refuses_a_non_git_project_without_force(tmp_path, monkeypatch, capsys):
    root = tmp_path / "p"
    root.mkdir()
    (root / "index.html").write_text(PAGE)
    mock_audit(monkeypatch, [finding()])
    code, _, err = run(["apply", SITE, "--root", str(root), "--write"], capsys)
    assert code == 1
    assert "not a git repository" in err
    assert (root / "index.html").read_text() == PAGE
    assert not (root / ".omnirank").exists()

    code, out, _ = run(["apply", SITE, "--root", str(root), "--write", "--force"], capsys)
    assert code == 0, out
    assert (root / "index.html").read_text() != PAGE
    assert not (root / ".gitignore").exists(), "never create a .gitignore outside git"


def test_cli_dirty_file_is_listed_as_skipped(tmp_path, monkeypatch, capsys):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    (root / "index.html").write_text(PAGE + "<!-- draft -->\n")
    mock_audit(monkeypatch, [finding()])
    code, out, _ = run(["apply", SITE, "--root", str(root), "--write"], capsys)
    assert code == 1, "a fix refused as dirty is work left undone; CI must see it"
    assert "uncommitted" in out
    assert (root / "index.html").read_text() == PAGE + "<!-- draft -->\n"


def test_cli_allow_inferred_is_required_for_inferred_locations(tmp_path, monkeypatch, capsys):
    # Jekyll with _config.yml but no _layouts/ detects at `medium`, which caps
    # the locator at `inferred`.
    root = git_repo(tmp_path / "p", {"_config.yml": "title: X\n", "index.html": PAGE})
    mock_audit(monkeypatch, [finding()])
    code, out, _ = run(["apply", SITE, "--root", str(root), "--write"], capsys)
    assert code == 0
    assert (root / "index.html").read_text() == PAGE
    assert "unsafe" in out

    code, out, _ = run(["apply", SITE, "--root", str(root), "--write",
                        "--allow-inferred"], capsys)
    assert code == 0, out
    assert '<link rel="canonical"' in (root / "index.html").read_text()


def test_prescribe_write_still_exits_two_and_points_at_apply(tmp_path, capsys):
    code, out, err = run(["prescribe", SITE, "--root", str(tmp_path), "--write"], capsys)
    assert code == 2
    assert out == ""
    assert err == f"omnirank: {cli.WRITE_UNAVAILABLE}\n"
    assert "omnirank apply --write" in err


# --- more refusals ---------------------------------------------------------------


def test_a_git_ignored_target_is_refused_unless_forced(tmp_path):
    root = git_repo(tmp_path / "p", {".gitignore": "dist/\n", "keep.txt": "x\n"})
    (root / "dist").mkdir()
    (root / "dist" / "index.html").write_text(PAGE)
    decision = engine.decide(root, [candidate(root, "dist/index.html")])
    assert decision.changes == []
    assert "ignored by git" in decision.skipped[0].reason
    assert engine.decide(root, [candidate(root, "dist/index.html")], force=True).changes


def test_an_omnirank_dir_symlinked_outside_root_aborts_before_any_write(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    (root / ".omnirank").symlink_to(elsewhere, target_is_directory=True)
    decision = engine.decide(root, [candidate(root, "index.html")])
    before = snapshot(root)
    with pytest.raises(engine.ApplyAborted) as exc:
        engine.write(root, decision.changes, site=SITE)
    assert "symlink" in str(exc.value)
    assert snapshot(root) == before
    assert list(elsewhere.iterdir()) == []


def test_an_edit_that_would_break_json_ld_is_reverted_for_the_whole_file(tmp_path):
    body = NO_CONTEXT_PAGE
    root = git_repo(tmp_path / "p", {"b.html": body})
    broken = body.replace('"name": "X"', '"name": "X",,')
    decision = engine.decide(root, [forged(root, "b.html", body.encode(), broken.encode())])
    assert decision.changes == []
    assert "JSON-LD" in decision.skipped[0].reason


def test_write_rechecks_safety_even_for_changes_that_skipped_decide(tmp_path):
    root = git_repo(tmp_path / "p", {".env": "A=1\n", "index.html": PAGE})
    change = engine.FileChange(path=".env", before=b"A=1\n", after=b"A=2\n",
                               fixes=(("seo.canonical.missing", f"{SITE}/"),))
    with pytest.raises(engine.ApplyAborted):
        engine.write(root, [change], site=SITE)
    assert (root / ".env").read_bytes() == b"A=1\n"


def test_two_urls_needing_the_same_edit_in_one_file_are_one_edit(tmp_path):
    root = git_repo(tmp_path / "p", {"b.html": NO_CONTEXT_PAGE})
    found = [finding(url, "seo.schema.no-context", "Organization node without @context")
             for url in (f"{SITE}/b", f"{SITE}/b.html")]
    cands = [engine.make_candidate(f, Location(path="b.html", confidence="exact"),
                                   root=root, routes_served=1, findings=found,
                                   allow_inferred=False) for f in found]
    (change,) = engine.decide(root, cands).changes
    assert [url for _, url in change.fixes] == [f"{SITE}/b", f"{SITE}/b.html"]
    assert change.after.decode().count('"@context"') == 1


def test_two_urls_wanting_different_edits_in_one_file_are_both_refused(tmp_path):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    cands = [candidate(root, "index.html", finding(url))
             for url in (f"{SITE}/", f"{SITE}/index.html")]
    assert cands[0].outcome.diff != cands[1].outcome.diff
    decision = engine.decide(root, cands)
    assert decision.changes == []
    assert len(decision.skipped) == 2
    assert all("cannot be decided" in s.reason for s in decision.skipped)


# --- adversarial review fixes -------------------------------------------------------


def _nested_repo(root: Path, name: str) -> Path:
    """An independent git repo inside `root`, not tracked by root's repo."""
    return git_repo(root / name, {"index.html": PAGE})


def _submodule(tmp_path: Path, root: Path, name: str) -> Path:
    upstream = git_repo(tmp_path / f"upstream-{name}", {"index.html": PAGE})
    git(root, "-c", "protocol.file.allow=always", "submodule", "add", "-q",
        str(upstream), name)
    git(root, "commit", "-q", "-m", "add submodule")
    return root / name


@pytest.mark.parametrize("kind", ["submodule", "nested"])
def test_a_dirty_tracked_file_in_an_inner_repo_is_refused(tmp_path, kind):
    root = git_repo(tmp_path / "p", {"keep.txt": "x\n"})
    inner = _submodule(tmp_path, root, "site") if kind == "submodule" \
        else _nested_repo(root, "site")
    (inner / "index.html").write_text(PAGE.replace("Home", "Draft"))
    decision = engine.decide(root, [candidate(root, "site/index.html")])
    assert decision.changes == []
    assert "uncommitted" in decision.skipped[0].reason


@pytest.mark.parametrize("kind", ["submodule", "nested"])
def test_an_untracked_file_in_an_inner_repo_is_refused(tmp_path, kind):
    root = git_repo(tmp_path / "p", {"keep.txt": "x\n"})
    inner = _submodule(tmp_path, root, "site") if kind == "submodule" \
        else _nested_repo(root, "site")
    (inner / "new.html").write_text(PAGE)
    decision = engine.decide(root, [candidate(root, "site/new.html")])
    assert decision.changes == []
    assert "untracked" in decision.skipped[0].reason


@pytest.mark.parametrize("kind", ["submodule", "nested"])
def test_a_clean_file_in_an_inner_repo_is_written(tmp_path, kind):
    root = git_repo(tmp_path / "p", {"keep.txt": "x\n"})
    if kind == "submodule":
        _submodule(tmp_path, root, "site")
    else:
        _nested_repo(root, "site")
    decision = engine.decide(root, [candidate(root, "site/index.html")])
    assert [c.path for c in decision.changes] == ["site/index.html"]


def test_keyboard_interrupt_while_committing_rolls_back_and_cleans_up(tmp_path, monkeypatch):
    root = git_repo(tmp_path / "p", {"a.html": PAGE, "b.html": PAGE})
    originals = snapshot(root)
    decision = engine.decide(root, [candidate(root, "a.html", finding(f"{SITE}/a")),
                                    candidate(root, "b.html", finding(f"{SITE}/b"))])
    real_replace = os.replace

    def interrupt(src, dst):
        if str(dst).endswith("b.html"):
            raise KeyboardInterrupt
        return real_replace(src, dst)

    monkeypatch.setattr(engine.os, "replace", interrupt)
    with pytest.raises(KeyboardInterrupt):
        engine.write(root, decision.changes, site=SITE)
    monkeypatch.setattr(engine.os, "replace", real_replace)
    after = snapshot(root)
    for name in ("a.html", "b.html"):
        assert after[name] == originals[name]
    assert not [p for p in root.rglob(f"{engine.TEMP_PREFIX}*")]
    (journal_file,) = (root / ".omnirank" / "journal").glob("*.json")
    assert json.loads(journal_file.read_text())["status"] == "rolled-back"


def test_keyboard_interrupt_while_staging_leaves_no_temp_files(tmp_path, monkeypatch):
    root = git_repo(tmp_path / "p", {"a.html": PAGE, "b.html": PAGE})
    decision = engine.decide(root, [candidate(root, "a.html", finding(f"{SITE}/a")),
                                    candidate(root, "b.html", finding(f"{SITE}/b"))])
    real_fsync = os.fsync
    calls = {"n": 0}

    def interrupt(fd):
        calls["n"] += 1
        if calls["n"] == 2:
            raise KeyboardInterrupt
        return real_fsync(fd)

    monkeypatch.setattr(engine.os, "fsync", interrupt)
    with pytest.raises(KeyboardInterrupt):
        engine.write(root, decision.changes, site=SITE)
    assert not [p for p in root.rglob(f"{engine.TEMP_PREFIX}*")]


def test_cli_keyboard_interrupt_exits_130_with_an_undo_hint(tmp_path, monkeypatch, capsys):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    mock_audit(monkeypatch, [finding()])
    real_replace = os.replace

    def interrupt(src, dst):
        if str(dst).endswith("index.html"):
            raise KeyboardInterrupt
        return real_replace(src, dst)

    monkeypatch.setattr(engine.os, "replace", interrupt)
    code, _, err = run(["apply", SITE, "--root", str(root), "--write"], capsys)
    assert code == 130
    assert "interrupted" in err and "rolled back" in err and "nothing changed" in err
    assert "omnirank undo" not in err, "nothing is left to undo; do not suggest it"
    assert (root / "index.html").read_text() == PAGE


def test_cli_journal_failure_after_the_write_exits_2_with_an_undo_hint(
        tmp_path, monkeypatch, capsys):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    mock_audit(monkeypatch, [finding()])

    def broken(path, data):
        raise OSError("disk full")

    monkeypatch.setattr(engine.journal, "save", broken)
    code, _, err = run(["apply", SITE, "--root", str(root), "--write"], capsys)
    assert code == 2
    assert "disk full" in err and "omnirank undo --last" in err
    assert "Traceback" not in err
    monkeypatch.undo()
    assert engine.undo(root, last=True).restored == ["index.html"], (
        "the journal was left pending, which undo --last can still use")
    assert (root / "index.html").read_text() == PAGE


def test_cli_undo_on_an_unreadable_file_exits_2_without_a_traceback(
        tmp_path, monkeypatch, capsys):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    engine.write(root, engine.decide(root, [candidate(root, "index.html")]).changes,
                 site=SITE)
    os.chmod(root / "index.html", 0o000)
    try:
        code, _, err = run(["undo", "--last", "--root", str(root)], capsys)
    finally:
        os.chmod(root / "index.html", 0o644)
    assert code == 2
    assert "omnirank undo --last" in err
    assert "Traceback" not in err


def test_a_read_only_target_is_refused_unless_forced(tmp_path):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    os.chmod(root / "index.html", 0o444)
    decision = engine.decide(root, [candidate(root, "index.html")])
    assert decision.changes == []
    assert "read-only" in decision.skipped[0].reason
    with pytest.raises(engine.ApplyAborted):
        engine.write(root, engine.decide(root, [candidate(root, "index.html")],
                                         force=True).changes, site=SITE)
    forced = engine.decide(root, [candidate(root, "index.html")], force=True)
    engine.write(root, forced.changes, site=SITE, force=True)
    assert stat.S_IMODE((root / "index.html").stat().st_mode) == 0o444
    assert "canonical" in (root / "index.html").read_text()


def _case_insensitive(path: Path) -> bool:
    probe = path / "CaseProbe"
    probe.write_text("x")
    try:
        return (path / "caseprobe").exists()
    finally:
        probe.unlink()


def test_a_wrong_case_path_is_refused_on_a_case_insensitive_filesystem(tmp_path):
    root = git_repo(tmp_path / "p", {"Index.html": PAGE})
    if not _case_insensitive(root):
        pytest.skip("filesystem is case-sensitive; the wrong-case path does not exist")
    reason = engine.check_target(root, "index.html")
    assert reason is not None and "case" in reason


def test_cli_notes_uncommitted_work_elsewhere(tmp_path, monkeypatch, capsys):
    root = git_repo(tmp_path / "p", {"index.html": PAGE, "notes.txt": "a\n"})
    (root / "notes.txt").write_text("b\n")
    mock_audit(monkeypatch, [finding()])
    code, out, _ = run(["apply", SITE, "--root", str(root), "--write"], capsys)
    assert code == 0, out
    assert "uncommitted changes elsewhere" in out
    assert (root / "notes.txt").read_text() == "b\n"


def test_cli_force_with_allow_inferred_is_refused(tmp_path, capsys):
    code, _, err = run(["apply", SITE, "--root", str(tmp_path), "--write", "--force",
                        "--allow-inferred"], capsys)
    assert code == 2
    assert "--force" in err and "--allow-inferred" in err


def test_the_journal_lists_each_fix_id_and_url_once(tmp_path):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    cands = [candidate(root, "index.html"), candidate(root, "index.html")]
    (change,) = engine.decide(root, cands).changes
    result = engine.write(root, [change], site=SITE)
    data = json.loads(result.journal_path.read_text())
    assert data["files"][0]["fixes"] == [{"id": "seo.canonical.missing", "url": f"{SITE}/"}]


def test_gitignore_edited_during_the_run_is_not_overwritten(tmp_path, monkeypatch):
    root = git_repo(tmp_path / "p", {"index.html": PAGE, ".gitignore": "a/\n"})
    decision = engine.decide(root, [candidate(root, "index.html")])
    real_stage = engine._stage

    def stage_then_edit(item):
        real_stage(item)
        if item.rel == ".gitignore":
            (root / ".gitignore").write_text("a/\nmine/\n")

    monkeypatch.setattr(engine, "_stage", stage_then_edit)
    result = engine.write(root, decision.changes, site=SITE)
    assert (root / ".gitignore").read_text() == "a/\nmine/\n"
    assert any(".gitignore changed while apply ran" in n for n in result.notes)
    assert not [p for p in root.rglob(f"{engine.TEMP_PREFIX}*")]


# --- re-review: the replace/interrupt race and message accuracy ---------------------


def _interrupt_after_replacing(monkeypatch, name: str) -> None:
    """os.replace completes for `name`, THEN Ctrl-C lands -- before the caller
    can record that the file was replaced."""
    real_replace = os.replace
    fired = {"done": False}

    def replace_then_interrupt(src, dst):
        real_replace(src, dst)
        if str(dst).endswith(name) and not fired["done"]:
            fired["done"] = True          # one Ctrl-C; the rollback runs normally
            raise KeyboardInterrupt

    monkeypatch.setattr(engine.os, "replace", replace_then_interrupt)


def test_an_interrupt_right_after_a_replace_still_rolls_that_file_back(
        tmp_path, monkeypatch):
    root = git_repo(tmp_path / "p", {"a.html": PAGE, "b.html": PAGE})
    decision = engine.decide(root, [candidate(root, "a.html", finding(f"{SITE}/a")),
                                    candidate(root, "b.html", finding(f"{SITE}/b"))])
    _interrupt_after_replacing(monkeypatch, "b.html")
    with pytest.raises(KeyboardInterrupt):
        engine.write(root, decision.changes, site=SITE)
    monkeypatch.undo()
    assert (root / "a.html").read_text() == PAGE
    assert (root / "b.html").read_text() == PAGE
    assert not [p for p in root.rglob(f"{engine.TEMP_PREFIX}*")]
    (journal_file,) = (root / ".omnirank" / "journal").glob("*.json")
    assert json.loads(journal_file.read_text())["status"] == "rolled-back"


def test_a_failed_rollback_leaves_the_journal_pending_and_undo_restores(
        tmp_path, monkeypatch):
    root = git_repo(tmp_path / "p", {"a.html": PAGE, "b.html": PAGE})
    decision = engine.decide(root, [candidate(root, "a.html", finding(f"{SITE}/a")),
                                    candidate(root, "b.html", finding(f"{SITE}/b"))])
    real_replace = os.replace
    calls: list[str] = []

    def flaky(src, dst):
        calls.append(str(dst))
        if str(dst).endswith("b.html"):
            raise OSError("EIO on b")
        if str(dst).endswith("a.html") and len([c for c in calls if c.endswith("a.html")]) > 1:
            raise OSError("EIO on rollback of a")
        return real_replace(src, dst)

    monkeypatch.setattr(engine.os, "replace", flaky)
    with pytest.raises(engine.ApplyAborted) as exc:
        engine.write(root, decision.changes, site=SITE)
    monkeypatch.undo()
    assert "omnirank undo" in str(exc.value)
    (journal_file,) = (root / ".omnirank" / "journal").glob("*.json")
    assert json.loads(journal_file.read_text())["status"] == "pending"
    engine.undo(root, last=True)
    assert (root / "a.html").read_text() == PAGE


def test_cli_interrupt_after_the_write_says_files_were_written(tmp_path, monkeypatch, capsys):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    mock_audit(monkeypatch, [finding()])

    def interrupted(root):
        raise KeyboardInterrupt

    monkeypatch.setattr(engine, "ensure_gitignored", interrupted)
    code, _, err = run(["apply", SITE, "--root", str(root), "--write"], capsys)
    assert code == 130
    assert "rolled back" not in err
    assert "written" in err and "omnirank undo" in err
    assert '<link rel="canonical"' in (root / "index.html").read_text()


def test_cli_interrupt_with_a_failed_rollback_does_not_claim_a_rollback(
        tmp_path, monkeypatch, capsys):
    root = git_repo(tmp_path / "p", {"index.html": WITH_CANONICAL, "a.html": PAGE, "b.html": PAGE})
    mock_audit(monkeypatch, [finding(f"{SITE}/a"), finding(f"{SITE}/b")])
    real_replace = os.replace
    seen = {"a": 0}

    def hook(src, dst):
        if str(dst).endswith("b.html"):
            raise KeyboardInterrupt
        if str(dst).endswith("a.html"):
            seen["a"] += 1
            if seen["a"] > 1:
                raise OSError("EIO on rollback of a")
        return real_replace(src, dst)

    monkeypatch.setattr(engine.os, "replace", hook)
    code, _, err = run(["apply", SITE, "--root", str(root), "--write"], capsys)
    assert code == 130
    assert "were rolled back" not in err and "nothing changed" not in err
    assert "omnirank undo" in err


def test_cli_undo_journal_save_failure_says_files_were_restored(
        tmp_path, monkeypatch, capsys):
    root = git_repo(tmp_path / "p", {"index.html": PAGE})
    engine.write(root, engine.decide(root, [candidate(root, "index.html")]).changes,
                 site=SITE)

    def broken(path, data):
        raise OSError("ENOSPC")

    monkeypatch.setattr(engine.journal, "save", broken)
    code, _, err = run(["undo", "--last", "--root", str(root)], capsys)
    assert code == 2
    assert "ENOSPC" in err and "restored index.html" in err
    assert "nothing was restored" not in err
    assert (root / "index.html").read_text() == PAGE


def test_cli_journal_save_failure_after_a_rollback_reports_the_original_error(
        tmp_path, monkeypatch, capsys):
    root = git_repo(tmp_path / "p", {"index.html": WITH_CANONICAL, "a.html": PAGE, "b.html": PAGE})
    mock_audit(monkeypatch, [finding(f"{SITE}/a"), finding(f"{SITE}/b")])
    real_replace = os.replace

    def hook(src, dst):
        if str(dst).endswith("b.html"):
            raise OSError("EIO on b")
        return real_replace(src, dst)

    def broken(path, data):
        raise OSError("ENOSPC")

    monkeypatch.setattr(engine.os, "replace", hook)
    monkeypatch.setattr(engine.journal, "save", broken)
    code, _, err = run(["apply", SITE, "--root", str(root), "--write"], capsys)
    assert code == 1
    assert "EIO on b" in err and "ENOSPC" in err and "journal could not be" in err
    assert "after writing files" not in err
    assert (root / "a.html").read_text() == PAGE and (root / "b.html").read_text() == PAGE


def test_a_restore_interrupted_after_its_replace_counts_as_restored(tmp_path, monkeypatch):
    root = git_repo(tmp_path / "p", {"a.html": PAGE, "b.html": PAGE})
    decision = engine.decide(root, [candidate(root, "a.html", finding(f"{SITE}/a")),
                                    candidate(root, "b.html", finding(f"{SITE}/b"))])
    real_replace = os.replace
    hits = {"b": 0}

    def hook(src, dst):
        real_replace(src, dst)
        if str(dst).endswith("b.html"):
            hits["b"] += 1
            if hits["b"] <= 2:            # the write's replace, then the restore's
                raise KeyboardInterrupt

    monkeypatch.setattr(engine.os, "replace", hook)
    with pytest.raises(KeyboardInterrupt) as exc:
        engine.write(root, decision.changes, site=SITE)
    monkeypatch.undo()
    assert exc.value.state == "rolled-back"
    assert (root / "a.html").read_text() == PAGE and (root / "b.html").read_text() == PAGE
    (journal_file,) = (root / ".omnirank" / "journal").glob("*.json")
    assert json.loads(journal_file.read_text())["status"] == "rolled-back"


def test_a_dirty_submodule_holding_the_target_is_not_dirty_elsewhere(tmp_path):
    root = git_repo(tmp_path / "p", {"keep.txt": "x\n"})
    inner = _submodule(tmp_path, root, "site")
    (inner / "index.html").write_text(PAGE + "<!-- x -->\n")
    assert engine.dirty_elsewhere(root, ["site/index.html"]) is False
    (root / "keep.txt").write_text("y\n")
    assert engine.dirty_elsewhere(root, ["site/index.html"]) is True
