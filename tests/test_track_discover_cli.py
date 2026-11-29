"""`omnirank track discover` end to end through cli.main (respx, temp project, pinned clock,
no network, no LLM, no real account)."""
import json
import shutil
from pathlib import Path

import httpx
import pytest
from omnirank.cli import main
from omnirank.track import discover_cli

from .test_track_cli import QURL, TOKEN, Stdin, env, set_keys  # noqa: F401
from .test_track_discover import EXPECTED, FIXTURE


@pytest.fixture
def proj(env):  # noqa: F811
    shutil.copy(FIXTURE, env["root"] / "queries.csv")
    return env


def discover(*extra):
    return main(["track", "discover", "--gsc-csv", "queries.csv", *extra])


def log_entries(root):
    p = root / ".omnirank" / "connect-log.jsonl"
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines()]


# --- preview (no --out): nothing written ---------------------------------------------------------

def test_preview_lists_prompts_prints_the_estimate_and_writes_nothing(proj, capsys):
    assert discover() == 0
    out = capsys.readouterr().out
    assert "15 prompt(s)" in out
    assert "branded-2" in out and "Acme Login" in out
    assert "কীভাবে কর দিতে হয়?" in out                      # Bengali is printed intact
    assert "Cost estimate" in out and "Per-engine breakdown:" in out
    # 15 prompts x 5 runs x 4 engines
    assert "300 call(s)" in out
    assert "Skipped" in out and "2 that look like personal data" in out and "1 duplicate" in out
    assert "Nothing was written" in out
    assert not (proj["root"] / ".omnirank").exists()
    assert not proj["rx"].calls


def test_estimate_options_are_passed_to_the_estimator(proj, capsys):
    assert discover("--engines", "gemini", "--runs", "6", "--budget", "1") == 0
    out = capsys.readouterr().out
    assert "90 call(s)" in out                                   # 15 x 6 x 1
    assert "Budget what-if: $1.00 for 15 prompt(s)" in out


def test_caps_are_options(proj, capsys):
    assert discover("--per-category", "1", "--max-prompts", "3") == 0
    out = capsys.readouterr().out
    assert "3 prompt(s)" in out and "branded-1" in out and "comparison-1" in out \
        and "how-to-1" in out and "local-1" not in out


@pytest.mark.parametrize("args", [["--per-category", "0"], ["--max-prompts", "201"],
                                  ["--runs", "0"], ["--runs", "51"],
                                  ["--min-impressions", "-1"], ["--budget", "0"],
                                  ["--engines", "bing"]])
def test_bad_options_are_refused(proj, capsys, args):
    assert discover(*args) == 2
    assert not (proj["root"] / "out.json").exists()


def test_a_short_local_term_is_refused(proj):
    assert discover("--local-term", "ab") == 2


def test_local_terms_extend_the_cues(proj, capsys):
    (proj["root"] / "q2.csv").write_text(
        "Query,Clicks,Impressions\naccountant in dhaka,3,300\n", encoding="utf-8")
    assert main(["track", "discover", "--gsc-csv", "q2.csv"]) == 1
    assert "No prompts" in capsys.readouterr().out
    assert main(["track", "discover", "--gsc-csv", "q2.csv", "--local-term", "Dhaka"]) == 0
    assert "accountant in dhaka" in capsys.readouterr().out


def test_unsafe_queries_are_counted_but_never_printed(proj, capsys):
    (proj["root"] / "q3.csv").write_text(
        "Query,Clicks,Impressions\nhow to \x1b[2Jpay,3,300\nhow to file,3,300\n",
        encoding="utf-8")
    assert main(["track", "discover", "--gsc-csv", "q3.csv"]) == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and "1 unsafe" in out


# --- writing -------------------------------------------------------------------------------------

def written(root, name="prompts-gen.json"):
    return json.loads((root / name).read_text(encoding="utf-8"))


def test_out_with_yes_writes_the_hand_computed_file_after_the_estimate(proj, capsys):
    assert discover("--out", "prompts-gen.json", "--yes") == 0
    out = capsys.readouterr().out
    assert written(proj["root"]) == EXPECTED
    assert out.index("Cost estimate") < out.index("Will write 15 prompt(s)") \
        < out.index("Wrote ")
    entries = log_entries(proj["root"])
    assert [e["outcome"] for e in entries] == ["approved", "written"]
    assert entries[0]["connector"] == "track-discover"
    assert (proj["root"] / "prompts-gen.json").stat().st_mode & 0o777 == 0o600


def test_the_file_is_read_by_track_ai(proj, capsys):
    assert discover("--out", "prompts-gen.json", "--yes") == 0
    capsys.readouterr()
    assert main(["track", "ai", "--prompts", "prompts-gen.json", "--estimate",
                 "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["estimate"]["prompts"] == 15


def test_non_interactive_without_yes_is_refused(proj, capsys):
    assert discover("--out", "prompts-gen.json") == 2
    cap = capsys.readouterr()
    assert "Cost estimate" in cap.out and "refusing" in cap.err
    assert not (proj["root"] / "prompts-gen.json").exists()
    assert [e["outcome"] for e in log_entries(proj["root"])] == ["refused"]


def test_declining_writes_nothing(proj, capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", Stdin("n\n", tty=True))
    assert discover("--out", "prompts-gen.json") == 1
    assert "Write this? [y/N]" in capsys.readouterr().out
    assert not (proj["root"] / "prompts-gen.json").exists()
    assert [e["outcome"] for e in log_entries(proj["root"])] == ["declined"]


def test_interactive_yes_writes(proj, monkeypatch):
    monkeypatch.setattr("sys.stdin", Stdin("y\n", tty=True))
    assert discover("--out", "prompts-gen.json") == 0
    assert written(proj["root"]) == EXPECTED


def test_confirmation_shows_every_prompt_before_asking(proj, capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", Stdin("n\n", tty=True))
    discover("--out", "prompts-gen.json")
    out = capsys.readouterr().out
    ask = out.index("Write this? [y/N]")
    for p in EXPECTED["prompts"]:
        assert p["text"] in out[:ask]


def test_existing_file_needs_force(proj, capsys):
    target = proj["root"] / "prompts-gen.json"
    old = {"version": 1, "prompts": [{"id": "a-1", "category": "branded", "text": "old"}]}
    target.write_text(json.dumps(old), encoding="utf-8")
    assert discover("--out", "prompts-gen.json", "--yes") == 2
    assert json.loads(target.read_text()) == old
    assert discover("--out", "prompts-gen.json", "--yes", "--force") == 0
    assert "overwrite" in capsys.readouterr().out
    assert written(proj["root"]) == EXPECTED


@pytest.mark.parametrize("content", ["keep me", '{"a": 1}', '{"version": 1, "prompts": []}',
                                     "[]"])
def test_force_never_overwrites_a_file_that_is_not_a_prompt_set(proj, content):
    target = proj["root"] / "notes.json"
    target.write_text(content, encoding="utf-8")
    assert discover("--out", "notes.json", "--yes", "--force") == 2
    assert target.read_text() == content


def test_force_cannot_clobber_project_files(proj):
    cfg = proj["root"] / "omnirank.config.json"
    before = cfg.read_text()
    assert discover("--out", "omnirank.config.json", "--yes", "--force") == 2
    assert cfg.read_text() == before


def test_a_blocked_log_blocks_the_write(proj, capsys, tmp_path):
    state = proj["root"] / ".omnirank"
    state.mkdir()
    (state / "connect-log.jsonl").symlink_to(tmp_path / "elsewhere.jsonl")
    assert discover("--out", "prompts-gen.json", "--yes") == 2
    assert not (proj["root"] / "prompts-gen.json").exists()


def test_absolute_path_inside_the_root_is_allowed(proj):
    sub = proj["root"] / "sub"
    sub.mkdir()
    assert discover("--out", str(sub / "p.json"), "--yes") == 0
    assert written(proj["root"], "sub/p.json") == EXPECTED


@pytest.mark.parametrize("out", [
    "../escape.json", "sub/../../escape.json", "/tmp/omnirank-escape.json", "x.txt", "x",
    ".env.json", ".ENV.json", "package-lock.json", "id_rsa.json", "service-account.json",
    "omnirank.config.json", "OmniRank.Config.json", "package.json", "tsconfig.json",
    "app.config.json", "composer.json", "x.config.js", "x.JSON.txt", "p.json.bak",
    ".GIT/x.json", ".Omnirank/x.json", "NODE_MODULES/x.json",
    "nodir/x.json", ".git/x.json", ".omnirank/x.json", "a b.json", "x\n.json", "",
])
def test_out_paths_are_confined_and_deny_listed(proj, tmp_path, out):
    for d in (".git", ".omnirank", ".GIT", ".Omnirank", "NODE_MODULES"):  # exist: only the deny-list stops them
        (proj["root"] / d).mkdir(exist_ok=True)
    assert discover("--out", out, "--yes") == 2
    assert not (tmp_path / "escape.json").exists()
    assert not Path("/tmp/omnirank-escape.json").exists()
    assert sorted(p.name for p in proj["root"].iterdir()
                  if p.suffix == ".json") == ["omnirank.config.json", "prompts.json"]


def test_dotdot_inside_the_root_is_refused_by_the_dotdot_guard(proj):
    (proj["root"] / "a").mkdir()
    assert discover("--out", "a/../p.json", "--yes") == 2
    assert not (proj["root"] / "p.json").exists()


@pytest.mark.parametrize("d", [".GIT", ".Git", ".OMNIRANK", "Node_Modules"])
def test_case_variants_of_protected_directories_are_refused_by_name(proj, monkeypatch, d):
    # even where the file system is case-sensitive and the samefile check cannot see them
    monkeypatch.setattr(discover_cli, "_same_dir", lambda cur, other: False)
    (proj["root"] / d).mkdir(exist_ok=True)
    assert discover("--out", f"{d}/p.json", "--yes") == 2
    assert not (proj["root"] / d / "p.json").exists()


def test_a_directory_that_is_the_state_dir_under_another_name_is_refused(proj, monkeypatch):
    (proj["root"] / "alias").mkdir()
    (proj["root"] / ".git").mkdir()
    real = discover_cli._same_dir
    monkeypatch.setattr(discover_cli, "_same_dir",
                        lambda cur, other: cur.name == "alias" or real(cur, other))
    assert discover("--out", "alias/p.json", "--yes") == 2
    assert not (proj["root"] / "alias" / "p.json").exists()


def test_absolute_out_through_a_symlinked_prefix_is_not_falsely_refused(proj, tmp_path):
    alias = tmp_path / "alias"
    alias.symlink_to(proj["root"], target_is_directory=True)
    assert main(["track", "discover", "--gsc-csv", "queries.csv", "--root",
                 str(proj["root"].resolve()), "--out", str(alias / "viaalias.json"),
                 "--yes"]) == 0
    assert (proj["root"] / "viaalias.json").exists()


def test_symlinked_directory_or_target_is_refused(proj, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    inside = proj["root"] / "real"
    inside.mkdir()
    (proj["root"] / "link-out").symlink_to(outside)
    (proj["root"] / "link-in").symlink_to(inside)
    (proj["root"] / "file-link.json").symlink_to(outside / "t.json")
    for out in ("link-out/p.json", "link-in/p.json", "file-link.json"):
        assert discover("--out", out, "--yes", "--force") == 2
    assert list(outside.iterdir()) == [] and list(inside.iterdir()) == []


# --- sources -------------------------------------------------------------------------------------

def test_exactly_one_source_is_required(proj, capsys):
    assert main(["track", "discover"]) == 2
    assert main(["track", "discover", "--gsc-csv", "queries.csv", "--property",
                 "https://example.com/"]) == 2


def test_csv_without_a_query_column_is_refused(proj, capsys):
    (proj["root"] / "pages.csv").write_text("Top pages,Clicks\nhttps://a.example/x,3\n",
                                            encoding="utf-8")
    assert main(["track", "discover", "--gsc-csv", "pages.csv"]) == 2
    assert "Query" in capsys.readouterr().err


def test_missing_csv_is_refused(proj, capsys):
    assert main(["track", "discover", "--gsc-csv", "nope.csv"]) == 2
    err = capsys.readouterr().err
    assert "cannot open" in err and "unexpected error" not in err


def test_property_source_reads_search_console_read_only(proj, capsys, monkeypatch):
    monkeypatch.setenv("OMNIRANK_GOOGLE_ACCESS_TOKEN", TOKEN)
    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append(body)
        rows = [{"keys": [q], "clicks": c, "impressions": i, "ctr": c / i, "position": 5.0}
                for q, c, i in [("how to file taxes", 9, 900), ("acme pricing", 5, 400),
                                ("accountant near me", 2, 100)]]
        return httpx.Response(200, json={"rows": rows[body["startRow"]:]})

    proj["rx"].post(QURL).mock(side_effect=handler)
    assert main(["track", "discover", "--property", "https://example.com/", "--out",
                 "p.json", "--yes"]) == 0
    assert seen[0]["dimensions"] == ["query"]
    assert (seen[0]["startDate"], seen[0]["endDate"]) == ("2026-10-30", "2026-11-26")
    assert [(c.request.method, str(c.request.url)) for c in proj["rx"].calls] == [
        ("POST", QURL)] * len(seen)
    assert written(proj["root"], "p.json") == {"version": 1, "prompts": [
        {"id": "branded-1", "category": "branded", "text": "acme pricing"},
        {"id": "how-to-1", "category": "how-to", "text": "how to file taxes?"},
        {"id": "local-1", "category": "local", "text": "accountant near me"}]}
    out = capsys.readouterr().out
    assert out.index("Cost estimate") < out.index("Wrote ")


def test_property_asks_for_the_read_only_scope_only(proj, monkeypatch):
    from omnirank.connect import google_auth
    from omnirank.connect.constants import SCOPE_GSC_READONLY
    monkeypatch.setenv("OMNIRANK_GOOGLE_ACCESS_TOKEN", TOKEN)
    seen = []
    real = google_auth.resolve_token_source

    def spy(scopes, **kw):
        seen.append(list(scopes))
        return real(scopes, **kw)

    monkeypatch.setattr(google_auth, "resolve_token_source", spy)
    proj["rx"].post(QURL).mock(return_value=httpx.Response(200, json={"rows": []}))
    main(["track", "discover", "--property", "https://example.com/"])
    assert seen == [[SCOPE_GSC_READONLY]]


def test_property_is_validated(proj, capsys, monkeypatch):
    monkeypatch.setenv("OMNIRANK_GOOGLE_ACCESS_TOKEN", TOKEN)
    assert main(["track", "discover", "--property", "not a property"]) == 2
    assert not proj["rx"].calls


def test_property_since_and_end(proj, capsys, monkeypatch):
    monkeypatch.setenv("OMNIRANK_GOOGLE_ACCESS_TOKEN", TOKEN)
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"rows": []})

    proj["rx"].post(QURL).mock(side_effect=handler)
    assert main(["track", "discover", "--property", "https://example.com/", "--since", "7d",
                 "--end", "2026-11-20"]) == 1
    assert (seen[0]["startDate"], seen[0]["endDate"]) == ("2026-11-14", "2026-11-20")
    assert "No prompts" in capsys.readouterr().out
    assert main(["track", "discover", "--property", "https://example.com/", "--since",
                 "7x"]) == 2


def test_no_llm_engine_is_ever_called(proj):
    set_keys(proj, "gemini", "anthropic", "openai", "perplexity")
    assert discover("--out", "prompts-gen.json", "--yes") == 0
    assert not proj["rx"].calls
