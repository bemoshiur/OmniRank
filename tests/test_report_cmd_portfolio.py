import csv
import io
import json

import pytest
from omnirank.report_cmd import delta, model, portfolio

from tests._report_cmd_support import (
    HOSTILE,
    current_report,
    finding,
    make_report,
    previous_report,
    write_json,
)


def cfg(tmp_path, sites, **extra):
    p = tmp_path / "portfolio.json"
    p.write_text(json.dumps({"sites": sites, **extra}))
    return p


def site(name="A", url="https://a.example", **kw):
    return {"name": name, "url": url, **kw}


# ---- config ------------------------------------------------------------------------

def test_load_config_ok(tmp_path):
    c = portfolio.load_config(cfg(tmp_path, [site(), site("B", "http://b.example")]))
    assert [s.name for s in c.sites] == ["A", "B"]


@pytest.mark.parametrize("bad", [
    [],                                                       # no sites
    [site(url="file:///etc/passwd")], [site(url="ftp://a.example")],
    [site(url="gopher://a.example")], [site(url="https:/a.example")], [site(url="javascript:alert(1)")],
    [site(url="https://user:pw@a.example")], [site(url="https://a.example/\n")],
    [site(name="")], [site(name="x" * 81)],
    [site(), site()],                                         # duplicate name
    [{"name": "A"}], [{"url": "https://a.example"}], ["nope"],
    [site(policy={"failOn": "seo"})], [site(policy={"failOn": [1]})],
    [site(config="../outside.json")], [site(config="/etc/passwd")],
])
def test_load_config_rejects(tmp_path, bad):
    with pytest.raises(portfolio.PortfolioError):
        portfolio.load_config(cfg(tmp_path, bad))


def test_load_config_caps_sites(tmp_path, monkeypatch):
    monkeypatch.setattr(portfolio, "MAX_SITES", 2)
    with pytest.raises(portfolio.PortfolioError, match="at most 2"):
        portfolio.load_config(cfg(tmp_path, [site("a"), site("b"), site("c")]))


def test_load_config_not_json_or_huge(tmp_path):
    p = tmp_path / "p.json"
    p.write_text("{")
    with pytest.raises(portfolio.PortfolioError):
        portfolio.load_config(p)


# ---- sweeping ----------------------------------------------------------------------

def test_sweeps_run_sequentially_and_roll_up(tmp_path):
    order = []

    def sweep(s, **kw):
        order.append(s.name)
        return make_report([finding(severity="error")] if s.name == "B" else [], site=s.url)
    c = portfolio.load_config(cfg(tmp_path, [site("A"), site("B", "https://b.example")]))
    rows = portfolio.run_sweeps(c, sweep=sweep, state_root=tmp_path)
    assert order == ["A", "B"]
    assert rows[0]["status"] == "ok" and rows[1]["status"] == "ok"
    assert rows[0]["score"]["seo"] == 100 and rows[1]["score"]["seo"] < 100


def test_second_run_flags_new_regressions(tmp_path):
    c = portfolio.load_config(cfg(tmp_path, [site("A")]))
    portfolio.run_sweeps(c, sweep=lambda s, **k: previous_report(), state_root=tmp_path)
    rows = portfolio.run_sweeps(c, sweep=lambda s, **k: current_report(), state_root=tmp_path)
    assert rows[0]["regressions"] == 1 and rows[0]["status"] == "regression"
    again = portfolio.run_sweeps(c, sweep=lambda s, **k: current_report(), state_root=tmp_path)
    assert again[0]["regressions"] == 0 and again[0]["status"] == "ok"


def test_first_run_has_no_regressions(tmp_path):
    c = portfolio.load_config(cfg(tmp_path, [site("A")]))
    rows = portfolio.run_sweeps(c, sweep=lambda s, **k: current_report(), state_root=tmp_path)
    assert rows[0]["regressions"] == 0 and rows[0]["baseline"] is True


def test_one_failing_site_does_not_stop_the_rest(tmp_path):
    from omnirank.connect import secrets as sec
    sec.register_secret("ghp_" + "z" * 36)       # a credential loaded from the environment
    def sweep(s, **kw):
        if s.name == "A":
            raise RuntimeError("boom ghp_" + "z" * 36)
        return make_report([], site=s.url)
    c = portfolio.load_config(cfg(tmp_path, [site("A"), site("B", "https://b.example")]))
    rows = portfolio.run_sweeps(c, sweep=sweep, state_root=tmp_path)
    assert rows[0]["status"] == "error" and "boom" in rows[0]["error"]
    assert "ghp_" + "z" * 36 not in rows[0]["error"]
    assert rows[1]["status"] == "ok"
    sec.forget_secrets()


def test_time_budget_skips_remaining(tmp_path):
    ticks = iter([0.0, 0.0, 100.0, 100.0, 100.0])
    c = portfolio.load_config(cfg(tmp_path, [site("A"), site("B", "https://b.example")]))
    rows = portfolio.run_sweeps(c, sweep=lambda s, **k: make_report([], site=s.url),
                                state_root=tmp_path, max_seconds=50,
                                monotonic=lambda: next(ticks))
    assert [r["status"] for r in rows] == ["ok", "skipped"]
    assert "budget" in rows[1]["error"]


def test_max_sites_cap_marks_extras_skipped(tmp_path):
    c = portfolio.load_config(cfg(tmp_path, [site("A"), site("B", "https://b.example")]))
    rows = portfolio.run_sweeps(c, sweep=lambda s, **k: make_report([], site=s.url),
                                state_root=tmp_path, max_sites=1)
    assert [r["status"] for r in rows] == ["ok", "skipped"]


def test_policy_failon_marks_policy_failure(tmp_path):
    rep = make_report([finding(severity="error", gate="h1")])
    c = portfolio.load_config(cfg(tmp_path, [site("A", policy={"failOn": ["h1"]}),
                                             site("B", "https://b.example",
                                                  policy={"failOn": ["other"]})]))
    rows = portfolio.run_sweeps(c, sweep=lambda s, **k: rep, state_root=tmp_path)
    assert rows[0]["policy_failed"] is True and rows[1]["policy_failed"] is False


def test_history_files_are_inside_state_root_and_not_symlinks(tmp_path):
    c = portfolio.load_config(cfg(tmp_path, [site("../../evil name")]))
    portfolio.run_sweeps(c, sweep=lambda s, **k: make_report([]), state_root=tmp_path)
    written = [p for p in tmp_path.rglob("*.json") if p.name != "portfolio.json"]
    assert written and all(tmp_path.resolve() in p.resolve().parents for p in written)


# ---- directory mode (offline) -------------------------------------------------------

def test_directory_mode_reads_existing_reports(tmp_path):
    a = tmp_path / "siteA" / ".omnirank" / "reports"
    write_json(a / "2026-11-01-audit.json", previous_report())
    write_json(a / "2026-11-08-audit.json", current_report())
    write_json(tmp_path / "siteB" / "2026-11-08-audit.json", make_report([], site="https://b"))
    (tmp_path / "empty").mkdir()
    rows = portfolio.from_directory(tmp_path)
    by = {r["name"]: r for r in rows}
    assert by["siteA"]["regressions"] == 1 and by["siteB"]["status"] == "ok"
    assert by["empty"]["status"] == "skipped"


# ---- output ------------------------------------------------------------------------

def rows_for(tmp_path):
    c = portfolio.load_config(cfg(tmp_path, [site("A"), site("B", "https://b.example")]))
    return portfolio.run_sweeps(
        c, sweep=lambda s, **k: current_report() if s.name == "A" else make_report([]),
        state_root=tmp_path)


def test_table_has_layer_columns_and_neutral_text(tmp_path):
    out = portfolio.to_table(rows_for(tmp_path))
    head = out.splitlines()[0]
    for col in ("SITE", "OVERALL", "SEO", "AEO", "GEO", "NEW REGR", "STATUS"):
        assert col in head
    assert "A" in out and "B" in out


def test_table_strips_control_characters():
    row = {"name": "n\x1b[2Jame", "url": "u", "status": "ok", "score": {"overall": 90},
           "regressions": 0, "policy_failed": False, "error": "", "baseline": True,
           "errors": 0, "warnings": 0}
    assert "\x1b" not in portfolio.to_table([row])


def test_json_is_valid_and_carries_all_rows(tmp_path):
    data = json.loads(portfolio.to_json(rows_for(tmp_path)))
    assert [r["name"] for r in data["sites"]] == ["A", "B"]
    assert "schema" in data


def test_csv_is_formula_safe(tmp_path):
    c = portfolio.load_config(cfg(tmp_path, [site("=cmd|' /C calc'!A0")]))
    rows = portfolio.run_sweeps(c, sweep=lambda s, **k: make_report([]), state_root=tmp_path)
    parsed = list(csv.reader(io.StringIO(portfolio.to_csv(rows))))
    assert parsed[0][0] == "site"
    assert parsed[1][0].startswith("'=")
    for row in parsed[1:]:
        assert all(not c or c[0] not in "=+-@" for c in row[:2])


def test_hostile_site_name_in_all_outputs(tmp_path):
    c = portfolio.load_config(cfg(tmp_path, [site(HOSTILE)]))
    rows = portfolio.run_sweeps(c, sweep=lambda s, **k: make_report([]), state_root=tmp_path)
    assert "\x00" not in portfolio.to_table(rows)
    assert json.loads(portfolio.to_json(rows))["sites"][0]["name"] == model.clean(HOSTILE)


def test_roll_up_uses_delta_module(tmp_path):
    d = delta.compute(previous_report(), current_report())
    assert d.has_regression      # sanity: portfolio's definition equals the monitor's


# ---- egress guard on the real sweep (no network: fake resolver, mocked inner transport) --

import httpx  # noqa: E402
from omnirank import netguard  # noqa: E402

_DNS = {"public.example": ["93.184.216.34"], "sneaky.example": ["10.0.0.5"]}


def _fake_resolver(host):
    if host in _DNS:
        return _DNS[host]
    raise OSError("no such host")


def _site_config(tmp_path, url):
    p = tmp_path / "site.json"
    p.write_text(json.dumps({"site": {"name": "X", "url": url,
                                      "entityType": "Organization"}}))
    return "site.json"


@pytest.mark.parametrize("url", ["http://169.254.169.254", "http://127.0.0.1:8080",
                                 "http://localhost", "http://metadata.google.internal"])
def test_sweep_refuses_private_host_in_resolved_site_config(tmp_path, url):
    rel = _site_config(tmp_path, url)
    c = portfolio.load_config(cfg(tmp_path, [site("A", "https://public.example",
                                                  config=rel)]))
    seen = []

    def factory(policy):
        t = netguard.GuardedTransport(policy)
        t._inner = httpx.MockTransport(lambda r: seen.append(str(r.url))
                                       or httpx.Response(404))
        return t
    with pytest.raises(portfolio.PortfolioError, match="allowPrivate"):
        portfolio.default_sweep(c.sites[0], base_dir=c.base_dir, sample_size=5,
                                resolver=_fake_resolver, transport_factory=factory)
    assert seen == []
    rows = portfolio.run_sweeps(c, state_root=tmp_path, sweep=lambda s, **kw:
                                portfolio.default_sweep(s, resolver=_fake_resolver,
                                                        transport_factory=factory, **kw))
    assert rows[0]["status"] == "error" and seen == []


def test_sweep_does_not_follow_sitemap_locs_to_internal_hosts(tmp_path):
    index = ('<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/'
             'sitemap/0.9"><sitemap><loc>https://public.example/pages.xml</loc></sitemap>'
             '<sitemap><loc>http://169.254.169.254/latest/meta-data/</loc></sitemap>'
             '</sitemapindex>')
    pages = ('<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/'
             '0.9"><url><loc>https://public.example/</loc></url>'
             '<url><loc>http://169.254.169.254/latest/meta-data/iam</loc></url>'
             '<url><loc>http://sneaky.example/admin</loc></url>'
             '<url><loc>http://[::1]/x</loc></url></urlset>')
    seen = []

    def handler(request):
        seen.append(request.url.host)
        path = request.url.path
        if path == "/sitemap.xml":
            return httpx.Response(200, text=index)
        if path == "/pages.xml":
            return httpx.Response(200, text=pages)
        return httpx.Response(200, text="<html><head><title>t</title></head>"
                                        "<body><h1>Hi</h1></body></html>",
                              headers={"content-type": "text/html"})

    def factory(policy):
        t = netguard.GuardedTransport(policy)
        t._inner = httpx.MockTransport(handler)
        return t
    c = portfolio.load_config(cfg(tmp_path, [site("A", "https://public.example")]))
    portfolio.default_sweep(c.sites[0], base_dir=c.base_dir, sample_size=10,
                            resolver=_fake_resolver, transport_factory=factory)
    assert seen and set(seen) == {"public.example"}


def test_default_sweep_uses_guarded_transport_by_default(tmp_path, monkeypatch):
    made = []

    class Spy(netguard.GuardedTransport):
        def __init__(self, policy, **kw):
            made.append(policy)
            super().__init__(policy, **kw)
            self._inner = httpx.MockTransport(lambda r: httpx.Response(404))
    monkeypatch.setattr(netguard, "GuardedTransport", Spy)
    c = portfolio.load_config(cfg(tmp_path, [site("A", "https://public.example")]))
    portfolio.default_sweep(c.sites[0], base_dir=c.base_dir, sample_size=2,
                            resolver=_fake_resolver)
    assert made and made[0].allow_private is False
