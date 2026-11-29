"""Bot classification adapter, privacy scrubbing, IP-range verification and the per-bot
report (`omnirank.logs.bots|privacy|ipranges|analyze`). Expected numbers are hand-counted
from tests/_logs_samples.py."""
from datetime import date

import pytest
from omnirank.logs import analyze, bots, ipranges, parse, privacy

from ._logs_samples import (
    CHATGPT_USER_UA,
    CLAUDE_UA,
    FIREFOX_UA,
    GPT_UA,
    combined_bytes,
)

# --- classification -----------------------------------------------------------------------


@pytest.mark.parametrize("ua,token,purpose", [
    (GPT_UA, "GPTBot", "training"),
    (CLAUDE_UA, "ClaudeBot", "training"),
    (CHATGPT_USER_UA, "ChatGPT-User", "user-fetch"),
    ("Mozilla/5.0 (compatible; OAI-SearchBot/1.0)", "OAI-SearchBot", "search"),
    ("perplexitybot/1.0", "PerplexityBot", "search"),            # case-insensitive
    ("Perplexity-User/1.0", "Perplexity-User", "user-fetch"),
    ("Claude-User/1.0", "Claude-User", "user-fetch"),
    ("CCBot/2.0 (https://commoncrawl.org/faq/)", "CCBot", "training"),
])
def test_known_ai_bots_are_classified(ua, token, purpose):
    bot = bots.classify(ua)
    assert bot is not None and bot.token == token and bot.purpose == purpose


@pytest.mark.parametrize("ua", [
    FIREFOX_UA, "", "NotGPTBot/1.0", "GPTBotty/1.0", "MyClaudeBot-Clone", "X-GPTBot",
    "Google-Extended", "Applebot-Extended/1.0",     # robots.txt control tokens, not UAs
])
def test_non_ai_or_lookalike_user_agents_are_not_classified(ua):
    assert bots.classify(ua) is None


def test_the_taxonomy_comes_through_one_adapter_and_keeps_its_verified_flags():
    table = bots.taxonomy()
    assert {b.token for b in table} >= {"GPTBot", "ClaudeBot", "PerplexityBot"}
    assert all(b.purpose in bots.PURPOSES for b in table)
    assert all(b.source.startswith("https://") for b in table)
    assert bots.taxonomy_checked_on()                   # dated table (data/ai_crawlers.json)
    assert all(isinstance(b.verified, bool) for b in table)


def test_huge_user_agent_is_bounded():
    assert bots.classify(" " * 1_000_000 + "GPTBot/1.0") is None   # beyond the cap
    assert bots.classify("GPTBot/1.0" + "A" * 1_000_000).token == "GPTBot"


# --- privacy ------------------------------------------------------------------------------

@pytest.mark.parametrize("target,keep,want,had_query", [
    ("/blog/a?utm_source=x", False, "/blog/a", True),
    ("/blog/a#frag", False, "/blog/a", False),
    ("/u/jane.doe@example.com/profile", False, "/u/[email]/profile", False),
    ("/u/jane.doe%40example.com", False, "/u/[email]", False),
    ("/reset/9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08", False,
     "/reset/[token]", False),
    ("/s/eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9P",
     False, "/s/[token]", False),
    ("/how-to-configure-nginx-for-ai-crawlers-in-2026", False,
     "/how-to-configure-nginx-for-ai-crawlers-in-2026", False),
    ("/search?q=shoes&token=abc123&page=2", True, "/search?q=shoes&token=[redacted]&page=2",
     True),
    ("/x?email=a%40b.com&Session=1", True, "/x?email=[redacted]&Session=[redacted]", True),
    ("/x?next=jane@example.com", True, "/x?next=[email]", True),
    ("https://example.com/full?x=1", False, "/full", True),
    ("/\x1b[31mred\x07", False, "/?[31mred?", False),
    ("/বাংলা/পাতা", False, "/বাংলা/পাতা", False),
])
def test_paths_are_scrubbed(target, keep, want, had_query):
    assert privacy.clean_target(target, keep_query=keep) == (want, had_query)


def test_very_long_paths_are_capped():
    shown, _ = privacy.clean_target("/" + "a-" * 5000, keep_query=False)
    assert len(shown) <= privacy.MAX_SHOWN + 1 and shown.endswith("…")


def test_bidi_controls_are_neutralised():
    rlo = chr(0x202E)
    shown, _ = privacy.clean_target(f"/a{rlo}b", keep_query=False)
    assert rlo not in shown and shown == "/a?b"


# --- IP ranges ----------------------------------------------------------------------------

def test_ranges_for_one_bot_from_a_text_file(tmp_path):
    f = tmp_path / "gptbot.txt"
    f.write_text("# GPTBot\n203.0.113.0/28\n\n2001:db8::/32\n")
    r = ipranges.IpRanges()
    r.load(f"GPTBot={f}", root=tmp_path)
    assert r.check("GPTBot", "203.0.113.5") == "verified"
    assert r.check("GPTBot", "2001:db8::1") == "verified"
    assert r.check("GPTBot", "203.0.113.99") == "mismatch"
    assert r.check("GPTBot", "-") == "unverifiable"
    assert r.check("ClaudeBot", "203.0.113.5") == "not_checked"


def test_operator_style_json_prefixes(tmp_path):
    f = tmp_path / "ops.json"
    f.write_text('{"creationTime": "x", "prefixes": [{"ipv4Prefix": "198.51.100.0/24"}, '
                 '{"ipv6Prefix": "2001:db8::/32"}]}')
    r = ipranges.IpRanges()
    r.load(f"claudebot={f}", root=tmp_path)                 # token is case-insensitive
    assert r.check("ClaudeBot", "198.51.100.7") == "verified"


def test_combined_json_map_and_text_pairs(tmp_path):
    j = tmp_path / "all.json"
    j.write_text('{"GPTBot": ["203.0.113.0/28"], "PerplexityBot": ["192.0.2.0/24"]}')
    t = tmp_path / "all.txt"
    t.write_text("ClaudeBot 198.51.100.0/24\n")
    r = ipranges.IpRanges()
    r.load(str(j), root=tmp_path)
    r.load(str(t), root=tmp_path)
    assert r.check("PerplexityBot", "192.0.2.4") == "verified"
    assert r.check("ClaudeBot", "198.51.100.4") == "verified"
    assert r.tokens() == ["ClaudeBot", "GPTBot", "PerplexityBot"]


@pytest.mark.parametrize("content,spec_token", [
    ("not-a-cidr\n", "GPTBot"),
    ("203.0.113.0/28\n", "NoSuchBot"),
    ('{"NoSuchBot": ["1.2.3.0/24"]}', None),
    ('{"GPTBot": "1.2.3.0/24"}', None),
    ("GPTBot\n", None),
    ("[", "GPTBot"),
])
def test_bad_ranges_files_are_refused(tmp_path, content, spec_token):
    f = tmp_path / "r.txt"
    f.write_text(content)
    spec = f"{spec_token}={f}" if spec_token else str(f)
    with pytest.raises(ipranges.RangesError):
        ipranges.IpRanges().load(spec, root=tmp_path)


def test_ranges_file_must_be_inside_the_root(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "r.txt"
    outside.write_text("203.0.113.0/28\n")
    with pytest.raises(ipranges.RangesError):
        ipranges.IpRanges().load(f"GPTBot={outside}", root=root)


# --- report -------------------------------------------------------------------------------

def _report(tmp_path, *, ranges=None, keep_query=False, top=10):
    p = tmp_path / "access.log"
    p.write_bytes(combined_bytes())
    agg = analyze.Aggregator(ranges=ranges, keep_query=keep_query, top=top)
    stats = parse.FileStats(str(p))
    for rec in parse.iter_records(p, "auto", parse.Budget(), stats):
        agg.add(rec)
    return agg.report([stats])


def test_report_totals_and_purposes(tmp_path):
    rep = _report(tmp_path)
    assert rep["totals"] == {"lines": 11, "records": 7, "ai_hits": 6, "other_hits": 1,
                             "malformed": 3, "non_request": 0}
    assert rep["by_purpose"] == {"training": 4, "search": 1, "user-fetch": 1}
    assert [b["token"] for b in rep["bots"]] == ["ClaudeBot", "GPTBot", "ChatGPT-User",
                                                  "PerplexityBot"]


def test_report_per_bot_numbers(tmp_path):
    bots_ = {b["token"]: b for b in _report(tmp_path)["bots"]}
    gpt = bots_["GPTBot"]
    assert gpt["hits"] == 2 and gpt["unique_urls"] == 1
    assert gpt["status_codes"] == {"200": 2} and gpt["status_classes"] == {"2xx": 2}
    assert gpt["per_day"] == {"2026-11-01": 2} and gpt["active_days"] == 1
    assert gpt["avg_hits_per_active_day"] == 2.0
    assert gpt["top_paths"] == [{"path": "/blog/a", "hits": 2}]
    assert gpt["wasted"] == {"redirect": 0, "client_error": 0, "server_error": 0,
                             "parameter": 1, "total": 1, "share": 0.5}
    claude = bots_["ClaudeBot"]
    assert claude["per_day"] == {"2026-11-01": 1, "2026-11-02": 1}
    assert claude["status_codes"] == {"301": 1, "404": 1}
    assert claude["wasted"] == {"redirect": 1, "client_error": 1, "server_error": 0,
                                "parameter": 0, "total": 2, "share": 1.0}
    user = bots_["ChatGPT-User"]
    assert user["top_paths"] == [{"path": "/search", "hits": 1}]
    assert user["wasted"]["server_error"] == 1 and user["wasted"]["parameter"] == 1
    assert user["wasted"]["total"] == 1                    # one hit, counted once
    assert user["first_day"] == user["last_day"] == "2026-11-03"


def test_report_claims_are_unverified_by_default(tmp_path):
    rep = _report(tmp_path)
    for b in rep["bots"]:
        assert b["claimed_by_user_agent"] == b["hits"]
        assert b["ip_verification"] == {"verified": 0, "mismatch": 0, "unverifiable": 0,
                                        "not_checked": b["hits"]}
    assert rep["verification"]["method"] == "user-agent only"


def test_report_with_ranges_verifies_and_flags_spoofing(tmp_path):
    good = tmp_path / "good.txt"
    good.write_text("203.0.113.0/28\n")
    bad = tmp_path / "bad.txt"
    bad.write_text("192.0.2.0/24\n")
    r = ipranges.IpRanges()
    r.load(f"GPTBot={good}", root=tmp_path)
    r.load(f"ClaudeBot={bad}", root=tmp_path)
    bots_ = {b["token"]: b for b in _report(tmp_path, ranges=r)["bots"]}
    assert bots_["GPTBot"]["ip_verification"]["verified"] == 2
    assert bots_["ClaudeBot"]["ip_verification"]["mismatch"] == 2
    assert bots_["PerplexityBot"]["ip_verification"]["not_checked"] == 1


def test_report_never_contains_ip_addresses(tmp_path):
    text = repr(_report(tmp_path))
    for ip in ("203.0.113.5", "198.51.100.7", "192.0.2.1", "10.0.0.1", "203.0.113.9"):
        assert ip not in text


def test_keep_query_changes_unique_urls_but_still_redacts(tmp_path):
    bots_ = {b["token"]: b for b in _report(tmp_path, keep_query=True)["bots"]}
    assert bots_["GPTBot"]["unique_urls"] == 2
    assert bots_["ChatGPT-User"]["top_paths"][0]["path"] == "/search?q=[email]&token=[redacted]"


def test_top_limits_most_crawled_paths(tmp_path):
    bots_ = {b["token"]: b for b in _report(tmp_path, top=1)["bots"]}
    assert len(bots_["ClaudeBot"]["top_paths"]) == 1
    assert bots_["ClaudeBot"]["unique_urls"] == 2


def test_record_day_is_a_date():
    rec = parse.Record(ip=None, day=date(2026, 11, 1), method="GET", target="/", status=200,
                       ua="GPTBot/1.0")
    agg = analyze.Aggregator()
    agg.add(rec)
    assert agg.report([])["bots"][0]["per_day"] == {"2026-11-01": 1}
