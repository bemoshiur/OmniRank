"""README badge: a shields-style SVG with the Readiness band, and the snippet generator.

The band is a DISPLAY mapping of the report's existing ``score.overall`` (OmniRank's own
checks), chosen by OmniRank: high >= 90, medium >= 70, low below. It is not a measured
outcome threshold and says nothing about rankings or AI citations. A scan that hit a
budget, or parsed no page, is shown as "incomplete" with no number.
"""
from __future__ import annotations

import html
import re
from urllib.parse import quote

from .. import netguard

LABEL = "OmniRank readiness"
BANDS = ((90, "high", "#2e7d32"), (70, "medium", "#9a6700"), (0, "low", "#c62828"))
GREY = "#555555"
_COLOR = re.compile(r"#[0-9a-fA-F]{6}")
_SERVICE = re.compile(r"https?://[A-Za-z0-9.\-]+(?::\d{1,5})?(?:/[A-Za-z0-9._~\-/]*)?")


def band_for(score: int) -> str:
    for floor, name, _ in BANDS:
        if score >= floor:
            return name
    return "low"


def _color(band: str) -> str:
    return next((c for _, name, c in BANDS if name == band), GREY)


def badge_parts(result: dict) -> tuple[str, str, str]:
    """(label, message, color) for a stored scan result."""
    complete = bool(result.get("scanner", {}).get("complete"))
    score = result.get("score", {}).get("overall")
    if not complete or not isinstance(score, int) or isinstance(score, bool):
        return LABEL, "incomplete scan", GREY
    band = band_for(score)
    return LABEL, f"{band} {score}/100", _color(band)


def _width(text: str) -> int:
    return 10 + 7 * len(text)


def badge_svg(label: str, message: str, color: str) -> str:
    color = color if _COLOR.fullmatch(color) else GREY
    lw, mw = _width(label), _width(message)
    total = lw + mw
    lab, msg = html.escape(label, quote=True), html.escape(message, quote=True)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{total}" height="20" role="img" '
        f'aria-label="{lab}: {msg}"><title>{lab}: {msg}</title>'
        f'<rect width="{lw}" height="20" fill="#555"/>'
        f'<rect x="{lw}" width="{mw}" height="20" fill="{color}"/>'
        f'<g fill="#fff" text-anchor="middle" font-family="Verdana,DejaVu Sans,sans-serif" '
        f'font-size="11"><text x="{lw / 2:g}" y="14">{lab}</text>'
        f'<text x="{lw + mw / 2:g}" y="14">{msg}</text></g></svg>')


def _service_base(service: str) -> str:
    try:
        netguard.parse_url(service)
    except netguard.PolicyError as exc:
        raise ValueError(f"--service: {exc}") from None
    if not _SERVICE.fullmatch(service):
        raise ValueError("--service must be a plain http(s) base URL: host, optional port "
                         "and path; no query, fragment, quotes or brackets")
    return service.rstrip("/")


def badge_snippet(service: str, url: str, fmt: str = "markdown") -> str:
    """The README snippet for ``url`` scanned by the scanner at ``service``."""
    base = _service_base(service)
    try:
        netguard.parse_url(url)
    except netguard.PolicyError as exc:
        raise ValueError(f"--url: {exc}") from None
    enc = quote(url, safe="")
    img, link = f"{base}/badge.svg?url={enc}", f"{base}/?url={enc}"
    if fmt == "markdown":
        return f"[![{LABEL}]({img})]({link})"
    if fmt == "html":
        return (f'<a href="{html.escape(link, quote=True)}"><img src="'
                f'{html.escape(img, quote=True)}" alt="{LABEL}"></a>')
    if fmt == "url":
        return img
    raise ValueError("format must be markdown, html or url")
