"""AI-crawler taxonomy (data/ai_crawlers.json), robots.txt per-category state, and the
snippet generator. No network."""
from __future__ import annotations

import json
import re
import time
from importlib import resources
from pathlib import Path
from urllib.robotparser import RobotFileParser

import pytest
from omnirank import crawlers, robots
from omnirank.packs.model import PackError

ROOT = Path(__file__).resolve().parents[1]
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{1,40}")


def states(text):
    a = crawlers.analyse(text)
    return {c["id"]: c["state"] for c in a["categories"]}, a


def tok(a, name):
    for c in (*a["categories"], {"tokens": a["reference"]}):
        for t in c["tokens"]:
            if t["token"] == name:
                return t
    raise KeyError(name)


# --- the data file ------------------------------------------------------------------------------


def test_data_file_is_inside_the_package_and_in_package_data():
    p = resources.files("omnirank") / "data" / "ai_crawlers.json"
    assert p.is_file()
    assert "omnirank/data/ai_crawlers.json" in str(p).replace("\\", "/")
    import tomllib
    py = tomllib.loads((ROOT / "scripts/py/pyproject.toml").read_text())
    globs = py["tool"]["setuptools"]["package-data"]["omnirank"]
    assert any(g in ("data/*.json", "data/ai_crawlers.json") for g in globs)


def test_every_entry_is_complete_dated_and_honest_about_verification():
    t = crawlers.load_taxonomy()
    assert DATE.fullmatch(t.checked_on)
    seen = set()
    for c in t.crawlers:
        assert TOKEN.fullmatch(c.token) and c.token.casefold() not in seen
        seen.add(c.token.casefold())
        assert c.category in crawlers.CATEGORIES and c.scope in ("ai", "reference")
        assert c.operator and c.purpose and c.source_note
        assert c.source_url.startswith("https://")
        assert isinstance(c.verified, bool)
        if c.verified:
            assert DATE.fullmatch(c.checked_on)
        else:
            assert c.checked_on is None
    assert {c.category for c in t.crawlers if c.scope == "ai"} == set(crawlers.CATEGORIES)
    assert any(c.verified for c in t.crawlers) and any(not c.verified for c in t.crawlers)


@pytest.mark.parametrize("mutate", [
    lambda e: e.update(verified=True, checked_on=None),
    lambda e: e.update(checked_on="29/11/2026"),
    lambda e: e.update(source_url="http://x.example/"),
    lambda e: e.update(token="Bad Token"),
    lambda e: e.update(category="everything"),
    lambda e: e.update(verified="yes"),
    lambda e: e.update(verified=False),                  # unverified but still carries a date
    lambda e: e.pop("source_note"),
])
def test_malformed_entries_are_rejected_fail_closed(mutate):
    raw = json.loads((resources.files("omnirank") / "data" / "ai_crawlers.json").read_text())
    mutate(raw["crawlers"][0])
    with pytest.raises(crawlers.TaxonomyError):
        crawlers.parse_taxonomy(raw)


def test_duplicate_tokens_are_rejected():
    raw = json.loads((resources.files("omnirank") / "data" / "ai_crawlers.json").read_text())
    raw["crawlers"].append(dict(raw["crawlers"][0], token=raw["crawlers"][0]["token"].lower()))
    with pytest.raises(crawlers.TaxonomyError):
        crawlers.parse_taxonomy(raw)


def test_classic_search_crawlers_are_reference_only_and_never_in_a_snippet():
    t = {c.token: c for c in crawlers.CRAWLERS}
    for name in ("Googlebot", "Bingbot", "Applebot"):
        assert t[name].scope == "reference"
    s = crawlers.render_snippet({"training": "block", "search": "block", "user": "block"})
    for name in ("Googlebot", "Bingbot", "Applebot\n", "facebookexternalhit"):
        assert f"User-agent: {name}" not in s


def test_verified_entries_name_what_was_read_and_unverified_ones_say_so():
    by = {c.token: c for c in crawlers.CRAWLERS}
    assert by["GPTBot"].verified and by["GPTBot"].checked_on == "2026-11-29"
    assert not by["Bingbot"].verified and "NOT read" in by["Bingbot"].source_note


# --- per-category state ---------------------------------------------------------------------------

R1 = """User-agent: GPTBot
User-agent: ClaudeBot
Disallow: /

User-agent: OAI-SearchBot
Allow: /

User-agent: *
Disallow: /private/
"""


def test_multiple_user_agent_lines_share_one_group():
    _, a = states(R1)
    assert tok(a, "GPTBot")["root_blocked"] is True
    assert tok(a, "ClaudeBot")["root_blocked"] is True
    assert tok(a, "GPTBot")["mentioned"] and not tok(a, "CCBot")["mentioned"]


def test_category_labels_cover_blocked_partial_allowed_not_mentioned():
    s, _ = states(R1)
    assert s["training"] == "partially"        # GPTBot/ClaudeBot blocked, others follow *
    assert s["search"] == "partially"
    assert s["user"] == "not mentioned"
    assert states("User-agent: *\nDisallow:\n")[0]["training"] == "not mentioned"
    every = "\n".join(f"User-agent: {c.token}\nDisallow: /\n" for c in crawlers.CRAWLERS
                      if c.scope == "ai" and c.category == "training")
    assert states(every)[0]["training"] == "blocked"
    ok = "\n".join(f"User-agent: {c.token}\nAllow: /\n" for c in crawlers.CRAWLERS
                   if c.scope == "ai" and c.category == "search")
    assert states(ok)[0]["search"] == "allowed"


def test_specific_group_overrides_star_and_star_applies_otherwise():
    _, a = states("User-agent: *\nDisallow: /\n\nUser-agent: GPTBot\nAllow: /\n")
    assert tok(a, "GPTBot")["root_blocked"] is False
    assert tok(a, "ClaudeBot")["root_blocked"] is True and not tok(a, "ClaudeBot")["mentioned"]


def test_star_block_with_no_mention_is_reported_not_mentioned_but_effective_blocked():
    s, a = states("User-agent: *\nDisallow: /\n")
    assert s["training"] == "not mentioned"
    assert next(c for c in a["categories"] if c["id"] == "training")["effective"] == "blocked"


def test_user_agent_matching_is_case_insensitive():
    _, a = states("user-agent: gptbot\nDISALLOW: /\n")
    assert tok(a, "GPTBot")["root_blocked"] is True and tok(a, "GPTBot")["mentioned"]


def test_longest_match_allow_beats_shorter_disallow_rfc9309():
    _, a = states("User-agent: GPTBot\nDisallow: /\nAllow: /\n")        # tie: Allow wins
    assert tok(a, "GPTBot")["root_blocked"] is False
    _, a = states("User-agent: GPTBot\nAllow: /\nDisallow: /\n")
    assert tok(a, "GPTBot")["root_blocked"] is False
    _, a = states("User-agent: GPTBot\nDisallow: /docs/\nAllow: /docs/pub/\n")
    t = tok(a, "GPTBot")
    assert t["root_blocked"] is False and t["partial"] is True


def test_empty_disallow_means_allowed_not_partial():
    _, a = states("User-agent: GPTBot\nDisallow:\n")
    t = tok(a, "GPTBot")
    assert t["root_blocked"] is False and t["partial"] is False


def test_wildcard_rules_are_partial_not_blocked():
    _, a = states("User-agent: GPTBot\nDisallow: /*.pdf$\n")
    t = tok(a, "GPTBot")
    assert t["root_blocked"] is False and t["partial"] is True


TRICKY = [      # (robots.txt body for GPTBot, root blocked, some paths disallowed)
    ("Disallow: /\nAllow: /\n", False, True),               # tie: Allow wins
    ("Allow: /\nDisallow: /\n", False, True),               # order does not matter
    ("Disallow: /\nAllow: /$\n", False, True),              # longer, root-only Allow
    ("Disallow: /*\n", True, False),
    ("Disallow: *\n", True, False),
    ("Disallow: /$\n", True, False),
    ("Disallow: *$\n", True, False),                         # `*` must be able to consume "/"
    ("Disallow: /*.pdf$\n", False, True),
    ("Disallow: /docs/\nAllow: /docs/pub/\n", False, True),
    ("Disallow: /a\nAllow: /a/b\n", False, True),
    ("Disallow: /\nAllow: /*\n", False, True),              # "/*" is longer than "/"
    ("Disallow: /*$\nAllow: /\n", True, False),             # "/*$" is longer than "/"
    ("Disallow:\nDisallow: /x\n", False, True),
    ("Disallow: *$\n", True, False),                         # "*" then the end anchor
]


@pytest.mark.parametrize("pattern,path,expected", [
    ("/*.pdf$", "/a/b.pdf", True), ("/*.pdf$", "/a.pdfx", False), ("/a$", "/a", True),
    ("/a$", "/a/b", False), ("/a", "/a/b", True), ("/*/x", "/q/x", True), ("/*/x", "/x", False),
    ("*", "/", True), ("*$", "/", True), ("$", "/", False), ("/a*b", "/axxb", True),
])
def test_rule_pattern_matching_is_rfc9309(pattern, path, expected):
    assert crawlers._pattern_matches(pattern, path) is expected


@pytest.mark.parametrize("body,blocked,partial", TRICKY)
def test_root_verdict_is_rfc9309_and_identical_on_every_python(body, blocked, partial,
                                                              monkeypatch):
    text = "User-agent: GPTBot\n" + body
    _, a = states(text)
    t = tok(a, "GPTBot")
    assert (t["root_blocked"], t["partial"]) == (blocked, partial), body
    # simulate Python 3.11-3.13, whose stdlib parser lacks wildcards and longest-match
    monkeypatch.setattr(robots, "matcher_supports_wildcards", lambda: False)
    monkeypatch.setattr(robots, "matcher_supports_longest_match", lambda: False)
    _, b = states(text)
    assert tok(b, "GPTBot") == t
    assert "not evaluated" not in json.dumps(b)


def test_html_instead_of_robots_txt_is_not_evaluated_and_says_why():
    s, a = states("<!doctype html><html><body>Not found</body></html>")
    assert set(s.values()) == {"not evaluated"}
    assert "looks like an HTML page" in tok(a, "GPTBot")["state"]
    assert "looks like an HTML page" in "\n".join(crawlers.format_text(a, {}))
    assert states("# only comments\n")[0]["training"] == "not mentioned"      # parseable, empty


def test_other_directives_between_user_agent_lines_do_not_split_a_group():
    text = ("User-agent: GPTBot\nCrawl-delay: 5\nSitemap: https://s.example/s.xml\n"
            "User-agent: ClaudeBot\nDisallow: /\n")
    _, a = states(text)
    assert tok(a, "GPTBot")["root_blocked"] is True and tok(a, "ClaudeBot")["root_blocked"] is True


def test_mentioned_and_verdict_use_the_same_exact_token_match():
    _, a = states("User-agent: Claude\nDisallow: /\n\nUser-agent: *\nAllow: /\n")
    t = tok(a, "ClaudeBot")
    assert t["mentioned"] is False and t["root_blocked"] is False
    assert t["state"].startswith("no explicit group (follows *)")


def test_vendor_fallbacks_are_labelled_not_silently_applied():
    _, a = states("User-agent: Googlebot\nDisallow: /\n\nUser-agent: *\nAllow: /\n")
    ap = tok(a, "Applebot")
    assert ap["root_blocked"] is False and "falls back to Googlebot" in ap["state"]
    assert "not applied" in ap["state"]
    amz = tok(a, "Amzn-SearchBot")
    assert "falls back to" in amz["state"] and "not applied" in amz["state"]
    assert "falls back" not in tok(a, "GPTBot")["state"]


def test_bom_and_crlf_are_handled():
    text = "﻿User-agent: GPTBot\r\nDisallow: /\r\n\r\nUser-agent: *\r\nAllow: /\r\n"
    _, a = states(text)
    assert tok(a, "GPTBot")["root_blocked"] is True and tok(a, "GPTBot")["mentioned"]


def test_comments_and_garbage_lines_are_ignored():
    _, a = states("# hi\nUser-agent: GPTBot # the bot\nDisallow: / # all\nnonsense\n:::\n")
    assert tok(a, "GPTBot")["root_blocked"] is True


def test_missing_robots_is_stated_not_assumed():
    s, a = states(None)
    assert set(s.values()) == {"no robots.txt"} and a["robots_present"] is False


def test_huge_robots_file_is_bounded_and_flagged():
    filler = "# " + "x" * 60 + "\n"
    text = filler * 800_000 + "User-agent: GPTBot\nDisallow: /\n"       # ~50 MB
    t0 = time.perf_counter()
    _, a = states(text)
    assert time.perf_counter() - t0 < 5
    assert a["truncated"] is True and a["truncated_by"] == "bytes"
    assert "500 KiB" in "\n".join(crawlers.format_text(a, {}))
    assert not tok(a, "GPTBot")["mentioned"]            # past the cap: not read, and said so
    assert len(crawlers.sanitize_robots(text)[0].encode()) <= crawlers.MAX_ROBOTS_BYTES


def test_byte_cap_applies_even_when_the_line_count_is_small():
    text = ("# " + "x" * 998 + "\n") * 1500 + "User-agent: GPTBot\nDisallow: /\n"   # 1.5 MB
    _, a = states(text)
    assert a["truncated"] is True and a["truncated_by"] == "bytes"
    assert not tok(a, "GPTBot")["mentioned"]
    ok = states("User-agent: GPTBot\nDisallow: /\n")[1]
    assert ok["truncated"] is False and ok["truncated_by"] is None
    # RFC 9309 asks for at least 500 KiB: a 400 KiB file with many short lines is read fully
    many = "# c\n" * 100_000 + "User-agent: GPTBot\nDisallow: /\n"
    assert tok(states(many)[1], "GPTBot")["root_blocked"] is True


def test_many_user_agent_lines_are_bounded():
    text = "User-agent: a\n" * 400_000 + "Disallow: /\n"
    t0 = time.perf_counter()
    crawlers.analyse(text)
    assert time.perf_counter() - t0 < 5


def test_bengali_and_unicode_in_robots_do_not_break_parsing():
    _, a = states("# সাইট নীতি\nUser-agent: GPTBot\nDisallow: /বাংলা/\nDisallow: /\n")
    assert tok(a, "GPTBot")["root_blocked"] is True


# --- intent and snippet --------------------------------------------------------------------------


def test_policy_from_config_maps_user_fetch_and_rejects_garbage():
    assert crawlers.policy_from_config(
        {"training": "block", "search": "allow", "userFetch": "allow"}
    ) == {"training": "block", "search": "allow", "user": "allow"}
    assert crawlers.policy_from_config(None) == {}
    with pytest.raises(PackError):
        crawlers.policy_from_config({"training": "maybe"})
    with pytest.raises(PackError):
        crawlers.policy_from_config({"bogus": "block"})


def test_mismatch_only_for_configured_categories():
    _, a = states("User-agent: GPTBot\nDisallow: /\n")
    assert crawlers.intent_mismatches(a, {}) == []
    m = crawlers.intent_mismatches(a, {"training": "allow"})
    assert [x["category"] for x in m] == ["training"] and "GPTBot" in m[0]["detail"]
    assert crawlers.intent_mismatches(a, {"search": "allow"}) == []
    # block intent with nothing blocking it is a mismatch too
    assert crawlers.intent_mismatches(a, {"search": "block"})[0]["category"] == "search"
    # matching intent -> no mismatch
    every = "\n".join(f"User-agent: {c.token}\nDisallow: /\n" for c in crawlers.CRAWLERS
                      if c.scope == "ai" and c.category == "training")
    assert crawlers.intent_mismatches(states(every)[1], {"training": "block"}) == []


def test_unevaluated_robots_never_produce_a_mismatch():
    _, a = states("<html>nope</html>")
    assert crawlers.intent_mismatches(a, {"training": "block"}) == []


def test_snippet_is_none_without_choices():
    assert crawlers.render_snippet({}, R1) is None


def test_block_and_allow_groups_and_star_rules_are_copied_into_allow_groups():
    s = crawlers.render_snippet({"training": "block", "search": "allow"}, R1)
    groups = [g for g in s.split("\n\n") if "User-agent:" in g]
    train = next(g for g in groups if "User-agent: GPTBot" in g)
    search = next(g for g in groups if "User-agent: OAI-SearchBot" in g)
    assert train.rstrip().endswith("Disallow: /")
    assert "Disallow: /private/" in search and search.rstrip().endswith("Allow: /")
    assert "ChatGPT-User" not in s                       # no choice for 'user': no rule


def _agreeing(snippet, original, token, path, expected_blocked):
    combined = original + "\n\n" + snippet
    rp = RobotFileParser()
    rp.parse(combined.splitlines())
    assert (not rp.can_fetch(token, "https://s.example" + path)) is expected_blocked, (
        "urllib.robotparser", token, path)
    v = robots.disallowed_urls(combined, ["https://s.example" + path], token)
    if v.evaluated:                                       # it may refuse on 3.11-3.13
        assert bool(v.disallowed) is expected_blocked, ("omnirank.robots", token, path)


R2 = "User-agent: *\nDisallow: /private/\n"


def test_both_parsers_agree_on_the_generated_snippet():
    snippet = crawlers.render_snippet({"training": "block", "search": "allow",
                                       "user": "allow"}, R2)
    for c in crawlers.CRAWLERS:
        if c.scope != "ai":
            continue
        if c.category == "training":
            for p in ("/", "/a"):
                _agreeing(snippet, R2, c.token, p, True)
        else:
            _agreeing(snippet, R2, c.token, "/", False)
            _agreeing(snippet, R2, c.token, "/private/x", True)    # * rule preserved
            _agreeing(snippet, R2, c.token, "/open", False)


def test_snippet_without_star_rules_falls_back_to_allow_all_and_says_to_check():
    s = crawlers.render_snippet({"search": "allow"}, None)
    assert "Allow: /" in s and "none was found" in s


def test_snippet_header_shows_verification_per_token(monkeypatch):
    s = crawlers.render_snippet({"training": "block"}, R1)
    assert "GPTBot: verified 2026-11-29" in s
    fake = crawlers.Crawler("FakeBot", "Acme", "training", "ai", False, "x", "unknown",
                            "https://x.example/", None, False, "not read")
    monkeypatch.setattr(crawlers, "CRAWLERS", (*crawlers.CRAWLERS, fake))
    s = crawlers.render_snippet({"training": "block"}, R1)
    assert "FakeBot: UNVERIFIED" in s and "User-agent: FakeBot" in s


def test_snippet_states_it_is_advisory_and_stdout_only():
    s = crawlers.render_snippet({"training": "block"}, R1).lower()
    assert "advisory" in s and "stdout" in s and "server logs" in s


# --- no blind recommendation ----------------------------------------------------------------------

BANNED = ("should block", "should allow", "we recommend", "you should", "recommended",
          "best practice", "must block", "must allow")


def test_undecided_output_shows_tradeoffs_and_no_recommendation():
    a = crawlers.analyse(R1)
    text = "\n".join(crawlers.format_text(a, {}))
    low = text.lower()
    for cat in crawlers.CATEGORIES:
        assert crawlers.TRADEOFFS[cat]["if_allowed"] in text
        assert crawlers.TRADEOFFS[cat]["if_blocked"] in text
    assert "does not recommend" in low and "server logs" in low and "advisory" in low
    for phrase in BANNED:
        assert phrase not in low, phrase
    blob = json.dumps(crawlers.TRADEOFFS).lower() + json.dumps(crawlers.describe(R1, "r")).lower()
    for phrase in BANNED:
        assert phrase not in blob, phrase


def test_unverified_markers_are_visible_in_text_and_json():
    a = crawlers.analyse(R1)
    text = "\n".join(crawlers.format_text(a, {}))
    assert "GPTBot [verified 2026-11-29]" in text
    assert "Bingbot [UNVERIFIED]" in text
    d = crawlers.describe(R1, "robots.txt")
    flat = {t["token"]: t for c in d["categories"] for t in c["tokens"]}
    assert flat["GPTBot"]["verified"] is True and flat["GPTBot"]["checked_on"] == "2026-11-29"
    ref = {t["token"]: t for t in d["reference"]}
    assert ref["Bingbot"]["verified"] is False
    assert d["table_checked_on"] == "2026-11-29" and d["table_verified"] is False


# --- allow snippets must really allow, and merge warnings ---------------------------------------

ORIGINALS = [
    "User-agent: *\nDisallow: /private/\n",
    "User-agent: *\nDisallow: /\n",
    "User-agent: *\nDisallow: /\nAllow: /public/\n",
    "User-agent: *\nAllow: /\n",
    "",
]


@pytest.mark.parametrize("original", ORIGINALS)
@pytest.mark.parametrize("choice", ["allow", "block"])
def test_snippet_appended_to_robots_txt_matches_the_owners_choice(original, choice):
    choices = {"training": choice, "search": choice, "user": choice}
    snippet = crawlers.render_snippet(choices, original)
    combined = original + "\n\n" + snippet
    a = crawlers.analyse(combined)
    assert crawlers.intent_mismatches(a, choices) == [], (original, choice)
    for c in crawlers.CRAWLERS:
        if c.scope != "ai":
            continue
        rp = RobotFileParser()
        rp.parse(combined.splitlines())
        if robots.matcher_supports_longest_match():      # stdlib is only RFC-correct on 3.14+
            assert (not rp.can_fetch(c.token, "https://s.example/")) is (choice == "block")
        v = robots.disallowed_urls(combined, ["https://s.example/"], c.token)
        if v.evaluated:
            assert bool(v.disallowed) is (choice == "block"), (c.token, original, choice)


def test_allow_group_keeps_other_star_rules_and_explains_a_dropped_root_disallow():
    original = "User-agent: *\nDisallow: /\nAllow: /public/\nDisallow: /tmp/\n"
    s = crawlers.render_snippet({"search": "allow"}, original)
    group = next(g for g in s.split("\n\n") if "User-agent: OAI-SearchBot" in g)
    assert "Disallow: /tmp/" in group and "Allow: /public/" in group
    assert "Disallow: /\n" not in group + "\n" and group.rstrip().endswith("Allow: /")
    assert "disallows the whole site" in s and "NOT repeated" in s


def test_snippet_warns_that_existing_groups_merge_and_names_them():
    original = "User-agent: GPTBot\nDisallow: /*\n\nUser-agent: *\nAllow: /\n"
    s = crawlers.render_snippet({"training": "allow"}, original)
    assert "MERGE" in s and "GPTBot" in s.split("Existing groups")[1].splitlines()[0]
    # and the merge really is a problem: re-analysis shows the old block still applies
    combined = original + "\n\n" + s
    assert crawlers.intent_mismatches(crawlers.analyse(combined), {"training": "allow"})
    assert "Existing groups" not in crawlers.render_snippet({"training": "allow"}, "")


def test_group_with_crawl_delay_between_user_agent_lines_in_the_snippet_original_still_ok():
    original = "User-agent: *\nCrawl-delay: 2\nDisallow: /private/\n"
    s = crawlers.render_snippet({"training": "allow"}, original)
    assert "Crawl-delay" not in s          # only Allow/Disallow lines are copied


def test_advisory_note_points_to_omnirank_logs_not_a_missing_roadmap_item():
    note = crawlers.ADVISORY_NOTE
    assert "omnirank logs" in note
    assert "not built" not in note and "roadmap item 20" not in note
    low = note.lower()
    assert "claimed user-agent" in low and "ip ranges" in low
    assert "not built" not in (crawlers.__doc__ or "")


def test_crawler_policy_doc_points_to_omnirank_logs():
    from pathlib import Path
    doc = (Path(__file__).resolve().parents[1] / "docs" / "crawler-policy.md").read_text()
    assert "omnirank logs" in doc and "is not built" not in doc


def test_snippet_points_to_omnirank_logs():
    s = crawlers.render_snippet({"training": "block"}, R1)
    assert "omnirank logs" in s and "does not read logs" not in s
