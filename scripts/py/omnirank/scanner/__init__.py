"""Public read-only web scanner (backlog B1): the audit engine behind a rate-limited,
robots-respecting, SSRF-guarded HTTP surface, plus the README badge. NOT DEPLOYED."""
from __future__ import annotations

from .badge import badge_snippet, badge_svg, band_for
from .engine import ScanLimits, ScanRefused, run_scan
from .service import ScannerService, handle_request

__all__ = ["ScanLimits", "ScanRefused", "ScannerService", "badge_snippet", "badge_svg",
           "band_for", "handle_request", "run_scan"]
