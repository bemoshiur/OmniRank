"""Custom extraction: ``name=css:SELECTOR``, ``name=xpath:EXPR`` or ``name=regex:PATTERN``.

Every kind runs in ONE separate worker process with a wall-clock budget per page and
extractor (default 2 s): Python's ``re`` cannot be interrupted mid-match (``(a+)+$``),
and an XPath such as ``//div[count(following::div) > count(preceding::div)]`` is
quadratic in the page size. On timeout the worker is killed and restarted and the value is
``None`` with the error ``timeout`` -- never a partial guess; after 3 timeouts the
extractor is disabled for the rest of the crawl.

Refused when parsed (before any request): expressions over 500 characters, regex
back-references, XPath ``document()``/``doc()``/``doc-available()``/``unparsed-text()``
/``collection()`` and every prefixed (extension) function such as ``php:function()`` or
``exsl:node-set()``. lxml is also given no extension functions, so a prefixed call would
fail anyway. Inputs: the first 1,000,000 characters of the page HTML (already capped by
``--max-page-bytes``); at most 100 regex matches and 20 values per extractor.
"""
from __future__ import annotations

import multiprocessing
import re
from dataclasses import dataclass

import soupsieve
from lxml import etree

from .text import clean

_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,39}")
_BACKREF = re.compile(r"\\[1-9]|\(\?P=")
_XPATH_EXTERNAL = re.compile(
    r"(?<![\w.:-])(?:document|doc|doc-available|unparsed-text(?:-lines|-available)?|"
    r"collection|uri-collection)\s*\(", re.IGNORECASE)
_XPATH_PREFIXED_CALL = re.compile(r"(?<![\w.:-])[A-Za-z_][\w.-]*:(?!:)[A-Za-z_][\w.-]*\s*\(")
MAX_PATTERN = 500
MAX_VALUES = 20
MAX_REGEX_MATCHES = 100
MAX_INPUT = 1_000_000
STARTUP_SECONDS = 60.0


class ExtractError(ValueError):
    pass


@dataclass(frozen=True)
class Extractor:
    name: str
    kind: str          # "css" | "xpath" | "regex"
    expr: str


def parse_extractor(spec: str) -> Extractor:
    name, sep, rest = spec.partition("=")
    if not sep or not _NAME.fullmatch(name):
        raise ExtractError(f"--extract {spec[:60]!r}: expected name=css:SEL, name=xpath:EXPR "
                           "or name=regex:PAT (name: letters, digits, '_' or '-')")
    kind, sep, expr = rest.partition(":")
    if not sep or kind not in ("css", "xpath", "regex") or not expr:
        raise ExtractError(f"--extract {name}: the kind must be css:, xpath: or regex: "
                           "followed by an expression")
    if len(expr) > MAX_PATTERN:
        raise ExtractError(f"--extract {name}: expression longer than {MAX_PATTERN} characters")
    if kind == "xpath" and (_XPATH_EXTERNAL.search(expr) or _XPATH_PREFIXED_CALL.search(expr)):
        raise ExtractError(f"--extract {name}: XPath functions that load documents and "
                           "extension (prefixed) functions are not allowed")
    if kind == "regex" and _BACKREF.search(expr):
        raise ExtractError(f"--extract {name}: back-references are not supported")
    try:
        if kind == "css":
            soupsieve.compile(expr)
        elif kind == "xpath":
            etree.XPath(expr)
        else:
            re.compile(expr)
    except Exception as exc:  # noqa: BLE001 - each library has its own error type
        raise ExtractError(f"--extract {name}: invalid {kind} expression: "
                           f"{clean(exc, 120)}") from None
    return Extractor(name, kind, expr)


# --- the worker (runs in the child process) ------------------------------------------------

def _evaluate(kind: str, expr: str, text: str) -> list[str]:  # pragma: no cover - child
    if kind == "regex":
        out = []
        for m in re.finditer(expr, text):
            out.append(m.group(1) if m.re.groups else m.group(0))
            if len(out) >= MAX_REGEX_MATCHES:
                break
        return [o or "" for o in out]
    if kind == "css":
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(text, "lxml")
        return [el.get_text(" ") for el in soup.select(expr, limit=MAX_VALUES)]
    from lxml import html as lxml_html
    try:
        doc = lxml_html.fromstring(text)
    except (etree.ParserError, ValueError):
        return []
    result = etree.XPath(expr)(doc)                     # no extensions registered
    if not isinstance(result, list):
        return [str(result)]
    return [item.text_content() if hasattr(item, "text_content") else str(item)
            for item in result[:MAX_VALUES]]


def _worker(conn) -> None:            # pragma: no cover - runs in the child process
    conn.send("ready")
    while True:
        try:
            msg = conn.recv()
        except EOFError:
            return
        if msg is None:
            return
        kind, expr, text = msg
        try:
            conn.send(_evaluate(kind, expr, text))
        except Exception:  # noqa: BLE001 - a bad expression on one page only
            conn.send([])


class ExtractRunner:
    def __init__(self, budget_seconds: float = 2.0):
        self.budget = budget_seconds
        self._ctx = multiprocessing.get_context("spawn")
        self._proc = None
        self._conn = None

    def _start(self) -> None:
        parent, child = self._ctx.Pipe()
        proc = self._ctx.Process(target=_worker, args=(child,), daemon=True)
        proc.start()
        child.close()
        self._proc, self._conn = proc, parent
        try:
            ready = parent.poll(STARTUP_SECONDS) and parent.recv() == "ready"
        except (EOFError, OSError):
            ready = False
        if not ready:
            self.close()
            raise RuntimeError("the extraction worker process did not start")

    def run(self, kind: str, expr: str, text: str) -> list[str] | None:
        """Values, or None when the budget ran out (the worker is then restarted)."""
        if self._proc is None or not self._proc.is_alive():
            self._start()
        try:
            self._conn.send((kind, expr, text[:MAX_INPUT]))
            if self._conn.poll(self.budget):
                return [clean(v, 500) for v in self._conn.recv()][:MAX_VALUES
                                                                  if kind != "regex"
                                                                  else MAX_REGEX_MATCHES]
        except (EOFError, OSError):
            pass
        self.close()
        return None

    def findall(self, pattern: str, text: str) -> list[str] | None:
        return self.run("regex", pattern, text)

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except OSError:
                pass
        if self._proc is not None:
            if self._proc.is_alive():
                self._proc.kill()
            self._proc.join(5)
        self._proc = self._conn = None


RegexRunner = ExtractRunner       # the name used by earlier tests
