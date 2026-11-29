"""Streaming log readers and format parsers (`omnirank.logs.parse`). Expected values are
counted by hand from tests/_logs_samples.py."""
from datetime import date

import pytest
from omnirank.logs import parse

from ._logs_samples import (
    CLOUDFLARE_TEXT,
    COMBINED_LINES,
    COMMON_TEXT,
    VERCEL_TEXT,
    combined_bytes,
    gz,
)


def read(path, fmt="auto", **budget):
    stats = parse.FileStats(str(path))
    records = list(parse.iter_records(path, fmt, parse.Budget(**budget), stats))
    return records, stats


# --- single lines -------------------------------------------------------------------------

def test_combined_line_fields():
    rec, reason = parse.parse_line("combined", COMBINED_LINES[0])
    assert reason is None
    assert rec.ip == "203.0.113.5" and rec.method == "GET"
    assert rec.target == "/blog/a?utm_source=x" and rec.status == 200
    assert rec.day == date(2026, 11, 1) and "GPTBot/1.2" in rec.ua


def test_time_zone_offset_is_converted_to_the_utc_day():
    rec, _ = parse.parse_line("combined", COMBINED_LINES[2])
    assert rec.day == date(2026, 11, 1)                     # 02/Nov 00:30 +0100


def test_common_line_has_no_user_agent():
    rec, reason = parse.parse_line("common", COMMON_TEXT.splitlines()[1])
    assert reason is None and rec.ua == "" and rec.status == 404 and rec.target == "/b"


def test_common_parser_does_not_accept_combined_lines_and_vice_versa():
    assert parse.parse_line("common", COMBINED_LINES[0]) == (None, "unparsed")
    assert parse.parse_line("combined", COMMON_TEXT.splitlines()[0]) == (None, "unparsed")


@pytest.mark.parametrize("line", [
    '1.2.3.4 - - [32/Nov/2026:10:00:00 +0000] "GET / HTTP/1.1" 200 1 "-" "x"',   # bad day
    '1.2.3.4 - - [01/Foo/2026:10:00:00 +0000] "GET / HTTP/1.1" 200 1 "-" "x"',   # bad month
    '1.2.3.4 - - [01/Nov/2026:10:00:00 +0000] "-" 408 0 "-" "x"',                # no request
    '1.2.3.4 - - [01/Nov/2026:10:00:00 +0000] "GET / HTTP/1.1" 2000 1 "-" "x"',  # status
    '1.2.3.4 - - [01/Nov/2026:10:00:00 +0000] "GET / HTTP/1.1" 200 1 "-" "x"\nX',
])
def test_malformed_combined_lines_are_rejected(line):
    assert parse.parse_line("combined", line) == (None, "unparsed")


def test_cloudflare_record_and_nanosecond_timestamp():
    lines = CLOUDFLARE_TEXT.splitlines()
    rec, _ = parse.parse_line("cloudflare", lines[0])
    assert rec.target == "/docs/x?session=abc" and rec.day == date(2026, 11, 5)
    rec, _ = parse.parse_line("cloudflare", lines[1])
    assert rec.day == date(2026, 11, 6) and rec.ip == "203.0.113.6"


def test_cloudflare_bad_json_and_nesting_bomb_and_missing_fields():
    lines = CLOUDFLARE_TEXT.splitlines()
    assert parse.parse_line("cloudflare", lines[2])[0].day == date(2026, 11, 5)
    assert parse.parse_line("cloudflare", lines[3]) == (None, "bad_json")
    assert parse.parse_line("cloudflare", lines[4]) == (None, "bad_json")
    assert parse.parse_line("cloudflare", lines[5]) == (None, "unparsed")


@pytest.mark.parametrize("ts", [True, -5, 86_400, 4_200_000_000, 10**30, "yesterday", "2026-13-01T00:00:00Z", None])
def test_cloudflare_rejects_impossible_timestamps(ts):
    line = ('{"ClientRequestMethod":"GET","ClientRequestURI":"/","ClientRequestUserAgent":"x",'
            f'"EdgeResponseStatus":200,"EdgeStartTimestamp":{parse.json.dumps(ts)}}}')
    assert parse.parse_line("cloudflare", line) == (None, "unparsed")


def test_vercel_request_and_user_agent_list_and_non_request_line():
    lines = VERCEL_TEXT.splitlines()
    rec, _ = parse.parse_line("vercel", lines[0])
    assert rec.target == "/p/1" and rec.status == 200 and "Claude-User" in rec.ua
    assert rec.day == date(2026, 11, 7) and rec.ip == "198.51.100.1"
    assert parse.parse_line("vercel", lines[1]) == (None, "not_request")
    rec, _ = parse.parse_line("vercel", lines[2])
    assert rec.status == 304 and rec.ua == "Claude-User/1.0"


def test_json_format_accepts_either_shape_per_line():
    assert parse.parse_line("json", CLOUDFLARE_TEXT.splitlines()[0])[0].status == 200
    assert parse.parse_line("json", VERCEL_TEXT.splitlines()[0])[0].status == 200
    assert parse.parse_line("json", '{"a": 1}') == (None, "unparsed")
    assert parse.parse_line("json", "[1, 2]") == (None, "unparsed")


# --- detection ----------------------------------------------------------------------------

def test_detection_is_conservative():
    assert parse.detect_format(COMBINED_LINES) == "combined"
    assert parse.detect_format(COMMON_TEXT.splitlines()) == "common"
    assert parse.detect_format(CLOUDFLARE_TEXT.splitlines()) == "cloudflare"
    assert parse.detect_format(VERCEL_TEXT.splitlines()) == "vercel"
    assert parse.detect_format(["hello", "world", COMBINED_LINES[0]]) is None   # 1 of 3
    assert parse.detect_format([]) is None


# --- files --------------------------------------------------------------------------------

def test_a_nul_byte_makes_a_line_binary_even_when_it_is_valid_utf8(tmp_path):
    p = tmp_path / "nul.log"
    p.write_bytes(COMBINED_LINES[1].replace("GPTBot", "GPT\0Bot").encode() + b"\n"
                  + COMBINED_LINES[0].encode() + b"\n")
    records, stats = read(p, fmt="combined")
    assert len(records) == 1 and stats.malformed == {"binary": 1}


def test_years_outside_2000_to_2100_are_rejected():
    line = COMBINED_LINES[1].replace("/2026:", "/1999:")
    assert parse.parse_line("combined", line) == (None, "unparsed")


def test_combined_file_counts(tmp_path):
    p = tmp_path / "access.log"
    p.write_bytes(combined_bytes())
    records, stats = read(p)
    assert stats.format == "combined"
    assert stats.lines == 11 and stats.blank == 1
    assert len(records) == stats.records == 7
    assert dict(stats.malformed) == {"unparsed": 1, "binary": 1, "too_long": 1}
    assert stats.truncated is None


def test_gzip_is_detected_by_magic_bytes_not_by_name(tmp_path):
    p = tmp_path / "access.log.1"                       # no .gz suffix
    p.write_bytes(gz(combined_bytes()))
    records, stats = read(p)
    assert stats.compressed and len(records) == 7 and stats.format == "combined"


def test_gzip_bomb_is_stopped(tmp_path):
    p = tmp_path / "bomb.log.gz"
    p.write_bytes(gz(b"\0" * 30_000_000))               # ~30 KB on disk, 30 MB inflated
    records, stats = read(p, fmt="combined")
    assert records == []
    assert stats.truncated and "expansion" in stats.truncated
    assert stats.bytes_read <= 1_000 * p.stat().st_size + parse.MAX_LINE_BYTES * 2


def test_corrupt_gzip_is_reported_not_raised(tmp_path):
    p = tmp_path / "bad.gz"
    p.write_bytes(gz(combined_bytes())[:200])
    _, stats = read(p, fmt="combined")
    assert stats.truncated and "gzip" in stats.truncated


def test_line_budget(tmp_path):
    p = tmp_path / "a.log"
    p.write_text("\n".join(COMBINED_LINES[:5]) + "\n")
    records, stats = read(p, max_lines=3)
    assert len(records) == 3 and stats.truncated and "line" in stats.truncated


def test_byte_budget(tmp_path):
    p = tmp_path / "a.log"
    p.write_text("\n".join(COMBINED_LINES[:5]) + "\n")
    first = len(COMBINED_LINES[0]) + 1
    records, stats = read(p, max_bytes=first + 10)
    assert len(records) == 1 and stats.truncated and "byte" in stats.truncated


def test_time_budget(tmp_path):
    p = tmp_path / "a.log"
    p.write_text("\n".join(COMBINED_LINES[:2] * 600) + "\n")
    ticks = iter(range(0, 10_000, 5))
    stats = parse.FileStats(str(p))
    records = list(parse.iter_records(p, "combined", parse.Budget(max_seconds=12), stats,
                                      now=lambda: next(ticks)))
    assert stats.truncated and "time" in stats.truncated
    assert 0 < len(records) < 1200


def test_undetectable_format_is_an_error(tmp_path):
    p = tmp_path / "notes.txt"
    p.write_text("hello\nworld\n")
    with pytest.raises(parse.LogFormatError):
        read(p)


def test_huge_line_without_newline_does_not_load_into_memory(tmp_path):
    p = tmp_path / "one.log"
    p.write_bytes(b"y" * 5_000_000)
    records, stats = read(p, fmt="combined")
    assert records == [] and stats.malformed["too_long"] == 1 and stats.lines == 1


def test_vercel_and_cloudflare_files(tmp_path):
    v = tmp_path / "v.ndjson"
    v.write_text(VERCEL_TEXT)
    records, stats = read(v)
    assert stats.format == "vercel" and len(records) == 2 and stats.non_request == 1
    c = tmp_path / "c.ndjson"
    c.write_text(CLOUDFLARE_TEXT)
    records, stats = read(c)
    assert stats.format == "cloudflare" and len(records) == 3
    assert dict(stats.malformed) == {"bad_json": 2, "unparsed": 1}


def test_bengali_paths_survive(tmp_path):
    p = tmp_path / "bn.log"
    p.write_text('1.2.3.4 - - [01/Nov/2026:10:00:00 +0000] "GET /বাংলা/পাতা HTTP/1.1" 200 1 '
                 '"-" "GPTBot/1.2"\n', encoding="utf-8")
    records, _ = read(p)
    assert records[0].target == "/বাংলা/পাতা"
