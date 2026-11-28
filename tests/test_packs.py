"""`omnirank pack blog` and `omnirank pack product`: exit codes, JSON, stdout-only output,
and the guarantee that neither pack writes a file."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from omnirank.cli import main

FIX = Path(__file__).parent / "fixtures" / "packs"
BLOG, PRODUCT = FIX / "blog", FIX / "product"


def tree(path: Path):
    return sorted((p.relative_to(path).as_posix(), p.stat().st_size) for p in path.rglob("*"))


def test_pack_blog_json_has_findings_and_exits_one(capsys):
    code = main(["pack", "blog", "--root", str(BLOG), "--json", "--no-git"])
    out = json.loads(capsys.readouterr().out)
    assert code == 1
    assert out["writes"] is False
    ids = {f["id"] for f in out["findings"]}
    assert {"blog.fm.unterminated", "blog.date.format", "blog.slug.duplicate"} <= ids
    assert out["clusters"] and out["linkSuggestions"] and out["posts"]


def test_pack_blog_text_output_shows_location_evidence_and_notes(capsys):
    code = main(["pack", "blog", "--root", str(BLOG), "--no-git"])
    out = capsys.readouterr().out
    assert code == 1
    assert "[standard]" in out and "[guideline]" in out
    assert "content/posts/bad-dates.md:5" in out
    assert "blog.date.format" in out
    assert "refresh check skipped" in out                  # notes are printed
    assert "writes nothing" in out.lower()


def test_pack_blog_clean_project_exits_zero(tmp_path, capsys):
    (tmp_path / "p.md").write_text(
        "---\ntitle: T\ndescription: D\ndate: 2025-01-01\nauthor: A\ntags: [x]\n---\n\nBody.\n")
    (tmp_path / "rss.xml").write_text(
        '<rss version="2.0"><channel><title>T</title><link>https://e.com/</link>'
        '<description>d</description><item><title>T</title><link>https://e.com/p/</link>'
        '</item></channel></rss>')
    assert main(["pack", "blog", "--root", str(tmp_path), "--no-git"]) == 0


def test_pack_blog_with_gsc_csvs(capsys):
    code = main(["pack", "blog", "--root", str(BLOG), "--no-git", "--json",
                 "--gsc-csv", str(BLOG / "gsc" / "current.csv"),
                 "--gsc-prev-csv", str(BLOG / "gsc" / "previous.csv")])
    out = json.loads(capsys.readouterr().out)
    assert code == 1
    assert out["gsc"]["cannibalization"][0]["query"] == "best rust web framework"
    assert out["gsc"]["decay"]["decayed"][0]["previous_clicks"] == 300


def test_pack_blog_unusable_csv_exits_two_with_a_clear_message(capsys):
    code = main(["pack", "blog", "--root", str(BLOG), "--no-git",
                 "--gsc-csv", str(BLOG / "gsc" / "missing-columns.csv")])
    cap = capsys.readouterr()
    assert code == 2
    assert "Clicks" in cap.err and "Foo" in cap.err and "Traceback" not in cap.err


@pytest.mark.parametrize("argv", [
    ["pack", "blog", "--root", "/definitely/not/here"],
    ["pack", "blog", "--root", str(BLOG), "--gsc-prev-csv", str(BLOG / "gsc" / "previous.csv")],
    ["pack", "blog", "--root", str(BLOG), "--gsc-csv", str(BLOG / "gsc" / "nope.csv")],
    ["pack", "product", "--root", "/definitely/not/here"],
    ["pack", "product", "--root", str(PRODUCT), "--robots-snippet", "training"],
    ["pack", "product", "--root", str(PRODUCT), "--robots-snippet", "training=maybe"],
    ["pack", "product", "--root", str(PRODUCT), "--robots-snippet", "bogus=block"],
])
def test_usage_errors_exit_two_without_a_traceback(argv, capsys):
    assert main(argv) == 2
    err = capsys.readouterr().err
    assert err.startswith("omnirank:") and "Traceback" not in err


def test_pack_without_a_subcommand_is_a_usage_error():
    with pytest.raises(SystemExit) as exc:
        main(["pack"])
    assert exc.value.code == 2


def test_pack_product_json(capsys):
    code = main(["pack", "product", "--root", str(PRODUCT), "--json"])
    out = json.loads(capsys.readouterr().out)
    assert code == 1                                         # fixture has real warnings
    assert out["writes"] is False
    assert out["schema"]["jsonld"]["@graph"][0]["@type"] == "SoftwareApplication"
    assert out["robotsSnippet"] is None
    assert {c["id"] for c in out["crawlers"]["categories"]} == {"training", "search", "user"}


def test_pack_product_text_shows_markup_gaps_and_tradeoffs_without_a_recommendation(capsys):
    main(["pack", "product", "--root", str(PRODUCT)])
    out = capsys.readouterr().out
    assert '"@type": "SoftwareApplication"' in out
    assert "applicationCategory" in out                      # listed as an omitted gap
    assert "If allowed" in out and "If blocked" in out
    assert "does not recommend" in out
    assert "unverified" in out.lower()
    assert "[experimental]" in out


def test_pack_product_snippet_goes_to_stdout_and_writes_nothing(tmp_path, capsys, monkeypatch):
    proj = tmp_path / "proj"
    shutil.copytree(PRODUCT, proj)
    monkeypatch.chdir(tmp_path)
    before = (tree(tmp_path),)
    code = main(["pack", "product", "--root", str(proj),
                 "--robots-snippet", "training=block", "search=allow"])
    out = capsys.readouterr().out
    assert code in (0, 1)
    assert "User-agent: GPTBot" in out and "Disallow: /" in out
    assert "User-agent: OAI-SearchBot" in out
    assert (tree(tmp_path),) == before                        # no file anywhere, incl. the cwd
    assert not list(tmp_path.rglob("robots.txt.new"))


def test_pack_product_llms_preview_to_stdout(tmp_path, capsys):
    proj = tmp_path / "proj"
    shutil.copytree(PRODUCT, proj)
    main(["pack", "product", "--root", str(proj), "--llms-preview"])
    out = capsys.readouterr().out
    assert "# acme-agent" in out and "Canonical site: https://acme.example" in out
    assert "repository paths" in out
    assert not (proj / "llms.txt").exists()


def test_both_packs_never_touch_the_project_tree(tmp_path):
    for name, src in (("b", BLOG), ("p", PRODUCT)):
        dst = tmp_path / name
        shutil.copytree(src, dst)
        before = tree(dst)
        main(["pack", "blog" if name == "b" else "product", "--root", str(dst), "--json"])
        assert tree(dst) == before
