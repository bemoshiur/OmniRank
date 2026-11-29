"""AI-crawler policy for the product pack.

The taxonomy, robots.txt reading and snippet generator now live in ``omnirank.crawlers``
(dated table in ``data/ai_crawlers.json``, per-entry ``verified`` flag). This module only
re-exports the names the product pack and its tests have always imported, so there is one
implementation and one table.
"""
from __future__ import annotations

from ..crawlers import (  # noqa: F401
    CATEGORIES,
    CRAWLERS,
    DISCLAIMER,
    TABLE_CHECKED_ON,
    TRADEOFFS,
    VALID_CHOICES,
    Crawler,
    describe,
    render_snippet,
    star_rules,
    tokens_for,
    validate_choices,
)
