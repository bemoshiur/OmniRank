"""Read XML files (feeds, sitemaps) that come from an untrusted working tree.

The standard library's expat-based parser expands entities declared in a DTD, which is
how "billion laughs" files work. A feed or a sitemap never legitimately needs a DTD, so
any file that declares one is refused before it is parsed.
"""
from __future__ import annotations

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


def read_xml(path: Path) -> XmlResult:
    try:
        size = path.stat().st_size
        if size > MAX_XML_BYTES:
            return XmlResult(None, "too-large", f"{size} bytes (limit {MAX_XML_BYTES})")
        data = path.read_bytes()
    except OSError as exc:
        return XmlResult(None, "unreadable", str(exc))
    upper = data.upper()
    if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        return XmlResult(None, "unsafe",
                         "contains a DOCTYPE or ENTITY declaration; refused without parsing "
                         "(entity expansion can exhaust memory)")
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
