"""`track ai` prints the improved estimate (breakdown, confidence, assumptions) before any
spend and supports `--budget` what-if. respx, fake keys, no network, nothing sent."""
import json

from omnirank.cli import main

from .test_track_cli import (  # noqa: F401  (fixtures and helpers shared with the CLI tests)
    Stdin,
    env,
    run_dirs,
    set_keys,
)


def test_estimate_prints_breakdown_confidence_and_assumptions(env, capsys):  # noqa: F811
    assert main(["track", "ai", "--prompts", "prompts.json", "--estimate",
                 "--engines", "gemini,perplexity"]) == 0
    out = capsys.readouterr().out
    assert out.index("Cost estimate") < out.index("Per-engine breakdown:") \
        < out.index("Confidence: low") < out.index("\nAssumptions:")
    assert "UNVERIFIED" in out                     # the perplexity price
    assert run_dirs(env["root"]) == []


def test_estimate_json_gains_details_without_changing_existing_keys(env, capsys):  # noqa: F811
    assert main(["track", "ai", "--prompts", "prompts.json", "--estimate", "--json",
                 "--engines", "gemini"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["estimate"]["calls"] == 2 * 1 * 5
    assert {"max_cost_usd", "pricing_warning"} <= set(data)
    d = data["estimate_details"]
    assert d["confidence"]["level"] == "medium"
    assert d["tokens"]["gemini"]["calls"] == 10
    assert any("bytes" in a for a in d["assumptions"])
    assert "budget_what_if" not in data


def test_budget_is_estimate_only_needs_no_key_and_sends_nothing(env, capsys):  # noqa: F811
    rx = env["rx"]
    assert main(["track", "ai", "--prompts", "prompts.json", "--budget", "0.50",
                 "--engines", "gemini"]) == 0
    out = capsys.readouterr().out
    assert "Budget what-if: $0.50 for 2 prompt(s)" in out
    # "What is Acme?" (13 B -> 7 tokens) and the Bengali prompt (95 B -> 48 tokens), gemini
    # overhead 50: in = 57 / 98 tokens; per call 0.01521425 and 0.0152 + ... computed below
    # A 0.01521425; Bengali: 98*0.25e-6 = 0.0000245 + 0.0012 + 0.014 = 0.0152245.
    # One run = 0.03043875; 0.50 / 0.03043875 = 16.43 -> 16 full runs.
    assert "16 full run(s) of all 2 prompt(s) (32 calls)" in out
    assert "Nothing was sent" in out or "nothing was sent" in out.lower()
    assert not rx.calls
    assert run_dirs(env["root"]) == []


def test_budget_json(env, capsys):  # noqa: F811
    assert main(["track", "ai", "--prompts", "prompts.json", "--budget", "0.50", "--json",
                 "--engines", "gemini"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["budget_what_if"]["engines"]["gemini"]["full_runs"] == 16
    assert data["estimate"]["calls"] == 10


def test_bad_budget_is_refused(env, capsys):  # noqa: F811
    for bad in ("0", "-1", "1e3", "abc", ""):
        assert main(["track", "ai", "--prompts", "prompts.json", "--budget", bad,
                     "--engines", "gemini"]) == 2
    assert "--budget" in capsys.readouterr().err


def test_details_are_shown_before_the_spend_question(env, capsys, monkeypatch):  # noqa: F811
    set_keys(env, "gemini")
    monkeypatch.setattr("sys.stdin", Stdin("n\n", tty=True))
    assert main(["track", "ai", "--prompts", "prompts.json", "--engines", "gemini"]) == 1
    out = capsys.readouterr().out
    assert out.index("Per-engine breakdown:") < out.index("Spend this?")
    assert out.index("\nAssumptions:") < out.index("Spend this?")
    assert not env["rx"].calls
    assert run_dirs(env["root"]) == []
