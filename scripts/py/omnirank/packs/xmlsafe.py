"""Read XML files (feeds, sitemaps) that come from an untrusted working tree.

The standard library's expat-based parser expands entities declared in a DTD, which is
how "billion laughs" files work. A feed or a sitemap never legitimately needs a DTD, so
any file that declares one is refused before it is parsed. The bytes are decoded first
(UTF-8, or UTF-16 by BOM/zero-byte sniffing) so a UTF-16 file cannot hide its DOCTYPE from
the search; any other encoding is refused as unreadable, never parsed.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

MAX_XML_BYTES = 5_000_000


@dataclass
class XmlResult:
    root: ET.Element | None
    problem: str | None        # "unsafe" | "too-large" | "unreadable" | "malformed"
    detail: str = ""


def local(tag: str) -> str:
    """Tag name without its ``{namespace}`` prefix."""
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _decode(data: bytes) -> str | None:
    if data[:4] in (b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff"):
        return None                                   # UTF-32
    try:
        if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
            return data.decode("utf-16")
        if data[:2] == b"<\x00":
            return data.decode("utf-16-le")
        if data[:2] == b"\x00<":
            return data.decode("utf-16-be")
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


_DECLARATION = re.compile(r"<!(?:DOCTYPE|ENTITY)", re.IGNORECASE)


def check_untrusted(data: bytes) -> tuple[str | None, str]:
    """Decode ``data`` and refuse a DOCTYPE/ENTITY declaration BEFORE any parser sees it.

    Returns ``(problem, detail)``: ``("unreadable", ...)`` for UTF-32 or undecodable bytes
    (a DOCTYPE cannot be searched for in them), ``("unsafe", ...)`` for a declaration,
    ``(None, "")`` when the bytes are safe to hand to a parser. Streaming parsers (large
    sitemaps) use this instead of ``read_xml``."""
    text = _decode(data)
    if text is None:
        return "unreadable", ("not UTF-8 or UTF-16 text; other encodings are refused because "
                              "the DOCTYPE check needs decoded text")
    if _DECLARATION.search(text):
        return "unsafe", ("contains a DOCTYPE or ENTITY declaration; refused without parsing "
                          "(entity expansion can exhaust memory)")
    return None, ""


def read_xml(path: Path) -> XmlResult:
    try:
        size = path.stat().st_size
        if size > MAX_XML_BYTES:
            return XmlResult(None, "too-large", f"{size} bytes (limit {MAX_XML_BYTES})")
        data = path.read_bytes()
    except OSError as exc:
        return XmlResult(None, "unreadable", str(exc))
    problem, detail = check_untrusted(data)
    if problem:
        return XmlResult(None, problem, detail)
    try:
        return XmlResult(ET.fromstring(data), None)
    except (ET.ParseError, ValueError) as exc:
        return XmlResult(None, "malformed", str(exc))


def children(el: ET.Element, name: str) -> list[ET.Element]:
    return [c for c in el if local(c.tag) == name]


def first_text(el: ET.Element, name: str) -> str | None:
    for c in children(el, name):
        text = (c.text or "").strip()
        if text:
            return text
    return None
