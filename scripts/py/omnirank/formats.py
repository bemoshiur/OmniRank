"""SARIF 2.1.0 and JUnit XML renderings of a report dict (``Report.to_dict()``).

Both are built only from fields the report really has: findings (id, severity, layer,
url, gate, observed, expected, fix, fixTier), the per-layer ``score`` keys and
``notEvaluated``. A report lists findings, not passing gates, so a gate that ran clean
appears in neither output; nothing is invented to fill that gap.

JUnit text may come from fetched pages, so characters illegal in XML 1.0 are replaced
with U+FFFD (see `_x`) rather than emitted; SARIF is JSON and needs no such step.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from . import __version__

# Characters outside the XML 1.0 Char production (control characters, U+FFFE, U+FFFF and
# lone surrogates). Finding text comes from fetched pages and may contain them.
_XML_ILLEGAL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _x(text: object) -> str:
    """Replace every character illegal in XML 1.0 with U+FFFD, so the JUnit output always
    parses. Applied to every string `to_junit` emits (text, attributes, names)."""
    return _XML_ILLEGAL.sub("\ufffd", str(text))


SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
SARIF_LEVEL = {"error": "error", "warning": "warning", "info": "note"}


def _message(f: dict) -> str:
    return f"{f['id']} — observed: {f['observed']} Expected: {f['expected']} Fix: {f['fix']}"


def to_sarif(report: dict) -> dict:
    rules: dict[str, dict] = {}
    results: list[dict] = []
    for f in report.get("findings", []):
        if f["id"] not in rules:
            rules[f["id"]] = {
                "id": f["id"],
                "name": f["id"],
                "shortDescription": {"text": f["expected"]},
                "help": {"text": f["fix"]},
                "properties": {"layer": f["layer"], "gate": f["gate"],
                               "fixTier": f.get("fixTier")},
            }
        result: dict = {
            "ruleId": f["id"],
            "level": SARIF_LEVEL.get(f["severity"], "note"),
            "message": {"text": _message(f)},
        }
        if f.get("url"):
            result["locations"] = [
                {"physicalLocation": {"artifactLocation": {"uri": f["url"]}}}]
        results.append(result)
    return {
        "$schema": SARIF_SCHEMA,
        "version": "2.1.0",
        "runs": [{
            "tool": {"driver": {
                "name": "omnirank",
                "version": __version__,
                "informationUri": "https://github.com/bemoshiur/OmniRank",
                "rules": list(rules.values()),
            }},
            "results": results,
        }],
    }


def _detail(f: dict) -> str:
    return _x(f"{f['severity'].upper()} {f['id']} {f.get('url', '')}\n"
              f"observed: {f['observed']}\nexpected: {f['expected']}\nfix: {f['fix']}")


def to_junit(report: dict) -> str:
    findings = report.get("findings", [])
    layers = [k for k in report.get("score", {}) if k != "overall"]
    for f in findings:
        if f["layer"] not in layers:
            layers.append(f["layer"])

    root = ET.Element("testsuites", name="omnirank")
    totals = {"tests": 0, "failures": 0, "skipped": 0}

    def _suite(name: str) -> ET.Element:
        return ET.SubElement(root, "testsuite", name=_x(name))

    def _seal(suite: ET.Element, tests: int, failures: int, skipped: int = 0) -> None:
        suite.set("tests", str(tests))
        suite.set("failures", str(failures))
        suite.set("skipped", str(skipped))
        totals["tests"] += tests
        totals["failures"] += failures
        totals["skipped"] += skipped

    for layer in layers:
        suite = _suite(layer)
        by_gate: dict[str, list[dict]] = {}
        for f in findings:
            if f["layer"] == layer:
                by_gate.setdefault(f["gate"], []).append(f)
        failures = 0
        for gate, items in by_gate.items():
            case = ET.SubElement(suite, "testcase", classname=_x(layer), name=_x(gate))
            errors = [f for f in items if f["severity"] == "error"]
            if errors:
                failures += 1
                failure = ET.SubElement(
                    case, "failure", type="error",
                    message=_x(f"{gate}: {len(errors)} error finding(s), e.g. {errors[0]['id']}"))
                failure.text = "\n\n".join(_detail(f) for f in errors)
            rest = [f for f in items if f["severity"] != "error"]
            if rest:
                ET.SubElement(case, "system-out").text = "\n\n".join(_detail(f) for f in rest)
        _seal(suite, len(by_gate), failures)

    skipped_entries = report.get("notEvaluated", [])
    if skipped_entries:
        suite = _suite("not-evaluated")
        for e in skipped_entries:
            case = ET.SubElement(suite, "testcase", classname="not-evaluated", name=_x(e["gate"]))
            target = e.get("url") or e.get("site") or ""
            ET.SubElement(case, "skipped", message=_x(f"{e['reason']} {target}".strip()))
        _seal(suite, len(skipped_entries), 0, len(skipped_entries))

    for key, value in totals.items():
        root.set(key, str(value))
    ET.indent(root)
    return ET.tostring(root, encoding="unicode", xml_declaration=False)
