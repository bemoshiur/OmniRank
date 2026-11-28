"""The packs' safe YAML-subset reader and frontmatter splitter.

Hostile or malformed input must produce an issue, never a crash, a hang or an eval.
"""
from __future__ import annotations

import time

import pytest
from omnirank.packs.frontmatter import split
from omnirank.packs.miniyaml import parse


def _codes(fm):
    return [i.code for i in fm.issues]


def test_parses_scalars_quotes_lists_and_one_nested_map():
    text = (
        "---\n"
        "title: \"Hello: a \\\"quoted\\\" title\"\n"
        "description: 'It''s fine'\n"
        "date: 2026-03-01\n"
        "draft: true\n"
        "count: 12\n"
        "tags: [rust, \"web, dev\", go]\n"
        "categories:\n"
        "  - one\n"
        "  - two\n"
        "author:\n"
        "  name: Jane Roe\n"
        "  url: https://example.com/jane\n"
        "---\n"
        "Body here.\n"
    )
    fm = split(text)
    assert fm.issues == []
    assert fm.data["title"] == 'Hello: a "quoted" title'
    assert fm.data["description"] == "It's fine"
    assert fm.data["date"] == "2026-03-01"          # kept as text; never coerced to a date
    assert fm.data["draft"] is True
    assert fm.data["count"] == 12
    assert fm.data["tags"] == ["rust", "web, dev", "go"]   # quoted comma survives
    assert fm.data["categories"] == ["one", "two"]
    assert fm.data["author"] == {"name": "Jane Roe", "url": "https://example.com/jane"}
    assert fm.body.strip() == "Body here."
    assert fm.body_line == 15      # line 14 is the closing ---


def test_list_of_maps_and_same_indent_list_under_key():
    fm = split("---\nlinks:\n- name: a\n  url: x\n- name: b\n  url: y\nfoo: 1\n---\n")
    assert fm.issues == []
    assert fm.data["links"] == [{"name": "a", "url": "x"}, {"name": "b", "url": "y"}]
    assert fm.data["foo"] == 1


def test_block_scalars_bom_crlf_and_bengali():
    text = "\ufeff---\r\ntitle: বাংলা শিরোনাম\r\nsummary: |\r\n  line one\r\n  line two\r\n---\r\nবডি\r\n"
    fm = split(text)
    assert fm.issues == []
    assert fm.data["title"] == "বাংলা শিরোনাম"
    assert fm.data["summary"] == "line one\nline two"
    assert "বডি" in fm.body


def test_no_frontmatter_is_reported_as_absent_not_as_an_error_in_the_parser():
    fm = split("# Just a heading\n")
    assert fm.present is False and fm.data == {} and fm.issues == []
    assert fm.body == "# Just a heading\n"


def test_unterminated_frontmatter_is_an_issue_not_a_crash():
    fm = split("---\ntitle: x\ndescription: never closed\n\nBody text that is not frontmatter\n")
    assert fm.present is True
    assert "fm-unterminated" in _codes(fm)
    assert fm.data == {}                       # nothing from an unterminated block is trusted
    assert fm.body == ""


@pytest.mark.parametrize("snippet,code", [
    ("title: Foo: bar\n", "fm-plain-colon"),              # breaks real YAML builds
    ("title: \"never closed\n", "fm-bad-scalar"),
    ("tags: [a, b\n", "fm-bad-scalar"),
    ("meta: {a: 1}\n", "fm-unsupported"),                 # flow maps are outside the subset
    ("base: &anchor x\nother: *anchor\n", "fm-unsupported"),
    ("title: a\ntitle: b\n", "fm-duplicate-key"),
    ("\ttitle: tab\n", "fm-bad-indent"),
    ("title x\n", "fm-bad-line"),
    ("!!python/object/apply:os.system ['echo pwned']\n", "fm-unsupported"),
])
def test_malformed_lines_become_issues(snippet, code):
    fm = split(f"---\n{snippet}---\nbody\n")
    assert code in _codes(fm), _codes(fm)
    assert fm.present is True


def test_python_tags_are_never_evaluated(tmp_path):
    marker = tmp_path / "pwned"
    fm = split(f"---\nx: !!python/object/apply:os.system ['touch {marker}']\n---\n")
    assert not marker.exists()
    assert "fm-unsupported" in _codes(fm)


def test_toml_frontmatter_is_flagged_not_guessed():
    fm = split("+++\ntitle = \"x\"\n+++\nbody\n")
    assert "fm-toml-unsupported" in _codes(fm)
    assert fm.data == {}


def test_binary_and_oversized_frontmatter_are_refused():
    assert "fm-binary" in _codes(split("---\ntitle: a\x00b\n---\n"))
    big = "---\n" + "".join(f"k{i}: v\n" for i in range(5000)) + "---\n"
    assert "fm-too-large" in _codes(split(big))


def test_deep_nesting_and_long_lines_terminate_quickly():
    deep = "".join("  " * i + f"k{i}:\n" for i in range(200)) + "  " * 200 + "v: 1\n"
    start = time.perf_counter()
    fm = split("---\n" + deep + "---\n")
    assert "fm-too-deep" in _codes(fm)
    hostile = "---\ntitle: " + "a" * 200_000 + "\ntags: [" + "x, " * 50_000 + "\n---\n"
    split(hostile)
    quote_bomb = "---\ntitle: " + "\"\\" * 100_000 + "\n---\n"
    split(quote_bomb)
    assert time.perf_counter() - start < 2.0     # linear: no catastrophic backtracking


def test_miniyaml_only_top_keys_skips_unwanted_blocks_and_their_errors():
    text = "openapi: 3.1.0\ninfo:\n  title: T\n  version: '1'\npaths:\n  /x:\n    get: {bad: flow}\n"
    data, issues = parse(text.splitlines(), only_top_keys={"openapi", "info"})
    assert data == {"openapi": "3.1.0", "info": {"title": "T", "version": "1"}}
    assert issues == []


def test_miniyaml_never_returns_a_non_dict_top_level():
    data, issues = parse(["- a", "- b"])
    assert data == {} and issues


def test_quoted_keys_parse_and_malformed_quoted_keys_do_not_crash():
    data, issues = parse(['"a b": 1', "'c': two"])
    assert data == {"a b": 1, "c": "two"} and issues == []
    data, issues = parse(['"a b"x: 1', '"unclosed: 2'])
    assert data == {} and {i.code for i in issues} == {"fm-bad-line"}


def test_directly_nested_flow_collections_are_reported_not_flattened():
    fm = split("---\nmatrix: [[1, 2], [3]]\n---\n")
    assert "fm-unsupported" in _codes(fm)


def test_duplicate_key_keeps_the_first_value_and_reports_the_second():
    data, issues = parse(["title: first", "title: second"])
    assert data == {"title": "first"} and [i.code for i in issues] == ["fm-duplicate-key"]
