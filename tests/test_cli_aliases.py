import httpx
import pytest
import respx
from omnirank.cli import WRITE_UNAVAILABLE, _build_parser, main

from tests.test_audit import SITE, mock_site
from tests.test_cli import fixable_repo, mock_fixable_site

AUDIT_NOTICE = 'omnirank: "audit" is now "sweep"; the old name still works for one more release.'
FIX_NOTICE = 'omnirank: "fix" is now "prescribe"; the old name still works for one more release.'


def _run(argv, capsys):
    code = main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


@respx.mock
def test_sweep_matches_audit_stdout_and_exit_code(tmp_path, capsys):
    mock_site()
    out = tmp_path / "r.json"
    old = _run(["audit", SITE, "--out", str(out)], capsys)
    new = _run(["sweep", SITE, "--out", str(out)], capsys)
    assert old[0] == new[0] == 0
    assert old[1] == new[1]


@respx.mock
def test_sweep_matches_audit_on_a_failing_site(tmp_path, capsys):
    mock_site()
    respx.get(f"{SITE}/").mock(return_value=httpx.Response(200, text="<html><body><p>no h1</p></body></html>"))
    out = tmp_path / "r.json"
    old = _run(["audit", SITE, "--out", str(out), "--fail-on", "h1"], capsys)
    new = _run(["sweep", SITE, "--out", str(out), "--fail-on", "h1"], capsys)
    assert old[0] == new[0] == 1
    assert old[1] == new[1]


@respx.mock
def test_prescribe_matches_fix_stdout_and_exit_code(tmp_path, capsys):
    mock_fixable_site()
    root = str(fixable_repo(tmp_path))
    old = _run(["fix", SITE, "--root", root], capsys)
    new = _run(["prescribe", SITE, "--root", root], capsys)
    assert old[0] == new[0] == 1
    assert old[1] == new[1]


@respx.mock
def test_prescribe_json_matches_fix_json(tmp_path, capsys):
    mock_fixable_site()
    root = str(fixable_repo(tmp_path))
    old = _run(["fix", SITE, "--root", root, "--json"], capsys)
    new = _run(["prescribe", SITE, "--root", root, "--json"], capsys)
    assert old[0] == new[0]
    assert old[1] == new[1]


@respx.mock
def test_audit_prints_one_deprecation_line_on_stderr(tmp_path, capsys):
    mock_site()
    _, _, err = _run(["audit", SITE, "--out", str(tmp_path / "r.json")], capsys)
    assert err.splitlines() == [AUDIT_NOTICE]


@respx.mock
def test_sweep_prints_no_deprecation_line(tmp_path, capsys):
    mock_site()
    _, _, err = _run(["sweep", SITE, "--out", str(tmp_path / "r.json")], capsys)
    assert err == ""


@respx.mock
def test_fix_prints_one_deprecation_line_on_stderr(tmp_path, capsys):
    mock_fixable_site()
    _, _, err = _run(["fix", SITE, "--root", str(fixable_repo(tmp_path))], capsys)
    assert err.splitlines() == [FIX_NOTICE]


@respx.mock
def test_prescribe_prints_no_deprecation_line(tmp_path, capsys):
    mock_fixable_site()
    _, _, err = _run(["prescribe", SITE, "--root", str(fixable_repo(tmp_path))], capsys)
    assert err == ""


def test_deprecation_line_comes_before_the_write_refusal(tmp_path, capsys):
    code, _, err = _run(["fix", SITE, "--root", str(tmp_path), "--write"], capsys)
    assert code == 2
    assert err.splitlines()[0] == FIX_NOTICE
    assert WRITE_UNAVAILABLE in err


def test_prescribe_write_is_unavailable_with_the_same_message(tmp_path, capsys):
    code, out, err = _run(["prescribe", SITE, "--root", str(tmp_path), "--write"], capsys)
    assert code == 2
    assert out == ""
    assert err == f"omnirank: {WRITE_UNAVAILABLE}\n"


def test_top_level_help_lists_new_names_and_marks_old_ones_deprecated(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "sweep" in out
    assert "prescribe" in out
    assert 'Deprecated alias of "sweep"' in out
    assert 'Deprecated alias of "prescribe"' in out
    assert "Score a site across SEO/AEO/GEO gates" in out
    assert "Show the diffs OmniRank could apply. Writes nothing." in out


def test_sweep_subcommand_keeps_the_original_audit_flags():
    args = _build_parser().parse_args(["sweep", SITE, "--detail", "--top", "3"])
    assert args.command == "sweep"
    assert args.detail is True
    assert args.top == 3


def test_unknown_command_still_errors():
    with pytest.raises(SystemExit) as exc:
        main(["bogus"])
    assert exc.value.code == 2
