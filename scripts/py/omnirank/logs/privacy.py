"""What a log report may show of a requested URL.

* the query string is dropped unless ``keep_query`` (whether there WAS one is still known,
  for the "parameter URL" waste count); a fragment is always dropped;
* an absolute URL is reduced to its path (the host is not shown);
* e-mail addresses (also ``%40``-encoded) become ``[email]``; path segments that look like
  secrets (32+ hex characters, or 32+ base64url-ish characters mixing upper case, lower
  case and digits -- a heuristic) become ``[token]``; with ``keep_query``, the values of
  parameters with credential-like names become ``[redacted]``;
* control and bidirectional-override characters become ``?`` so a hostile path cannot
  drive the terminal; the result is capped at MAX_SHOWN characters.

IP addresses are never shown by the report at all.
"""
from __future__ import annotations

import re

MAX_SHOWN = 300
MAX_INPUT = 8192
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}(?:@|%40)[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,24}")
_SEGMENT_TOKEN = re.compile(r"[A-Za-z0-9_\-.=~+]{32,}")
_HEX = re.compile(r"[A-Fa-f0-9]{32,}")
_CONTROL = re.compile("[\\x00-\\x1f\\x7f-\\x9f\\u200e\\u200f\\u202a-\\u202e\\u2066-\\u2069]")
_ABSOLUTE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{0,20}://[^/?#]{0,300}")
_SENSITIVE = re.compile(
    r"(?:access_?token|refresh_?token|id_?token|token|api_?key|apikey|key|secret|"
    r"client_?secret|password|passwd|pwd|pass|auth|authorization|sig|signature|session|"
    r"session_?id|sessionid|sid|jwt|code|otp|email|e-mail|mail)", re.IGNORECASE)


def strip_controls(text: str) -> str:
    return _CONTROL.sub("?", text)


def _looks_secret(segment: str) -> bool:
    if not _SEGMENT_TOKEN.fullmatch(segment):
        return False
    if _HEX.fullmatch(segment):
        return True
    return (any(c.isupper() for c in segment) and any(c.islower() for c in segment)
            and any(c.isdigit() for c in segment))


def _scrub_value(value: str) -> str:
    value = _EMAIL.sub("[email]", value)
    return "[token]" if _looks_secret(value) else value


def clean_target(target: str, *, keep_query: bool) -> tuple[str, bool]:
    """``(what to show, whether the request had a query string)``."""
    target = target[:MAX_INPUT]
    m = _ABSOLUTE.match(target)
    if m:
        target = target[m.end():] or "/"
    target = target.split("#", 1)[0]
    path, sep, query = target.partition("?")
    had_query = bool(sep)
    path = "/".join(_scrub_value(seg) for seg in path.split("/"))
    shown = path
    if keep_query and had_query:
        pairs = []
        for pair in query.split("&"):
            name, eq, value = pair.partition("=")
            if eq and _SENSITIVE.fullmatch(name):
                pairs.append(f"{_scrub_value(name)}=[redacted]")
            else:
                pairs.append(_scrub_value(name) + (eq + _scrub_value(value) if eq else ""))
        shown = f"{path}?{'&'.join(pairs)}"
    shown = _CONTROL.sub("?", shown)
    if len(shown) > MAX_SHOWN:
        shown = shown[:MAX_SHOWN] + "…"
    return shown, had_query
