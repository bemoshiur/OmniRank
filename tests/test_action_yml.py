from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parent.parent
ACTION = yaml.safe_load((ROOT / "action.yml").read_text())
CI = (ROOT / ".github" / "workflows" / "ci.yml").read_text()


def test_metadata():
    assert ACTION["name"] == "OmniRank Sweep"
    assert ACTION["description"]
    assert ACTION["runs"]["using"] == "composite"


def test_inputs():
    inputs = ACTION["inputs"]
    assert inputs["url"]["required"] is True
    assert inputs["fail-on"].get("required", False) is False
    assert inputs["sarif"]["default"] == "omnirank.sarif"
    assert inputs["junit"]["default"] == "omnirank.xml"
    assert str(inputs["python-version"]["default"]) == "3.12"


def test_outputs():
    outputs = ACTION["outputs"]
    assert set(outputs) == {"sarif-path", "junit-path"}
    for out in outputs.values():
        assert out["description"] and out["value"]


def test_every_run_step_has_shell():
    steps = ACTION["runs"]["steps"]
    assert steps
    for step in steps:
        if "run" in step:
            assert step.get("shell"), step


def test_installs_from_the_action_checkout_and_runs_sweep():
    text = (ROOT / "action.yml").read_text()
    assert "${{ github.action_path }}/scripts/py" in text
    assert "omnirank sweep" in text
    assert "--sarif" in text and "--junit" in text


def test_no_upload_sarif_inside_the_action():
    assert "upload-sarif" not in (ROOT / "action.yml").read_text()


def test_third_party_actions_use_tags_already_in_ci():
    for step in ACTION["runs"]["steps"]:
        uses = step.get("uses")
        if uses:
            assert uses in CI, f"{uses} is not pinned to a tag already used in ci.yml"


def test_description_fits_the_marketplace_limit():
    # GitHub Marketplace rejects a description of 125 characters or more.
    assert len(ACTION["description"]) < 125
