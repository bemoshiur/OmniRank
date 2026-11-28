import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "sync-skills.py"
MIRRORS = ["skills", ".claude/skills", ".codex/skills", ".gemini/skills", ".github/skills"]


def run(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(root), *args],
        capture_output=True,
        check=False,
        text=True,
    )


def make_fixture(root: Path) -> Path:
    for name in ("audit", "geo-artifacts"):
        skill = root / ".agents" / "skills" / name
        (skill / "references").mkdir(parents=True)
        (skill / "SKILL.md").write_text(f"---\nname: {name}\ndescription: x\n---\n# {name}\n")
        (skill / "references" / "a.md").write_text(f"ref for {name}\n")
    (root / "AGENTS.md").write_text("# agents\n")
    other = root / ".claude" / "skills" / "linkedin-post"
    other.mkdir(parents=True)
    (other / "SKILL.md").write_bytes(b"private skill\n\xff\n")
    return root


def snapshot(path: Path) -> dict[str, bytes]:
    return {p.relative_to(path).as_posix(): p.read_bytes() for p in path.rglob("*") if p.is_file()}


def test_check_is_clean_on_committed_tree():
    result = run(ROOT, "--check")
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == ""


def test_write_creates_byte_identical_mirrors(tmp_path):
    root = make_fixture(tmp_path)
    assert run(root).returncode == 0
    for name in ("audit", "geo-artifacts"):
        canonical = snapshot(root / ".agents" / "skills" / name)
        for mirror in MIRRORS:
            assert snapshot(root / mirror / name) == canonical
    for copy in ("CLAUDE.md", "GEMINI.md"):
        assert (root / copy).read_bytes() == (root / "AGENTS.md").read_bytes()
    assert run(root, "--check").returncode == 0


def test_check_names_drifted_path_and_writes_nothing(tmp_path):
    root = make_fixture(tmp_path)
    run(root)
    drifted = root / ".codex" / "skills" / "audit" / "SKILL.md"
    drifted.write_text("hand edited\n")
    before = snapshot(root)
    result = run(root, "--check")
    assert result.returncode == 1
    assert ".codex/skills/audit/SKILL.md" in result.stdout
    assert snapshot(root) == before


def test_check_flags_missing_mirror_and_extra_file(tmp_path):
    root = make_fixture(tmp_path)
    run(root)
    shutil.rmtree(root / ".gemini" / "skills" / "geo-artifacts")
    (root / "skills" / "audit" / "stray.md").write_text("x")
    result = run(root, "--check")
    assert result.returncode == 1
    assert ".gemini/skills/geo-artifacts" in result.stdout
    assert "skills/audit/stray.md" in result.stdout


def test_check_flags_instruction_copy_drift(tmp_path):
    root = make_fixture(tmp_path)
    run(root)
    (root / "GEMINI.md").write_text("different\n")
    result = run(root, "--check")
    assert result.returncode == 1
    assert "GEMINI.md" in result.stdout


def test_write_repairs_drift(tmp_path):
    root = make_fixture(tmp_path)
    run(root)
    (root / ".github" / "skills" / "audit" / "SKILL.md").write_text("bad\n")
    assert run(root).returncode == 0
    assert run(root, "--check").returncode == 0


def test_other_skills_are_untouched(tmp_path):
    root = make_fixture(tmp_path)
    before = snapshot(root / ".claude" / "skills" / "linkedin-post")
    run(root)
    run(root)
    assert snapshot(root / ".claude" / "skills" / "linkedin-post") == before
    assert not (root / "skills" / "linkedin-post").exists()


def test_refuses_to_run_outside_repo_root(tmp_path):
    result = run(tmp_path, "--check")
    assert result.returncode != 0
    assert "repo root" in result.stderr + result.stdout
    assert not any(tmp_path.iterdir())


def test_real_mirrors_equal_canonical():
    for name in ("audit", "geo-artifacts"):
        canonical = snapshot(ROOT / ".agents" / "skills" / name)
        for mirror in MIRRORS:
            assert snapshot(ROOT / mirror / name) == canonical
