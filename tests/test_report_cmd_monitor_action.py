import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parents[1]
ACTION = yaml.safe_load((ROOT / "monitor" / "action.yml").read_text())
EXAMPLE = yaml.safe_load((ROOT / "monitor" / "weekly-workflow.example.yml").read_text())


def steps():
    return ACTION["runs"]["steps"]


def test_composite_with_expected_inputs():
    assert ACTION["runs"]["using"] == "composite" and ACTION["name"]
    ins = ACTION["inputs"]
    assert ins["url"]["required"] is True
    assert ins["github-issue"]["default"] == "false"
    assert ins["slack-webhook"].get("required", False) is False
    assert ins["state-dir"]["default"] == ".omnirank/monitor"


def test_no_input_expression_is_interpolated_into_shell():
    """Inputs reach `run:` only through env: (script injection guard)."""
    for step in steps():
        run = step.get("run", "")
        assert "${{" not in run.replace("${{ github.action_path }}", ""), step.get("name")


def test_secrets_only_via_env_never_in_args_or_with():
    envs = [s.get("env", {}) for s in steps()]
    assert any("OMNIRANK_SLACK_WEBHOOK" in e for e in envs)
    assert any("GITHUB_TOKEN" in e for e in envs)
    for step in steps():
        assert "slack-webhook" not in str(step.get("with", {}))
        assert "slack-webhook" not in step.get("run", "")
    shell = "".join(s.get("run", "") for s in steps())
    assert "OMNIRANK_SLACK_WEBHOOK" not in shell.replace('"$OMNIRANK_SLACK_WEBHOOK"', "") \
        or "echo" not in shell                      # the webhook is never echoed


def test_uses_are_version_pinned():
    for step in steps():
        if "uses" in step:
            assert re.fullmatch(r"[\w./-]+@v\d+", step["uses"]), step["uses"]


def test_sends_are_explicit_and_use_the_cli_monitor():
    run = "".join(s.get("run", "") for s in steps())
    assert "omnirank monitor" in run and "--send" in run and "--yes" in run
    assert "omnirank sweep" in run
    assert "--github-issue" in run and "--slack" in run


def test_state_is_cached_between_runs():
    cache = [s for s in steps() if str(s.get("uses", "")).startswith("actions/cache")]
    assert cache and "restore-keys" in cache[0]["with"]


def test_example_workflow_least_privilege_and_weekly():
    assert EXAMPLE["permissions"] == {"contents": "read", "issues": "write"}
    on = EXAMPLE.get("on") or EXAMPLE.get(True)
    assert re.fullmatch(r"\S+ \S+ \S+ \S+ \S+", on["schedule"][0]["cron"])
    job = next(iter(EXAMPLE["jobs"].values()))
    use = [s for s in job["steps"] if "OmniRank/monitor" in str(s.get("uses", ""))]
    assert use and use[0]["with"]["url"]
    assert "slack-webhook" in use[0]["with"] and "secrets." in use[0]["with"]["slack-webhook"]
