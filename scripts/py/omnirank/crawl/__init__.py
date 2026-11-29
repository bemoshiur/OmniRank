"""`omnirank crawl`: a polite, budgeted, SSRF-safe site crawler with site-level analysis.

See docs/crawl.md. Public API: ``CrawlConfig``, ``crawl`` (fetch) and ``build_report``
(analyse), plus ``CrawlError``.
"""
from __future__ import annotations

from .analyze import build_report
from .crawler import CrawlConfig, CrawlError, CrawlResult, crawl

__all__ = ["CrawlConfig", "CrawlError", "CrawlResult", "build_report", "crawl"]
