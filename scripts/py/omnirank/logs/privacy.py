"""What a log report may show of a requested URL.

* the query string is dropped unless ``keep_query`` (whether there WAS one is still known,
  for the "parameter URL" waste count); a fragment is always dropped;
* an absolute or protocol-relative (``//host/...``) URL is reduced to its path (the host is
  not shown);
* e-mail addresses (also ``%40``-encoded) become ``[email]``; path segments that look like
  secrets (32+ hex characters, or 32+ base64url-ish characters mixing upper case, lower
  case and digits -- a heuristic) become ``[token]``; path parameters with credential-like
  names (``;jsessionid=...``) and, with ``keep_query``, query parameters with such names
  (``api-key``, ``apiKey``, ``access_token``, ``X-Amz-Signature`` ...) become ``[redacted]``;
* control, line-separator (U+2028/U+2029/U+0085), zero-width and bidirectional characters
  become ``?`` so a hostile path cannot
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
_CONTROL = re.compile("[\\x00-\\x1f\\x7f-\\x9f\\u061c\\u200b-\\u200f\\u2028-\\u202e"
                      "\\u2060-\\u2069\\ufeff]")
_ABSOLUTE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{0,20}://[^/?#]{0,300}")
_SENSITIVE_NAMES = frozenset({
    "token", "key", "secret", "password", "passwd", "pwd", "pass", "auth", "authorization",
    "sig", "signature", "session", "sid", "jwt", "code", "otp", "email", "mail", "apikey",
    "credential", "credentials"})
_SENSITIVE_SUFFIXES = ("token", "secret", "password", "passwd", "apikey", "signature",
                       "sessionid", "sessid", "credential")
_NAME_SEPARATORS = re.compile(r"[-_.]")


def sensitive_name(name: str) -> bool:
    """``api-key``, ``x-api-key``, ``apiKey``, ``api_key``, ``access-token``, ``authToken``,
    ``X-Amz-Signature``, ``jsessionid`` ... (case, hyphens, underscores and dots ignored)."""
    norm = _NAME_SEPARATORS.sub("", name.lower())
    return norm in _SENSITIVE_NAMES or norm.endswith(_SENSITIVE_SUFFIXES)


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


def _scrub_segment(segment: str) -> str:
    """A path segment and its ``;name=value`` path parameters."""
    head, *params = segment.split(";")
    out = [_scrub_value(head)]
    for param in params:
        name, eq, value = param.partition("=")
        if eq and sensitive_name(name):
            out.append(f"{_scrub_value(name)}=[redacted]")
        else:
            out.append(_scrub_value(name) + (eq + _scrub_value(value) if eq else ""))
    return ";".join(out)


def clean_target(target: str, *, keep_query: bool) -> tuple[str, bool]:
    """``(what to show, whether the request had a query string)``."""
    target = target[:MAX_INPUT]
    m = _ABSOLUTE.match(target)
    if m:
        target = target[m.end():] or "/"
    elif target.startswith("//"):
        end = re.search(r"[/?#]", target[2:])
        target = target[2 + end.start():] if end else "/"
        if not target.startswith("/"):
            target = "/" + target
    target = target.split("#", 1)[0]
    path, sep, query = target.partition("?")
    had_query = bool(sep)
    path = "/".join(_scrub_segment(seg) for seg in path.split("/"))
    shown = path
    if keep_query and had_query:
        pairs = []
        for pair in query.split("&"):
            name, eq, value = pair.partition("=")
            if eq and sensitive_name(name):
                pairs.append(f"{_scrub_value(name)}=[redacted]")
            else:
                pairs.append(_scrub_value(name) + (eq + _scrub_value(value) if eq else ""))
        shown = f"{path}?{'&'.join(pairs)}"
    shown = _CONTROL.sub("?", shown)
    if len(shown) > MAX_SHOWN:
        shown = shown[:MAX_SHOWN] + "…"
    return shown, had_query
