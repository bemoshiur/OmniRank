"""`omnirank logs` end to end through cli.main: four formats (combined, common, Cloudflare,
Vercel gz), malformed/huge/binary lines, root confinement, privacy and exit codes."""
import json
import os

import pytest
from omnirank.cli import main

from ._logs_samples import CLOUDFLARE_TEXT, COMMON_TEXT, VERCEL_TEXT, combined_bytes, gz

IPS = ("203.0.113.5", "203.0.113.6", "198.51.100.7", "198.51.100.1", "192.0.2.1", "10.0.0.1")


@pytest.fixture
def root(tmp_path, monkeypatch):
    r = tmp_path / "logs"
    r.mkdir()
    (r / "access.log").write_bytes(combined_bytes())
    (r / "common.log").write_text(COMMON_TEXT)
    (r / "cf.ndjson").write_text(CLOUDFLARE_TEXT)
    (r / "vercel.ndjson.gz").write_bytes(gz(VERCEL_TEXT.encode()))
    monkeypatch.chdir(r)
    return r


def run(capsys, *argv):
    code = main(list(argv))
    out = capsys.readouterr()
    for ip in IPS:
        assert ip not in out.out and ip not in out.err
    return code, out.out, out.err


def test_all_four_files_json(root, capsys):
    code, out, _ = run(capsys, "logs", "access.log", "common.log", "cf.ndjson",
                       "vercel.ndjson.gz", "--json")
    assert code == 0
    data = json.loads(out)
    assert [f["format"] for f in data["files"]] == ["combined", "common", "cloudflare", "vercel"]
    assert data["files"][3]["compressed"] is True
    # 7 + 2 + 3 + 2 records; AI hits 6 + 0 + 2 + 2; other 1 + 2 + 1
    assert data["totals"]["records"] == 14
    assert data["totals"]["ai_hits"] == 10 and data["totals"]["other_hits"] == 4
    assert data["totals"]["malformed"] == 3 + 0 + 3 + 0
    assert data["totals"]["non_request"] == 1
    assert data["by_purpose"] == {"training": 4, "search": 3, "user-fetch": 3}
    claude_user = next(b for b in data["bots"] if b["token"] == "Claude-User")
    assert claude_user["status_codes"] == {"200": 1, "304": 1}
    assert claude_user["wasted"]["total"] == 0                  # 304 is not waste
    hits = {b["token"]: b["hits"] for b in data["bots"]}
    assert hits == {"GPTBot": 2, "ClaudeBot": 2, "ChatGPT-User": 1, "PerplexityBot": 1,
                    "OAI-SearchBot": 2, "Claude-User": 2}
    assert data["taxonomy"]["checked_on"] and data["taxonomy"]["source"].endswith("ai_crawlers.json")
    assert ("UNVERIFIED" in data["taxonomy"]["note"]) == bool(data["taxonomy"]["unverified"])
    assert any("no user-agent" in n for n in data["notes"])     # the common-format file


def test_text_output_labels_claims_and_privacy(root, capsys):
    code, out, _ = run(capsys, "logs", "access.log")
    assert code == 0
    assert "claimed by user-agent" in out
    assert "GPTBot" in out and "training" in out
    assert "IP addresses are not printed" in out
    assert "/blog/a" in out and "utm_source" not in out
    assert "reverse DNS" in out


def test_ranges_verification_from_the_cli(root, capsys):
    (root / "gptbot.txt").write_text("203.0.113.0/28\n")
    code, out, _ = run(capsys, "logs", "access.log", "--ip-ranges", "GPTBot=gptbot.txt",
                       "--json")
    assert code == 0
    gpt = next(b for b in json.loads(out)["bots"] if b["token"] == "GPTBot")
    assert gpt["ip_verification"]["verified"] == 2


def test_forced_format_and_keep_query(root, capsys):
    code, out, _ = run(capsys, "logs", "access.log", "--format", "combined", "--keep-query",
                       "--json")
    assert code == 0
    user = next(b for b in json.loads(out)["bots"] if b["token"] == "ChatGPT-User")
    assert user["top_paths"][0]["path"] == "/search?q=[email]&token=[redacted]"


def test_wrong_forced_format_counts_everything_malformed(root, capsys):
    code, out, _ = run(capsys, "logs", "access.log", "--format", "cloudflare", "--json")
    assert code == 0
    assert json.loads(out)["totals"]["records"] == 0


def test_undetectable_file_is_a_usage_error(root, capsys):
    (root / "notes.txt").write_text("hello\nworld\n")
    code, _, err = run(capsys, "logs", "notes.txt")
    assert code == 2 and "--format" in err


def test_missing_file_is_a_usage_error(root, capsys):
    code, _, err = run(capsys, "logs", "nope.log")
    assert code == 2 and "nope.log" in err


def test_file_outside_the_root_is_refused(root, tmp_path, capsys):
    outside = tmp_path / "outside.log"
    outside.write_bytes(combined_bytes())
    code, _, err = run(capsys, "logs", str(outside))
    assert code == 2 and "outside" in err
    code, _, err = run(capsys, "logs", "../outside.log")
    assert code == 2


def test_symlinked_log_is_refused(root, tmp_path, capsys):
    os.symlink(root / "access.log", root / "link.log")
    code, _, err = run(capsys, "logs", "link.log")
    assert code == 2 and "symlink" in err


def test_explicit_root(root, tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code, out, _ = run(capsys, "logs", "access.log", "--root", str(root), "--json")
    assert code == 0 and json.loads(out)["totals"]["ai_hits"] == 6


def test_budget_truncation_exits_1(root, capsys):
    code, out, _ = run(capsys, "logs", "access.log", "--max-lines", "2", "--json")
    assert code == 1
    assert json.loads(out)["files"][0]["truncated"]


def test_bad_ranges_file_is_a_usage_error(root, capsys):
    (root / "r.txt").write_text("nonsense\n")
    code, _, err = run(capsys, "logs", "access.log", "--ip-ranges", "GPTBot=r.txt")
    assert code == 2 and "r.txt" in err


@pytest.mark.parametrize("flag,value", [("--top", "-1"), ("--max-lines", "0"),
                                         ("--max-seconds", "0")])
def test_bad_numbers_are_usage_errors(root, capsys, flag, value):
    code, _, _ = run(capsys, "logs", "access.log", flag, value)
    assert code == 2


def test_control_characters_in_paths_are_not_printed(root, capsys):
    (root / "evil.log").write_text(
        '1.2.3.4 - - [01/Nov/2026:10:00:00 +0000] "GET /\x1b]0;pwn\x07 HTTP/1.1" 200 1 "-" '
        '"GPTBot/1.2"\n')
    code, out, _ = run(capsys, "logs", "evil.log")
    assert code == 0 and "\x1b" not in out and "\x07" not in out
