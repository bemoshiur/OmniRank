import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GH = ROOT / ".github"

REQUIRED = ["CONTRIBUTING.md", "CODE_OF_CONDUCT.md", "SECURITY.md", "SUPPORT.md",
            "PULL_REQUEST_TEMPLATE.md"]
TEMPLATES = ["bug_report.yml", "feature_request.yml", "adapter_request.yml", "config.yml"]


@pytest.mark.parametrize("name", REQUIRED)
def test_health_file_exists_and_has_content(name):
    path = GH / name
    assert path.exists(), f"{name} missing"
    assert len(path.read_text()) > 200


@pytest.mark.parametrize("name", TEMPLATES)
def test_issue_template_exists(name):
    assert (GH / "ISSUE_TEMPLATE" / name).exists()


def test_issue_templates_are_valid_yaml():
    yaml = pytest.importorskip("yaml")
    for name in TEMPLATES:
        yaml.safe_load((GH / "ISSUE_TEMPLATE" / name).read_text())


def test_security_policy_names_a_contact():
    assert "ticonsys.com" in (GH / "SECURITY.md").read_text()


def test_contributing_forbids_fabricated_data():
    body = (GH / "CONTRIBUTING.md").read_text()
    assert "fabricat" in body.lower()


def test_new_community_files_exist_and_have_content():
    for rel in ["GOVERNANCE.md", "ROADMAP.md", "docs/good-first-issues.md", ".github/labels.yml"]:
        path = ROOT / rel
        assert path.exists(), f"{rel} missing"
        assert len(path.read_text()) > 500, f"{rel} is trivial"


def test_labels_yml_parses_with_unique_names():
    yaml = pytest.importorskip("yaml")
    labels = yaml.safe_load((GH / "labels.yml").read_text())
    names = [label["name"] for label in labels]
    assert len(names) == len(set(names))
    for label in labels:
        assert set(label) == {"name", "color", "description"}
        assert len(label["color"]) == 6
    required = {"bug", "enhancement", "good first issue", "help wanted", "documentation",
                "adapter", "schema", "aeo", "connectors", "ci", "security", "breaking",
                "wontfix", "question"}
    assert required <= set(names)


def test_good_first_issues_page_links_real_issues():
    # The tasks are real GitHub issues now (opened 2026-11-29), each with a number that links
    # to it. The page must not go back to calling them drafts.
    body = (ROOT / "docs" / "good-first-issues.md").read_text()
    links = re.findall(r"\[#(\d+)\]\(https://github\.com/bemoshiur/OmniRank/issues/(\d+)\)", body)
    assert len(links) >= 7
    assert all(label == number for label, number in links)
    assert "drafts" not in body.lower()
    template = ROOT / ".github" / "ISSUE_TEMPLATE" / "good_first_issue.yml"
    assert "good first issue" in template.read_text()


def test_roadmap_states_no_guarantee_and_governance_makes_no_promises():
    roadmap = (ROOT / "ROADMAP.md").read_text()
    assert "Nothing here is a guarantee" in roadmap
    for tag in ["[standard]", "[guideline]", "[correlational]", "[experimental]"]:
        assert tag in roadmap
    governance = (ROOT / "GOVERNANCE.md").read_text()
    assert "guarantee" not in governance.lower()
    assert "guarantee" not in roadmap.replace("Nothing here is a guarantee", "").lower()
    assert "ticonsys.com" in governance
