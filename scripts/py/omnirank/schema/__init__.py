"""Schema.org JSON-LD generators, validator and the no-fabrication gate.

Every emitted property must trace to a real source (page HTML, project config or
markdown frontmatter). See docs/schema-generator.md.
"""
from __future__ import annotations

from .core import TYPES, SchemaResult, generate, render_script_tag
from .gate import Fact, Gap, Gate
from .validate import ValidationReport, validate

__all__ = ["TYPES", "Fact", "Gap", "Gate", "SchemaResult", "ValidationReport",
           "generate", "render_script_tag", "validate"]
