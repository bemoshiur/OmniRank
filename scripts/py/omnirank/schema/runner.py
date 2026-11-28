"""Implementation of ``omnirank schema generate`` and ``omnirank schema validate``.

Exit codes: 0 ok; 1 required gaps remain / markup invalid / page could not be fetched;
2 usage error. Nothing here writes a file.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from ..config import ConfigError, load_config
from ..fetch import fetch, make_client
from .core import TYPES, dump_jsonld, generate
from .extract import facts_from_config, facts_from_frontmatter, facts_from_html, merge_facts
from .validate import ELIGIBILITY_CHECKED_ON, extract_jsonld, validate

MARKDOWN_SUFFIXES = {".md", ".markdown", ".mdx"}


def _err(message: str) -> None:
    print(f"omnirank: {message}", file=sys.stderr)


def _is_url(text: str) -> bool:
    return text.startswith(("http://", "https://"))


def _fetch_failure(url: str, got) -> str:
    if got.is_redirect:
        return (f"{url} redirects (status {got.status}); redirects are not followed, "
                "pass the final URL")
    if got.status == 0:
        return f"could not fetch {url}: request failed ({got.text})"
    return f"could not fetch {url} (status {got.status})"


def run_generate(args) -> int:
    type_ = args.type
    if type_ not in TYPES:
        _err(f"unknown schema type {type_!r}. Supported: {', '.join(sorted(TYPES))}")
        return 2

    layers = []
    try:
        if args.config:
            layers.append(facts_from_config(load_config(args.config)))
    except ConfigError as exc:
        _err(str(exc))
        return 2

    page_layers = []
    if args.file:
        path = Path(args.file)
        if not path.is_file():
            _err(f"file not found: {path}")
            return 2
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            _err(f"cannot read {path}: {exc}")
            return 2
        if path.suffix.lower() in MARKDOWN_SUFFIXES:
            page_layers.append(facts_from_frontmatter(text))
        else:
            page_layers.append(facts_from_html(text, None))
    elif args.page:
        if not _is_url(args.page):
            _err(f"--page needs an absolute http(s) URL, got {args.page!r}")
            return 2
        with make_client() as client:
            got = fetch(client, args.page)
        if not got.ok:
            _err(_fetch_failure(args.page, got))
            return 1
        page_layers.append(facts_from_html(got.text, args.page))

    # Frontmatter and page data describe the page; config describes the site. The first
    # layer wins, so page facts beat config where the two overlap.
    result = generate(type_, merge_facts(*page_layers, *layers))
    if args.json:
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(dump_jsonld(result.jsonld))
        print()
        required = result.required_gaps
        if not result.omitted:
            print("Gaps: none")
        else:
            print(f"Gaps ({len(result.omitted)} omitted, {len(required)} required). "
                  "Nothing was invented; each property below was left out.")
            for gap in result.omitted:
                tag = "required" if gap.required else "optional"
                print(f"  [{tag}] {gap.property}: {gap.reason}")
    return 1 if result.required_gaps else 0


def _report_text(target: str, blocks: int, errors: list[str], reports: list) -> str:
    lines = [f"Validated {blocks} JSON-LD block(s) from {target}"]
    invalid = [(i, e) for i, r in enumerate(reports) for e in r.invalid]
    if errors or invalid:
        lines.append(f"INVALID ({len(errors) + len(invalid)})")
        lines += [f"  [parse] {e}" for e in errors]
        lines += [f"  [{e.code}] {e.path}: {e.message}" for _, e in invalid]
    else:
        lines.append("VALID: no structural or vocabulary errors found")
    thin = [e for r in reports for e in r.not_eligible]
    if thin:
        lines.append(f"NOT ELIGIBLE ({len(thin)}): valid markup that lacks properties Google's "
                     f"documentation requires or recommends (tables dated {ELIGIBILITY_CHECKED_ON})")
        lines += [f"  [{e.level}] {e.path}: {e.message}" for e in thin]
    loose = [e for r in reports for e in r.unrecognised]
    if loose:
        lines.append(f"UNRECOGNISED ({len(loose)}): not errors; outside OmniRank's bundled subset")
        lines += [f"  [{e.code}] {e.path}: {e.message}" for e in loose]
    notes = sorted({n for r in reports for n in r.notes})
    if len(reports) > 1:
        notes.append(f"{len(reports)} JSON-LD scripts found; OmniRank emits one per page")
    if notes:
        lines.append("Notes")
        lines += [f"  {n}" for n in notes]
    return "\n".join(lines)


def run_validate(args) -> int:
    target = args.target
    errors: list[str] = []
    if _is_url(target):
        with make_client() as client:
            got = fetch(client, target)
        if not got.ok:
            _err(_fetch_failure(target, got))
            return 1
        extracted = extract_jsonld(got.text)
        blocks, errors = extracted.blocks, extracted.errors
    else:
        path = Path(target)
        if not path.is_file():
            _err(f"file not found: {target}")
            return 2
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            _err(f"cannot read {target}: {exc}")
            return 2
        if path.suffix.lower() in {".json", ".jsonld"}:
            try:
                blocks = [json.loads(text)]
            except (json.JSONDecodeError, RecursionError) as exc:
                blocks, errors = [], [f"{target} is not valid JSON: {exc}"]
        else:
            extracted = extract_jsonld(text)
            blocks, errors = extracted.blocks, extracted.errors

    reports = [validate(b) for b in blocks]
    if not blocks and not errors:
        errors = ["no <script type=\"application/ld+json\"> found"]
    ok = not errors and all(r.is_valid for r in reports)
    if args.json:
        print(json.dumps({"valid": ok, "parseErrors": errors,
                          "reports": [r.to_dict() for r in reports]},
                         indent=2, ensure_ascii=False))
    else:
        print(_report_text(target, len(blocks), errors, reports))
    return 0 if ok else 1
