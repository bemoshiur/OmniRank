"""`omnirank brief` end to end through cli.main: offline SERP file (the tested path), the
paid BYOK path (estimate first, confirmation, log before send) with respx and fake keys,
output-file confinement. No network, no real accounts, no money."""
import io
import json
import shutil
from pathlib import Path

import httpx
import pytest
import respx
from omnirank.brief import fetchpages
from omnirank.cli import main
from omnirank.connect import secrets

FIX = Path(__file__).parent / "fixtures" / "brief"
KEY = "serperFAKEfakeFAKE0123456789abcdef"
SERPER = "https://google.serper.dev/search"
DFS = "https://api.dataforseo.com/v3/serp/google/organic/live/advanced"
PAGES = {"https://a.example/cold-brew": "a1.html", "https://b.example/guide": "a2.html",
         "https://c.example/how": "a3.html", "https://d.example/shoes": "c1.html",
         "https://e.example/best": "c2.html", "https://own.example/running-shoes": "owner.html"}


class Stdin(io.StringIO):
    def __init__(self, text="", tty=False):
        super().__init__(text)
        self._tty = tty

    def isatty(self):
        return self._tty


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    for name in ("serp-serper.json", "serp-generic.json", "serp-dataforseo.json",
                 "owner.html", "sitemap.xml"):
        shutil.copy(FIX / name, root / name)
    monkeypatch.chdir(root)
    monkeypatch.setattr("sys.stdin", Stdin())
    for var in ("SERPER_API_KEY", "DATAFORSEO_CREDENTIALS", "MY_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(fetchpages, "DEFAULT_RESOLVER", lambda host: ["93.184.216.34"])
    secrets.forget_secrets()
    with respx.mock(assert_all_called=False) as rx:
        rx.get(url__regex=r"https://[^/]+/robots\.txt").mock(return_value=httpx.Response(404))
        for url, name in PAGES.items():
            rx.get(url).mock(return_value=httpx.Response(
                200, headers={"Content-Type": "text/html"},
                text=(FIX / name).read_text()))
        yield {"root": root, "rx": rx, "mp": monkeypatch}
    secrets.forget_secrets()


def run(*argv):
    return main(["brief", *argv])


def test_offline_serp_file_brief_markdown(env, capsys):
    assert run("cold brew coffee", "--serp-provider", "file",
               "--serp-file", "serp-serper.json") == 0
    out = capsys.readouterr().out
    assert "# Content brief: cold brew coffee" in out
    assert "| cold brew | 3 of 3 |" in out
    assert "[experimental]" in out and "Is cold brew stronger than iced coffee?" in out


def test_serp_file_alone_implies_the_file_provider_and_json(env, capsys):
    assert run("running shoes", "--serp-file", "serp-generic.json", "--page", "owner.html",
               "--sitemap", "sitemap.xml", "--format", "json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["your_page"]["missing_terms"] == ["fit", "size"]
    assert data["link_targets"][0]["url"] == "https://own.example/running-shoes"
    assert data["evidence"] == "[experimental]"


def test_url_target_is_the_owner_page(env, capsys):
    assert run("https://own.example/running-shoes", "--serp-file", "serp-generic.json",
               "--sitemap", "sitemap.xml", "--format", "json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["query"] == "running shoes"
    assert data["your_page"]["word_count"] == 8
    assert all(t["url"] != "https://own.example/running-shoes" for t in data["link_targets"])


def test_no_fetch_uses_no_pages(env, capsys):
    assert run("cold brew coffee", "--serp-file", "serp-serper.json", "--no-fetch",
               "--format", "json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["pages_analysed"] == 0
    assert not [c for c in env["rx"].calls]


def test_out_file_is_confined_to_the_root(env, capsys):
    root = env["root"]
    assert run("cold brew coffee", "--serp-file", "serp-serper.json", "--out",
               "briefs/cold.md") == 0
    assert (root / "briefs" / "cold.md").read_text().startswith("# Content brief")
    for bad in ("../escape.md", "/tmp/abs.md", ".env", "briefs/cold.md", "x.pem"):
        assert run("cold brew coffee", "--serp-file", "serp-serper.json", "--out", bad) == 2
    (root / "link").symlink_to(root.parent)
    assert run("cold brew coffee", "--serp-file", "serp-serper.json", "--out",
               "link/x.md") == 2
    assert not (root.parent / "x.md").exists()


def test_paid_provider_estimate_only_sends_nothing(env, capsys):
    route = env["rx"].post(SERPER)
    assert run("cold brew coffee", "--serp-provider", "serper", "--estimate") == 0
    out = capsys.readouterr().out
    assert "Cost estimate" in out and "UNVERIFIED" in out
    assert route.call_count == 0


def test_paid_provider_without_key_is_refused_before_sending(env, capsys):
    route = env["rx"].post(SERPER)
    assert run("q", "--serp-provider", "serper", "--yes") == 2
    assert "SERPER_API_KEY" in capsys.readouterr().err and route.call_count == 0


def test_paid_provider_non_tty_without_yes_is_refused_and_logged(env, capsys):
    env["mp"].setenv("SERPER_API_KEY", KEY)
    route = env["rx"].post(SERPER)
    assert run("q", "--serp-provider", "serper") == 2
    assert route.call_count == 0
    log = (env["root"] / ".omnirank" / "connect-log.jsonl").read_text()
    assert '"refused"' in log and KEY not in log


def test_paid_provider_declined_interactively(env, capsys):
    env["mp"].setenv("SERPER_API_KEY", KEY)
    env["mp"].setattr("sys.stdin", Stdin("n\n", tty=True))
    route = env["rx"].post(SERPER)
    assert run("q", "--serp-provider", "serper") == 1
    assert route.call_count == 0


def test_paid_provider_over_max_cost_is_refused(env, capsys):
    env["mp"].setenv("SERPER_API_KEY", KEY)
    route = env["rx"].post(SERPER)
    assert run("q", "--serp-provider", "serper", "--yes", "--max-cost", "0.0001") == 2
    assert "max-cost" in capsys.readouterr().err and route.call_count == 0


def test_paid_provider_with_yes_estimates_logs_then_sends_once(env, capsys):
    env["mp"].setenv("MY_KEY", KEY)
    order = []

    def respond(request):
        log = env["root"] / ".omnirank" / "connect-log.jsonl"
        order.append("approved" in log.read_text())
        return httpx.Response(200, json=json.loads((FIX / "serp-serper.json").read_text()))

    route = env["rx"].post(SERPER).mock(side_effect=respond)
    assert run("cold brew coffee", "--serp-provider", "serper", "--serp-key", "MY_KEY",
               "--yes", "--top", "3") == 0
    captured = capsys.readouterr()
    assert route.call_count == 1 and order == [True]
    assert captured.out.index("Cost estimate") < captured.out.index("# Content brief")
    assert KEY not in captured.out + captured.err
    saved = list((env["root"] / ".omnirank" / "brief").glob("serp-*.json"))
    assert len(saved) == 1 and KEY not in saved[0].read_text()
    log = (env["root"] / ".omnirank" / "connect-log.jsonl").read_text()
    assert KEY not in log and '"sent"' in log


def test_dataforseo_needs_an_explicit_price(env, capsys):
    env["mp"].setenv("DATAFORSEO_CREDENTIALS", "login@example.com:pwFAKE0123456")
    route = env["rx"].post(DFS)
    assert run("q", "--serp-provider", "dataforseo", "--yes") == 2
    assert "--price-per-query" in capsys.readouterr().err and route.call_count == 0


def test_dataforseo_with_price_runs(env, capsys):
    env["mp"].setenv("DATAFORSEO_CREDENTIALS", "login@example.com:pwFAKE0123456")
    route = env["rx"].post(DFS).mock(return_value=httpx.Response(
        200, json=json.loads((FIX / "serp-dataforseo.json").read_text())))
    assert run("চা বানানোর নিয়ম", "--serp-provider", "dataforseo", "--yes",
               "--price-per-query", "0.002", "--no-fetch", "--hl", "bn") == 0
    assert route.call_count == 1
    assert "pwFAKE0123456" not in capsys.readouterr().out


@pytest.mark.parametrize("argv", [
    ["q", "--serp-provider", "file"], ["q", "--top", "0"], ["q", "--top", "500"],
    ["q", "--gl", "usa!"], ["", "--serp-file", "serp-serper.json"],
    ["https://own.example/x"],
])
def test_usage_errors_exit_2(env, capsys, argv):
    assert run(*argv) == 2


def test_hostile_page_text_never_reaches_the_terminal(env, capsys, tmp_path):
    (env["root"] / "evil.json").write_text(json.dumps(
        {"query": "q\x1b[2J", "results": [], "questions": ["what\x07 now?"]}))
    assert run("q", "--serp-file", "evil.json") == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\x07" not in out


@pytest.mark.parametrize("name", ["lower-case", "A;rm", "sk-live-abc"])
def test_serp_key_must_be_a_variable_name_and_is_never_echoed(env, capsys, name):
    route = env["rx"].post(SERPER)
    assert run("q", "--serp-provider", "serper", "--serp-key", name, "--yes") == 2
    err = capsys.readouterr().err
    assert "NAME of an environment variable" in err and name not in err
    assert route.call_count == 0


@pytest.mark.parametrize("name", ["ABCDEF0123456789ABCDEF0123", "AIZASYFAKEFAKE", "YA29_X",
                                  "BEARER_X", "SK_LIVE_ABC", "A" * 64])
def test_secret_looking_serp_key_names_are_refused_without_echo(env, capsys, name):
    env["mp"].setenv(name, "x")
    route = env["rx"].post(SERPER)
    assert run("q", "--serp-provider", "serper", "--serp-key", name, "--yes") == 2
    err = capsys.readouterr().err
    assert name not in err and "looks like a key" in err and route.call_count == 0


def test_unset_serp_key_variable_is_not_echoed(env, capsys):
    assert run("q", "--serp-provider", "serper", "--serp-key", "MY_SERP_KEY", "--yes") == 2
    err = capsys.readouterr().err
    assert "MY_SERP_KEY" not in err and "named by --serp-key is not set" in err
    assert "[REDACTED]" not in err


def test_default_key_message_names_the_default_variable_readably(env, capsys):
    assert run("q", "--serp-provider", "serper", "--yes") == 2
    err = capsys.readouterr().err
    assert "SERPER_API_KEY is not set" in err and "[REDACTED]" not in err


def test_estimate_prints_the_unverified_serper_endpoint_note(env, capsys):
    assert run("q", "--serp-provider", "serper", "--estimate") == 0
    out = capsys.readouterr().out
    assert "X-API-KEY" in out and "UNVERIFIED" in out


def _serper(env, response):
    env["mp"].setenv("SERPER_API_KEY", KEY)
    return env["rx"].post(SERPER).mock(return_value=response)


def test_raw_response_is_saved_before_parsing_and_failure_is_logged(env, capsys):
    _serper(env, httpx.Response(200, json={"searchParameters": {"q": "q"}, "organic": "x"}))
    assert run("q", "--serp-provider", "serper", "--yes", "--no-fetch") == 2
    saved = list((env["root"] / ".omnirank" / "brief").glob("serp-*.json"))
    assert len(saved) == 1 and '"organic": "x"' in saved[0].read_text()
    outcomes = [json.loads(line)["outcome"] for line in
                (env["root"] / ".omnirank" / "connect-log.jsonl").read_text().splitlines()]
    assert outcomes[-2:] == ["approved", "failed"]


def test_any_exception_after_approval_is_logged(env, capsys):
    _serper(env, httpx.Response(200, headers={"Content-Type": "application/json"},
                                content=b"[" * 100_000 + b"]" * 100_000))
    assert run("q", "--serp-provider", "serper", "--yes", "--no-fetch") == 2
    outcomes = [json.loads(line)["outcome"] for line in
                (env["root"] / ".omnirank" / "connect-log.jsonl").read_text().splitlines()]
    assert outcomes[-2:] == ["approved", "failed"]


def test_serper_without_search_parameters_falls_back_to_the_cli_query(env, capsys):
    _serper(env, httpx.Response(200, json={"organic": [{"link": "https://a.example/cold-brew"}]}))
    assert run("cold brew coffee", "--serp-provider", "serper", "--yes", "--no-fetch",
               "--format", "json") == 0
    assert json.loads(capsys.readouterr().out)["query"] == "cold brew coffee"


@pytest.mark.parametrize("bad", [".GIT/x.md", ".OmniRank/x.md", "sub/.Git/x.md"])
def test_out_deny_list_is_case_insensitive(env, capsys, bad):
    assert run("cold brew coffee", "--serp-file", "serp-serper.json", "--out", bad) == 2


def test_brief_text_is_redacted_on_stdout_and_in_out_files(env, capsys):
    (env["root"] / "s.json").write_text(json.dumps(
        {"query": "q", "results": [], "questions": ["is api_key=SUPERSECRETVALUE123 ok?"]}))
    assert run("q", "--serp-file", "s.json") == 0
    assert "SUPERSECRETVALUE123" not in capsys.readouterr().out
    assert run("q", "--serp-file", "s.json", "--out", "b.md") == 0
    assert "SUPERSECRETVALUE123" not in (env["root"] / "b.md").read_text()


def test_json_brief_is_redacted_too(env, capsys):
    (env["root"] / "s.json").write_text(json.dumps(
        {"query": "q", "results": [], "questions": ["is api_key=SUPERSECRETVALUE123 ok?"]}))
    assert run("q", "--serp-file", "s.json", "--format", "json") == 0
    assert "SUPERSECRETVALUE123" not in capsys.readouterr().out
