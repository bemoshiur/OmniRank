"""Hand-written sample logs for the `omnirank logs` tests. Every expected number in the tests
is counted by hand from these lines (see the comments), never derived from the code."""
import gzip
import json

GPT_UA = "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; GPTBot/1.2; +https://openai.com/gptbot)"
CLAUDE_UA = "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; ClaudeBot/1.0; +claudebot@anthropic.com)"
CHATGPT_USER_UA = "Mozilla/5.0 (compatible; ChatGPT-User/1.0; +https://openai.com/bot)"
FIREFOX_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:120.0) Gecko/20100101 Firefox/120.0"

# --- combined (nginx/Apache) ---------------------------------------------------------------
# 10 non-blank lines + 1 blank line:
#   7 parse (L1 L2 L3 L4 L5 L8 L10); malformed: L6 unparsed, L7 binary, L9 too long.
#   AI hits 6: GPTBot 2 (L1 L2), ClaudeBot 2 (L3 L4), ChatGPT-User 1 (L8), PerplexityBot 1 (L10)
#   other hits 1 (L5, Firefox).
COMBINED_LINES = [
    f'203.0.113.5 - - [01/Nov/2026:10:00:00 +0000] "GET /blog/a?utm_source=x HTTP/1.1" 200 512 "-" "{GPT_UA}"',
    f'203.0.113.5 - - [01/Nov/2026:11:00:00 +0000] "GET /blog/a HTTP/1.1" 200 512 "-" "{GPT_UA}"',
    # +0100: 2026-11-01 23:30 UTC, so this hit belongs to 1 November
    f'198.51.100.7 - - [02/Nov/2026:00:30:00 +0100] "GET /old HTTP/1.1" 301 0 "-" "{CLAUDE_UA}"',
    '198.51.100.7 - - [02/Nov/2026:09:00:00 +0000] "GET /missing HTTP/1.1" 404 10 "https://x.test/" "ClaudeBot/1.0"',
    f'192.0.2.1 - - [02/Nov/2026:09:00:01 +0000] "GET / HTTP/1.1" 200 100 "-" "{FIREFOX_UA}"',
    "this is not a log line at all",
]
BINARY_JUNK = b"\x00\xff\xfe\x01garbage\x00\x9c"
COMBINED_AFTER = [
    f'10.0.0.1 - - [03/Nov/2026:12:00:00 +0000] "GET /search?q=a%40b.com&token=abc HTTP/1.1" 500 0 "-" "{CHATGPT_USER_UA}"',
]
HUGE_LINE = b"x" * 100_000
COMBINED_TAIL = [
    '203.0.113.9 - - [03/Nov/2026:13:00:00 +0000] "GET /blog/a HTTP/1.1" 200 5 "-" "PerplexityBot/1.0"',
]


def combined_bytes() -> bytes:
    parts = [line.encode() for line in COMBINED_LINES]
    parts += [BINARY_JUNK]
    parts += [line.encode() for line in COMBINED_AFTER]
    parts += [HUGE_LINE, b""]                                  # b"" = one blank line
    parts += [line.encode() for line in COMBINED_TAIL]
    return b"\n".join(parts) + b"\n"


# --- common log format (no user-agent field) ------------------------------------------------
COMMON_TEXT = (
    '203.0.113.5 - - [04/Nov/2026:10:00:00 +0000] "GET /a HTTP/1.0" 200 1\n'
    '203.0.113.5 - frank [04/Nov/2026:10:00:05 +0000] "GET /b HTTP/1.0" 404 -\n'
)

# --- Cloudflare Logpush (NDJSON) ------------------------------------------------------------
# 3 records (2 OAI-SearchBot + 1 Googlebot, not an AI crawler), malformed: 2 bad_json
# (truncated object, nesting bomb), 1 unparsed (missing fields).
OAI_UA = "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; OAI-SearchBot/1.0; +https://openai.com/searchbot"
CLOUDFLARE_TEXT = "\n".join([
    json.dumps({"ClientIP": "203.0.113.5", "ClientRequestMethod": "GET",
                "ClientRequestURI": "/docs/x?session=abc", "ClientRequestUserAgent": OAI_UA,
                "EdgeResponseStatus": 200, "EdgeStartTimestamp": "2026-11-05T08:00:00Z"}),
    # 1793923200 s = 2026-11-06T00:00:00Z, here in nanoseconds
    json.dumps({"ClientIP": "203.0.113.6", "ClientRequestMethod": "GET",
                "ClientRequestURI": "/docs/x", "ClientRequestUserAgent": OAI_UA,
                "EdgeResponseStatus": 200, "EdgeStartTimestamp": 1793923200 * 10**9}),
    json.dumps({"ClientIP": "192.0.2.1", "ClientRequestMethod": "GET",
                "ClientRequestURI": "/", "EdgeResponseStatus": 200,
                "ClientRequestUserAgent": "Mozilla/5.0 (compatible; Googlebot/2.1; "
                                          "+http://www.google.com/bot.html)",
                "EdgeStartTimestamp": "2026-11-05T09:00:00.123+02:00"}),
    '{"ClientRequestURI": "/broken',
    "[" * 20_000 + "]" * 20_000,
    json.dumps({"ClientRequestURI": "/y"}),
]) + "\n"

# --- Vercel log drain export (NDJSON) -------------------------------------------------------
# 2 request records (Claude-User, 200 and 304), 1 non-request line (build output).
# 1794042000000 ms = 2026-11-07T09:00:00Z
VERCEL_TEXT = "\n".join([
    json.dumps({"id": "1", "source": "lambda", "timestamp": 1794042000000,
                "proxy": {"timestamp": 1794042000000, "method": "GET", "path": "/p/1",
                          "userAgent": [("Mozilla/5.0 (compatible; Claude-User/1.0; "
                                         "+Claude-User@anthropic.com)")],
                          "statusCode": 200, "clientIp": "198.51.100.1"}}),
    json.dumps({"id": "2", "source": "build", "type": "stdout", "message": "Compiled",
                "timestamp": 1794042000000}),
    json.dumps({"id": "3", "source": "edge", "timestamp": 1794042000000,
                "proxy": {"timestamp": 1794042000000, "method": "GET", "path": "/p/2",
                          "userAgent": "Claude-User/1.0", "statusCode": 304,
                          "clientIp": "198.51.100.1"}}),
]) + "\n"


def gz(data: bytes) -> bytes:
    return gzip.compress(data, mtime=0)
