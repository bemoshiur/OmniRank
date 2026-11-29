"""URL normalisation and the same-site rule for `omnirank crawl`."""
from __future__ import annotations

from urllib.parse import urljoin, urlsplit, urlunsplit

MAX_URL_LENGTH = 2048
_DEFAULT_PORTS = {"http": 80, "https": 443}


def normalize(href: str, base: str | None = None) -> str | None:
    """Absolute http(s) URL without fragment, default port or upper-case host; None for
    anything the crawler must not fetch (other schemes, userinfo, bad port, too long)."""
    if not isinstance(href, str):
        return None
    href = href.strip()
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
    host = parts.hostname.lower().rstrip(".")
    if not host:
        return None
    if ":" in host:                                   # IPv6 literal
        host = f"[{host}]"
    netloc = host if port in (None, _DEFAULT_PORTS[scheme]) else f"{host}:{port}"
    url = urlunsplit((scheme, netloc, parts.path or "/", parts.query, ""))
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
