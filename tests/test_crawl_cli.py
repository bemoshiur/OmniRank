"""`omnirank crawl` command line: exit codes, output files, confinement."""
from __future__ import annotations

import json
import os

import pytest
from omnirank import cli
from omnirank.crawl import runner
from omnirank.mcp_server import EgressPolicy

from ._crawl_site import HOST, SiteTransport, build_site, public_resolver


@pytest.fixture
def fake_net(monkeypatch):
    transport = SiteTransport(build_site())
    monkeypatch.setattr(runner, "_make_transport", lambda policy: transport)
    monkeypatch.setattr(runner, "_make_policy",
                        lambda allow_private, **kw: EgressPolicy(allow_private=allow_private,
                                                           resolver=public_resolver))
    monkeypatch.setattr(runner, "_sleep", lambda s: None)
    return transport


def test_crawl_writes_json_and_prints_a_summary(tmp_path, monkeypatch, capsys, fake_net):
    monkeypatch.chdir(tmp_path)
    code = cli.main(["crawl", f"{HOST}/", "--delay", "0", "--out", "out"])
    assert code == 0
    out = capsys.readouterr().out
    assert "public read-only scan" in out
    assert "pages fetched: 55" in out
    data = json.loads((tmp_path / "out" / "crawl.json").read_text())
    assert data["summary"]["orphans"] == 2
    assert data["generated_on"] == "2026-11-29"


def test_crawl_csv_and_sarif(tmp_path, monkeypatch, fake_net):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["crawl", f"{HOST}/", "--delay", "0", "--out", "o",
                     "--format", "csv"]) == 0
    assert (tmp_path / "o" / "pages.csv").read_text().startswith("url,")
    assert (tmp_path / "o" / "issues.csv").exists()
    assert cli.main(["crawl", f"{HOST}/", "--delay", "0", "--out", "o",
                     "--format", "sarif"]) == 0
    sarif = json.loads((tmp_path / "o" / "crawl.sarif").read_text())
    assert sarif["runs"][0]["results"]


def test_out_outside_the_working_directory_is_refused(tmp_path, monkeypatch, capsys,
                                                      fake_net):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["crawl", f"{HOST}/", "--out", "../escape"]) == 2
    assert "inside the current directory" in capsys.readouterr().err
    assert fake_net.requests == []


def test_out_through_a_symlink_is_refused(tmp_path, monkeypatch, fake_net):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "real").mkdir()
    os.symlink(tmp_path / "real", tmp_path / "link")
    assert cli.main(["crawl", f"{HOST}/", "--out", "link/x"]) == 2
    assert fake_net.requests == []                 # refused before any request
    assert not (tmp_path / "real" / "x").exists()


def test_private_start_url_exits_two_before_any_request(tmp_path, monkeypatch, capsys,
                                                        fake_net):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["crawl", "http://127.0.0.1:8000/"]) == 2
    assert "not a public address" in capsys.readouterr().err
    assert fake_net.requests == []


def test_bad_extract_spec_exits_two(tmp_path, monkeypatch, capsys, fake_net):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["crawl", f"{HOST}/", "--extract", "nope"]) == 2
    assert fake_net.requests == []


def test_render_without_playwright_exits_two_with_guidance(tmp_path, monkeypatch, capsys,
                                                          fake_net):
    import importlib.util
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a: None if name == "playwright" else real(name, *a))
    monkeypatch.chdir(tmp_path)
    assert cli.main(["crawl", f"{HOST}/", "--render", "--render-trusted-site"]) == 2
    err = capsys.readouterr().err
    assert "pip install playwright" in err and "playwright install chromium" in err
    assert fake_net.requests == []


def test_max_is_bounded(tmp_path, monkeypatch, capsys, fake_net):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit):
        cli.main(["crawl", f"{HOST}/", "--max", "0"])
    with pytest.raises(SystemExit):
        cli.main(["crawl", f"{HOST}/", "--max", "100001"])


def test_unreachable_start_page_exits_one(tmp_path, monkeypatch, capsys):
    transport = SiteTransport({"/robots.txt": (404, {}, "")})
    monkeypatch.setattr(runner, "_make_transport", lambda policy: transport)
    monkeypatch.setattr(runner, "_make_policy",
                        lambda allow_private, **kw: EgressPolicy(resolver=public_resolver))
    monkeypatch.setattr(runner, "_sleep", lambda s: None)
    monkeypatch.chdir(tmp_path)
    assert cli.main(["crawl", f"{HOST}/", "--out", "o"]) == 1
    assert "start page" in capsys.readouterr().err
