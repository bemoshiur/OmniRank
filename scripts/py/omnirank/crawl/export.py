"""CSV and SARIF renderings of a crawl report (JSON is the report dict itself).

CSV cells that a spreadsheet would read as a formula (starting with ``= + - @``, tab or
carriage return) are prefixed with ``'`` (OWASP CSV-injection guidance). SARIF reuses
``omnirank.formats.to_sarif`` -- crawl issues already have the finding shape it expects.
"""
from __future__ import annotations

import csv
import io
import json

from ..formats import to_sarif

PAGE_COLUMNS = ["url", "status", "content_type", "source", "depth", "in_degree", "out_degree",
                "indexable", "in_sitemap", "title", "description", "h1", "canonical",
                "meta_robots", "x_robots_tag", "word_count", "redirect_result",
                "redirect_hops", "redirect_final_url", "images_missing_alt",
                "images_missing_dimensions", "truncated", "error", "extract"]
ISSUE_COLUMNS = ["id", "severity", "url", "observed", "expected", "fix", "evidence",
                 "heuristic"]
_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value: object) -> str:
    if value is None:
        return ""
    text = value if isinstance(value, str) else (
        json.dumps(value, ensure_ascii=False) if isinstance(value, list | dict) else str(value))
    return "'" + text if text.startswith(_FORMULA) else text


def _csv(rows: list[dict], columns: list[str]) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({c: safe_cell(row.get(c)) for c in columns})
    return out.getvalue()


def to_csv_pages(report: dict) -> str:
    rows = []
    for p in report["pages"]:
        redirect = p.get("redirect") or {}
        rows.append({**p, "h1": " | ".join(p.get("h1") or []),
                     "redirect_result": redirect.get("result"),
                     "redirect_hops": redirect.get("hops"),
                     "redirect_final_url": redirect.get("final_url"),
                     "images_missing_alt": len(p.get("images_missing_alt") or []),
                     "images_missing_dimensions": len(p.get("images_missing_dimensions") or []),
                     "extract": p.get("extract")})
    return _csv(rows, PAGE_COLUMNS)


def to_csv_issues(report: dict) -> str:
    return _csv(report["issues"], ISSUE_COLUMNS)


def to_sarif_report(report: dict) -> dict:
    return to_sarif({"findings": report["issues"]})
