"""URL normalisation and the same-site rule for `omnirank crawl`.

``normalize`` follows what a browser does with an ``href`` (WHATWG URL): ASCII tab, CR
and LF anywhere are removed and leading/trailing spaces trimmed; then RFC 3986 section 6
normalisation: lower-case scheme and host, IDN host to punycode, default port dropped,
dot segments removed (also in absolute URLs), percent-encodings upper-cased and
unreserved characters (``A-Z a-z 0-9 - . _ ~``) decoded, fragment dropped.
"""
from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit, urlunsplit

MAX_URL_LENGTH = 2048
_DEFAULT_PORTS = {"http": 80, "https": 443}
_TAB_NL = re.compile("[\t\r\n]")
_PCT = re.compile(r"%([0-9A-Fa-f]{2})")
_UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")


def _pct(text: str) -> str:
    def fix(m: re.Match) -> str:
        char = chr(int(m.group(1), 16))
        return char if char in _UNRESERVED else f"%{m.group(1).upper()}"
    return _PCT.sub(fix, text)


def remove_dot_segments(path: str) -> str:
    """RFC 3986 section 5.2.4."""
    if not path:
        return "/"
    out: list[str] = []
    for seg in path.split("/")[1:] if path.startswith("/") else path.split("/"):
        if seg == "..":
            if out:
                out.pop()
        elif seg != ".":
            out.append(seg)
    result = "/" + "/".join(out)
    if path.endswith(("/.", "/..")) and not result.endswith("/"):
        result += "/"
    return result


def _host(raw: str) -> str | None:
    host = raw.lower().rstrip(".")
    if not host:
        return None
    if ":" in host:                                   # IPv6 literal
        return f"[{host}]"
    if host.isascii():
        return host
    try:
        return host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return None


def normalize(href: str, base: str | None = None) -> str | None:
    """Absolute, normalised http(s) URL; None for anything the crawler must not fetch
    (other schemes, user info, port 0 or out of range, bad host, too long)."""
    if not isinstance(href, str):
        return None
    href = _TAB_NL.sub("", href).strip(" \x0c")
    if not href or any(ord(c) < 0x20 or ord(c) == 0x7F for c in href):
        return None
    try:
        absolute = urljoin(base, href) if base else href
        parts = urlsplit(absolute)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS or not parts.hostname or "@" in parts.netloc:
        return None
    if port is not None and not 1 <= port <= 65535:
        return None
    host = _host(parts.hostname)
    if host is None:
        return None
    netloc = host if port in (None, _DEFAULT_PORTS[scheme]) else f"{host}:{port}"
    path = remove_dot_segments(_pct(parts.path))
    url = urlunsplit((scheme, netloc, path, _pct(parts.query), ""))
    return url if len(url) <= MAX_URL_LENGTH else None


def host_of(url: str) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return f"{host}:{parts.port}" if parts.port else host


def same_site(url: str, site_host: str) -> bool:
    """Same host (and port) as the start URL; http and https both count."""
    return host_of(url) == site_host


def origin(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, "", "", ""))
