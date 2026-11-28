"""URL and host validators shared by the connectors (no connector-specific imports)."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

CONTROL = re.compile(r"[\x00-\x20\x7f-\x9f]")
ASCII_HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,250}[a-z0-9])?\Z", re.ASCII)


class UrlCheckError(ValueError):
    pass


def idna_host(host: str) -> str:
    """The lower-case ASCII (punycode) form of a host name, or UrlCheckError."""
    try:
        ascii_host = host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise UrlCheckError(f"{host[:80]!r} is not a valid host name") from None
    if not ASCII_HOST.match(ascii_host):
        raise UrlCheckError(f"{host[:80]!r} is not a valid host name")
    return ascii_host


def site_origin(url: object) -> str:
    """``scheme://host[:port]`` for a site URL: no user info, path, query or fragment."""
    if not isinstance(url, str) or not url or len(url) > 300 or CONTROL.search(url):
        raise UrlCheckError(f"{str(url)[:80]!r} is not a site URL like https://example.com")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise UrlCheckError(f"{url[:80]!r} is not a site URL like https://example.com") from None
    if (parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc
            or parts.path not in ("", "/") or parts.query or parts.fragment
            or (port is not None and not 1 <= port <= 65535)):
        raise UrlCheckError(f"{url[:80]!r} is not a site URL like https://example.com "
                            "(http or https, a host, optional port, no path)")
    return f"{parts.scheme}://{idna_host(parts.hostname)}" + (
        f":{port}" if port is not None else "")
