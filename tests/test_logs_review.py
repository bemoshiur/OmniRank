"""Review findings for `omnirank logs`: bounded auto-detection, bounded per-bot path
tracking, Vercel request de-duplication, IPv4-mapped addresses, product-token matching,
stricter privacy, range-file hardening, FIFO/device inputs, time budget on huge lines."""
import json
import os
import time
import tracemalloc
from datetime import date

import pytest
from omnirank.cli import main
from omnirank.logs import analyze, bots, ipranges, parse, privacy
from omnirank.logs.paths import PathError, confined

from ._logs_samples import CLOUDFLARE_TEXT, COMBINED_LINES


def read(path, fmt="auto", **budget):
    stats = parse.FileStats(str(path))
    return list(parse.iter_records(path, fmt, parse.Budget(**budget), stats)), stats


def line(n, ua="GPTBot/1.2", status=200, path=None):
    return (f'203.0.113.5 - - [01/Nov/2026:10:00:{n % 60:02d} +0000] '
            f'"GET {path or f"/p/{n}"} HTTP/1.1" {status} 1 "-" "{ua}"')


# --- (1) bounded auto-detection ------------------------------------------------------------

def test_junk_first_file_gives_up_after_the_line_cap(tmp_path):
    p = tmp_path / "junk.log"
    p.write_text("not a log line\n" * 5000 + "\n".join(line(i) for i in range(10)) + "\n")
    with pytest.raises(parse.LogFormatError, match="first"):
        read(p)


def test_binary_junk_first_file_gives_up_after_the_line_cap(tmp_path):
    p = tmp_path / "bin.log"
    p.write_bytes(b"\xff\xfe junk\n" * 100_000 + line(1).encode() + b"\n")
    stats = parse.FileStats(str(p))
    with pytest.raises(parse.LogFormatError):
        list(parse.iter_records(p, "auto", parse.Budget(), stats))
    assert stats.bytes_read <= parse.DETECT_MAX_BYTES + parse.MAX_LINE_BYTES


def test_detection_stops_at_the_byte_cap(tmp_path):
    p = tmp_path / "wide.log"
    p.write_bytes((b"\xff" * 3000 + b"\n") * 1900)           # 5.7 MB, under the line cap
    stats = parse.FileStats(str(p))
    with pytest.raises(parse.LogFormatError):
        list(parse.iter_records(p, "auto", parse.Budget(), stats))
    assert stats.bytes_read <= parse.DETECT_MAX_BYTES + parse.MAX_LINE_BYTES


def test_binary_and_blank_lines_seen_while_detecting_are_counted(tmp_path):
    p = tmp_path / "mixed.log"
    p.write_bytes(b"\xff\xfe\n" * 5 + b"\n" * 3
                  + "\n".join(line(i) for i in range(10)).encode() + b"\n")
    records, stats = read(p)
    assert len(records) == 10 and stats.lines == 18 and stats.blank == 3
    assert dict(stats.malformed) == {"binary": 5}


def test_reading_resumes_after_detection(tmp_path):
    p = tmp_path / "long.log"
    p.write_text("\n".join(line(i) for i in range(120)) + "\n")
    records, stats = read(p)
    assert len(records) == 120 and stats.lines == 120 and stats.truncated is None


def test_budget_hit_during_detection_still_reports_what_was_read(tmp_path):
    p = tmp_path / "long.log"
    p.write_text("\n".join(line(i) for i in range(120)) + "\n")
    records, stats = read(p, max_lines=10)
    assert len(records) == 10 and stats.truncated and "line" in stats.truncated


# --- (2) bounded per-bot path tracking ------------------------------------------------------

def _rec(path, ua="GPTBot/1.2", status=200):
    return parse.Record(ip=None, day=date(2026, 11, 1), method="GET", target=path,
                        status=status, ua=ua)


def test_distinct_paths_are_capped_and_overflow_is_counted():
    agg = analyze.Aggregator(max_paths=1000)
    for _ in range(5):
        agg.add(_rec("/hot"))
    for i in range(20_000):
        agg.add(_rec(f"/u/{i}"))
    agg.add(_rec("/hot"))
    gpt = agg.report([])["bots"][0]
    assert gpt["hits"] == 20_006
    assert gpt["unique_urls"] == 1000 and gpt["unique_urls_capped"] is True
    assert gpt["untracked_path_hits"] == 20_000 - 999
    assert gpt["top_paths"][0] == {"path": "/hot", "hits": 6}


def test_default_cap_and_uncapped_report():
    assert analyze.MAX_TRACKED_PATHS == 100_000
    agg = analyze.Aggregator()
    agg.add(_rec("/a"))
    gpt = agg.report([])["bots"][0]
    assert gpt["unique_urls_capped"] is False and gpt["untracked_path_hits"] == 0


def test_memory_stays_bounded_with_millions_of_distinct_urls_in_shape():
    agg = analyze.Aggregator(max_paths=1000)
    for i in range(2000):                                      # warm up to the cap
        agg.add(_rec(f"/warm/{i}"))
    tracemalloc.start()
    base = tracemalloc.get_traced_memory()[0]
    for i in range(200_000):
        agg.add(_rec(f"/distinct/{i}/{'x' * 40}"))
    grown = tracemalloc.get_traced_memory()[1] - base
    tracemalloc.stop()
    assert grown < 2_000_000                                    # bytes; uncapped is ~40 MB


def test_text_output_says_capped(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(analyze, "MAX_TRACKED_PATHS", 3)
    (tmp_path / "a.log").write_text("\n".join(line(i) for i in range(10)) + "\n")
    monkeypatch.chdir(tmp_path)
    assert main(["logs", "a.log"]) == 0
    assert ">= 3 unique URL(s) (capped)" in capsys.readouterr().out


# --- (3) Vercel: one request, one hit --------------------------------------------------------

def _vercel(**kw):
    proxy = {"timestamp": 1794042000000, "method": "GET", "path": "/p", "host": "x.vercel.app",
             "userAgent": ["GPTBot/1.2"], "statusCode": 200, "clientIp": "198.51.100.1"}
    proxy.update(kw.pop("proxy", {}))
    for k in [k for k, v in proxy.items() if v is None]:
        del proxy[k]
    d = {"id": kw.pop("id", "1"), "source": "lambda", "timestamp": 1794042000000,
         "proxy": proxy}
    d.update(kw)
    return json.dumps(d)


def test_function_output_lines_of_one_request_count_once(tmp_path):
    p = tmp_path / "v.ndjson"
    p.write_text("\n".join([
        _vercel(id="1", requestId="req-a", message="log 1"),
        _vercel(id="2", requestId="req-a", message="log 2"),
        _vercel(id="3", requestId="req-a", message="log 3"),
        _vercel(id="4", requestId="req-b", proxy={"path": "/q"}),
        _vercel(id="5", source="static", proxy={"vercelId": "sfo1::z", "path": "/s"}),
        _vercel(id="6", source="static", proxy={"vercelId": "sfo1::z", "path": "/s"}),
    ]) + "\n")
    records, stats = read(p)
    assert stats.format == "vercel"
    assert [r.target for r in records] == ["/p", "/q", "/s"]
    assert stats.duplicates == 3 and stats.as_dict()["duplicates"] == 3


def test_vercel_lines_without_a_status_or_minus_one_are_non_request(tmp_path):
    p = tmp_path / "v.ndjson"
    p.write_text("\n".join([
        _vercel(id="1", requestId="a"),
        _vercel(id="2", requestId="b", proxy={"statusCode": None}),     # streaming runtime log
        _vercel(id="3", requestId="c", proxy={"statusCode": -1}),       # background ISR
    ]) + "\n")
    records, stats = read(p)
    assert len(records) == 1 and stats.non_request == 2 and not stats.malformed


def test_vercel_dedupe_set_is_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(parse, "MAX_DEDUPE_KEYS", 2)
    p = tmp_path / "v.ndjson"
    p.write_text("\n".join(_vercel(id=str(i), requestId=r)
                           for i, r in enumerate(["a", "b", "c", "c", "a"])) + "\n")
    records, stats = read(p, fmt="vercel")
    assert stats.dedupe_capped is True
    assert stats.duplicates == 1 and len(records) == 4      # 'a' again is no longer known


# --- (4) IPv4-mapped IPv6 -------------------------------------------------------------------

@pytest.mark.parametrize("cidr,ip", [
    ("203.0.113.0/28", "::ffff:203.0.113.5"),
    ("::ffff:203.0.113.0/124", "203.0.113.5"),
    ("::ffff:203.0.113.0/124", "::ffff:203.0.113.5"),
])
def test_ipv4_mapped_addresses_are_compared_as_ipv4(tmp_path, cidr, ip):
    f = tmp_path / "r.txt"
    f.write_text(cidr + "\n")
    r = ipranges.IpRanges()
    r.load(f"GPTBot={f}", root=tmp_path)
    assert r.check("GPTBot", ip) == "verified"
    assert r.check("GPTBot", "::ffff:198.51.100.1") == "mismatch"


# --- (9) ranges hardening -------------------------------------------------------------------

@pytest.mark.parametrize("cidr", ["0.0.0.0/0", "::/0", "::ffff:0.0.0.0/96"])
def test_match_everything_ranges_are_refused(tmp_path, cidr):
    f = tmp_path / "r.txt"
    f.write_text(f"203.0.113.0/28\n{cidr}\n")
    with pytest.raises(ipranges.RangesError, match="every address"):
        ipranges.IpRanges().load(f"GPTBot={f}", root=tmp_path)


def test_each_ranges_file_must_contain_ranges(tmp_path):
    good = tmp_path / "good.txt"
    good.write_text("203.0.113.0/28\n")
    empty = tmp_path / "empty.txt"
    empty.write_text("# nothing\n")
    r = ipranges.IpRanges()
    r.load(f"GPTBot={good}", root=tmp_path)
    with pytest.raises(ipranges.RangesError, match="no ranges"):
        r.load(f"ClaudeBot={empty}", root=tmp_path)


def test_large_range_sets_check_fast_without_rereading_the_taxonomy(tmp_path, monkeypatch):
    f = tmp_path / "big.txt"
    f.write_text("\n".join(f"10.{i // 256}.{i % 256}.0/24" for i in range(40_000)) + "\n")
    r = ipranges.IpRanges()
    r.load(f"GPTBot={f}", root=tmp_path)
    calls = []
    real = bots.taxonomy
    monkeypatch.setattr(bots, "taxonomy", lambda: calls.append(1) or real())
    started = time.perf_counter()
    for i in range(20_000):
        r.check("GPTBot", f"10.{(i * 7) % 160}.{i % 256}.9")
        r.check("GPTBot", "192.0.2.1")
    assert time.perf_counter() - started < 1.0
    assert calls == []
    assert r.check("GPTBot", "10.156.63.1") == "verified"      # range 39999
    assert r.check("GPTBot", "10.156.64.1") == "mismatch"


def test_overlapping_and_nested_ranges_are_merged_correctly(tmp_path):
    f = tmp_path / "r.txt"
    f.write_text("10.0.0.0/8\n10.1.0.0/16\n10.255.255.0/24\n")
    r = ipranges.IpRanges()
    r.load(f"GPTBot={f}", root=tmp_path)
    assert r.check("GPTBot", "10.200.0.1") == "verified"
    assert r.check("GPTBot", "11.0.0.1") == "mismatch"


def test_text_pairs_do_not_reread_the_taxonomy_per_line(tmp_path, monkeypatch):
    f = tmp_path / "pairs.txt"
    f.write_text("\n".join(f"GPTBot 10.{i // 256}.{i % 256}.0/24" for i in range(500)) + "\n")
    calls = []
    real = bots.taxonomy
    monkeypatch.setattr(bots, "taxonomy", lambda: calls.append(1) or real())
    ipranges.IpRanges().load(str(f), root=tmp_path)
    assert len(calls) <= 1


# --- (6) FIFO / device inputs ---------------------------------------------------------------

def test_a_fifo_is_not_a_regular_file(tmp_path):
    if not hasattr(os, "mkfifo"):
        pytest.skip("mkfifo not supported")
    fifo = tmp_path / "pipe.log"
    try:
        os.mkfifo(fifo)
    except OSError:
        pytest.skip("mkfifo not permitted here")
    with pytest.raises(PathError, match="regular file"):
        confined("pipe.log", tmp_path)


def test_a_device_is_not_a_regular_file():
    from pathlib import Path
    if not Path("/dev/zero").exists():
        pytest.skip("no /dev/zero")
    with pytest.raises(PathError, match="regular file"):
        confined("zero", Path("/dev"))


# --- (7) privacy ----------------------------------------------------------------------------

@pytest.mark.parametrize("target,want", [
    ("/x?api-key=1&x-api-key=2&apiKey=3&api_key=4",
     ("/x?api-key=[redacted]&x-api-key=[redacted]&apiKey=[redacted]&api_key=[redacted]")),
    ("/x?access-token=1&X-Amz-Signature=2&authToken=3&q=ok",
     "/x?access-token=[redacted]&X-Amz-Signature=[redacted]&authToken=[redacted]&q=ok"),
])
def test_credential_like_parameter_names_in_any_spelling(target, want):
    assert privacy.clean_target(target, keep_query=True)[0] == want


@pytest.mark.parametrize("target,want", [
    ("/cart;jsessionid=ABCDEF0123", "/cart;jsessionid=[redacted]"),
    ("/a;JSESSIONID=x/b;color=red", "/a;JSESSIONID=[redacted]/b;color=red"),
    ("//evil.example/path?x=1", "/path"),
    ("/a\u2028b\u2029c\u0085d", "/a?b?c?d"),
])
def test_path_parameters_protocol_relative_and_line_separators(target, want):
    assert privacy.clean_target(target, keep_query=False)[0] == want


# --- (8) product tokens only ----------------------------------------------------------------

@pytest.mark.parametrize("ua", [
    "x_GPTBot/1.0", "Mozilla/5.0 (see https://x/notes/gptbot)", "Claude-UserX/1.0",
    "GPTBot-Image/1.0", "NotGPTBot/1.0", "Mozilla/5.0 (+https://example.com/ClaudeBot)",
    "foo=GPTBot", "Mozilla/5.0 (compatible; +claudebot@anthropic.com)",
    "GPTBot@example.com", "GPTBot_v2", "GPTBot.example",
])
def test_only_product_tokens_match(ua):
    assert bots.classify(ua) is None


@pytest.mark.parametrize("ua,token", [
    ("GPTBot", "GPTBot"), ("GPTBot/1.2", "GPTBot"), ("Mozilla/5.0 (compatible; GPTBot/1.2;",
                                                     "GPTBot"),
    ("Mozilla/5.0 (GPTBot)", "GPTBot"), ("Mozilla/5.0 ClaudeBot/1.0", "ClaudeBot"),
    ("Mozilla/5.0 (compatible, PerplexityBot/1.0)", "PerplexityBot"),
])
def test_product_tokens_match(ua, token):
    assert bots.classify(ua).token == token


# --- (10) time budget inside the over-long-line discard loop ---------------------------------

def test_time_budget_applies_while_discarding_a_huge_line(tmp_path):
    p = tmp_path / "huge.log"
    p.write_bytes(b"z" * 20_000_000)
    ticks = iter(range(0, 10_000_000, 7))
    stats = parse.FileStats(str(p))
    list(parse.iter_records(p, "combined", parse.Budget(max_seconds=50), stats,
                            now=lambda: next(ticks)))
    assert stats.truncated and "time" in stats.truncated
    assert stats.bytes_read < 20_000_000


# --- (5) field-name sources are named in the output ------------------------------------------

def test_json_formats_name_the_vendor_field_docs(tmp_path, monkeypatch, capsys):
    (tmp_path / "cf.ndjson").write_text(CLOUDFLARE_TEXT)
    monkeypatch.chdir(tmp_path)
    assert main(["logs", "cf.ndjson", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    src = data["format_sources"]["cloudflare"]
    assert src["source"].startswith("https://developers.cloudflare.com/")
    assert src["checked_on"] == "2026-11-29"
    assert main(["logs", "cf.ndjson"]) == 0
    out = capsys.readouterr().out
    assert "developers.cloudflare.com" in out and "2026-11-29" in out
    assert "UNVERIFIED" not in out.split("Crawler table")[0]


def test_combined_lines_used_by_other_tests_are_unchanged():
    assert parse.parse_line("combined", COMBINED_LINES[0])[0].status == 200
