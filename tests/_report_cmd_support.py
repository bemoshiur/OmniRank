"""Shared fixtures for the report_cmd tests (built from the real Report model)."""
from __future__ import annotations

import json
from pathlib import Path

from omnirank.report import Finding, NotEvaluated, Report
from omnirank.report_cmd.model import validate

HOSTILE = "<script>alert('x')</script>&\"'"


def finding(**kw) -> Finding:
    base = {"id": "seo.h1.multiple", "severity": "error", "layer": "seo",
            "url": "https://x.example/", "gate": "h1", "observed": "3 h1",
            "expected": "1 h1", "fix": "Demote extras to h2."}
    base.update(kw)
    return Finding(**base)


def make_report(findings=(), site="https://x.example", layers=("seo", "aeo", "geo"),
                not_evaluated=()) -> dict:
    r = Report(site=site, kind="audit", urls_checked=10)
    r.layers_run = set(layers)
    for f in findings:
        r.add(f)
    for n in not_evaluated:
        r.flag_not_evaluated(n)
    return validate(r.to_dict())


def previous_report() -> dict:
    return make_report([finding(id="aeo.answer.missing", layer="aeo", gate="answer-block",
                                severity="warning", url="https://x.example/a")])


def current_report() -> dict:
    return make_report([
        finding(id="aeo.answer.missing", layer="aeo", gate="answer-block",
                severity="warning", url="https://x.example/a"),
        finding(id="seo.title.missing", layer="seo", gate="title", severity="error",
                url="https://x.example/new"),
        finding(id="geo.facts.stale", layer="geo", gate="facts", severity="info",
                url="https://x.example/f"),
    ], not_evaluated=[NotEvaluated(gate="perf", reason="page-unreachable",
                                   url="https://x.example/slow")])


def hostile_report() -> dict:
    return make_report([
        finding(id="seo.title.missing", url="https://x.example/?q=" + HOSTILE,
                observed=HOSTILE, expected=HOSTILE, fix=HOSTILE),
        finding(id="seo.formula", observed="=HYPERLINK(\"http://evil\",\"x\")",
                expected="+1+1", fix="@SUM(A1)", url="-2+3"),
    ], site="https://x.example/" + HOSTILE)


def write_json(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path
